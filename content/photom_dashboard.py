"""Kernel-side logic for the drag-and-drop photometry dashboard.

The browser enumerates a dropped folder itself and streams each image over a
widget comm into the kernel's own MEMFS at `/tmp`, so an image never touches
the JupyterLite contents drive: no IndexedDB write on upload, and no
file-browser listing re-polling the drive (6.5 vs 3.4 s/frame;
`docs/speedup-plan-2026-08.md` §1 rule b). Only the `.star` starlists go to
the drive, in `results/`.

The kernel only receives comm messages while it is idle, so there is no loop
here: everything happens inside `PhotometryDashboard.handle_message`.

Everything above `make_bandaid_processor` is import-free beyond the standard
library, except that `validate_metadata` and `add_software_entry` import the
starlist schema package (pydantic and numpy) when they are called. So `pixi run test` needs neither
astropy nor bandaid — the photometry is injected as a
`process_frame(path, name)` callable.
"""

from __future__ import annotations

import io
import logging
import math
import os
import statistics
import time
import zipfile
from pathlib import Path

__all__ = [
    "CHUNK_BYTES",
    "ChunkAssembler",
    "FrameProcessor",
    "HIDDEN_NOTICE_MIN_MS",
    "LazyProcessor",
    "PhotometryDashboard",
    "ProtocolError",
    "RunState",
    "SLOWDOWN_FACTOR",
    "add_software_entry",
    "browser_photom_software",
    "build_results_zip",
    "feedback_url",
    "format_duration",
    "hidden_banner_text",
    "make_bandaid_processor",
    "provenance_tag",
    "run_dashboard",
    "running_notice",
    "software_versions",
    "starlist_name",
    "validate_metadata",
    "zip_name",
]

# 1 MiB. Small enough that peak memory is one chunk plus the MEMFS file
# (rather than the whole image twice), and small enough that the design does
# not depend on how large a single binary comm buffer xeus-wasm can carry --
# docs/dashboard.md §8 records a measurement of that, and this number can be
# raised from data.
CHUNK_BYTES = 1 << 20

# How much slower a run goes while its tab is hidden: Chrome throttles a
# background tab's main thread, and every widget-comm message passes through
# it. Measured ~7x before the dashboard existed
# (`docs/speedup-plan-2026-08.md` §1 rule a); the dashboard's own slowdown
# has not been re-measured, which is why this is the one place the number
# lives. `DropZone.slowdown_factor` defaults to it and
# `PhotometryDashboard.attach()` pushes it to the front end, so the JS
# warnings and the Python notice/banner always quote the same figure.
SLOWDOWN_FACTOR = 7

# A hidden episode shorter than this in which no frame finished is not worth
# a banner: a glance at another tab should not produce one.
HIDDEN_NOTICE_MIN_MS = 2000


class ProtocolError(Exception):
    """The front end sent something the assembler cannot honour."""


# --------------------------------------------------------------------------
# Provenance
# --------------------------------------------------------------------------
#
# Two places name the software that made a starlist.
#
# Inside each `.star`: starlist schema 1.0.0's `photometry_software` list,
# one `<name> <version>` entry per package. bandaid writes its own entry
# (`"bandaid <version>"`) and overwrites anything a caller passes, so the
# dashboard adds `"browser-photom <version>"` after bandaid has written the
# file (`add_software_entry`, called from `make_bandaid_processor`), e.g.
# `["bandaid 0.1.dev1046+g702c844fb", "browser-photom 0.1.0+g848936b"]`.
# The version is this repo's `pixi.toml` version plus the build's commit,
# in the form bandaid's own hatch-vcs version uses
# (`browser_photom_software`).
#
# In the file names: every `.star` is `<stem>.<tag>.star` and the download
# is `<run>-starlists.<tag>.zip`, with `<tag>` = `bandaid-<sha>.browser-
# photom-<sha>`, so the two SHAs that determine a starlist's numbers show
# without opening a file and survive in a listing of the zip.
#
# Both come from `build_info.py`, which `pixi run build-info`
# (scripts/write_build_info.py) generates on the host from the two git
# checkouts and `pixi.toml`; the kernel cannot discover them itself.

UNKNOWN_SHA = "unknown"


def software_versions():
    """``{"bandaid": sha, "browser_photom": sha}`` for this build.

    Read from the generated ``build_info`` module. Without one (the host test
    environment never has it) both come back as ``"unknown"``: a visible,
    honest stamp rather than a crash in the one place the kernel writes
    results -- and in a real build its absence means the `build-info` task
    did not run, which the file names then say out loud.
    """
    try:
        import build_info
    except ImportError:
        return {"bandaid": UNKNOWN_SHA, "browser_photom": UNKNOWN_SHA}
    return {
        "bandaid": str(getattr(build_info, "BANDAID_SHA", UNKNOWN_SHA)),
        "browser_photom": str(getattr(build_info, "BROWSER_PHOTOM_SHA", UNKNOWN_SHA)),
    }


def browser_photom_software():
    """This build's ``photometry_software`` entry: ``browser-photom <version>``.

    The version is ``build_info.VERSION`` (the ``pixi.toml`` version) with
    the build's commit as a PEP 440 local label, the form bandaid's own
    hatch-vcs version takes (``0.1.dev1046+g702c844fb``):
    ``browser-photom 0.1.0+g848936b``, or ``...+g848936b.dirty`` for a
    checkout with tracked changes. Without ``build_info`` (the host tests,
    or a build that skipped the `build-info` task) the entry is
    ``browser-photom unknown``, as the file names then say ``unknown``.
    """
    try:
        import build_info
    except ImportError:
        return "browser-photom unknown"
    version = str(getattr(build_info, "VERSION", "") or UNKNOWN_SHA)
    sha = software_versions()["browser_photom"]
    if version != UNKNOWN_SHA and sha != UNKNOWN_SHA:
        version = f"{version}+g{sha.replace('-', '.')}"
    return f"browser-photom {version}"


def add_software_entry(star_path, entry):
    """Append ``entry`` to ``photometry_software`` in a written ``.star``.

    bandaid fills that list with its own entry only, so this runs after
    bandaid has written the file. The file is read as JSON, the entry added
    to every list in the set (once: a rewrite of the same file does not
    repeat it), the result validated by the starlist schema's
    ``StarListSet``, and written back with ``model_dump_json(indent=2)``,
    bandaid's own serialisation, so nothing else in the file changes (all
    155 LS Psc files from bandaid 702c844 come back byte for byte). Raises
    whatever the schema raises if the entry does not fit (an item over 63
    characters, or more than 100 entries): a bug here, not a frame problem.
    """
    import json

    from aavso_starlist_schema import StarListSet

    path = Path(star_path)
    data = json.loads(path.read_text(encoding="utf-8"))
    for star_list in data["star_lists"]:
        software = star_list["photometry_software"]
        if entry not in software:
            software.append(entry)
    path.write_text(StarListSet.model_validate(data).model_dump_json(indent=2))


def feedback_url():
    """The tester-report endpoint this build was made with, or ``""``.

    Also from the generated ``build_info`` module: `write_build_info.py`
    copies it from ``BROWSER_PHOTOM_FEEDBACK_URL`` at build time (the Pages
    workflow sets that from the ``FEEDBACK_URL`` repo variable). ``""`` --
    no module, an older module without the name, an unset variable, or
    anything that is not an http(s) URL -- means reporting is disabled and
    the view greys the opt-in out. Never an exception: the form has to build
    whatever this says.
    """
    from feedback_report import endpoint_url

    try:
        import build_info
    except ImportError:
        return ""
    return endpoint_url(getattr(build_info, "FEEDBACK_URL", ""))


def provenance_tag(versions=None):
    """``bandaid-<sha>.browser-photom-<sha>``, the stamp shared by every
    output name. Dots separate the components so the stem, the two SHAs
    and the extension stay readable in a name that already has hyphens
    and underscores in it (Seestar frame names do)."""
    if versions is None:
        versions = software_versions()
    return f"bandaid-{versions['bandaid']}.browser-photom-{versions['browser_photom']}"


def starlist_name(stem, tag):
    """File name of the ``.star`` written for a frame with this stem."""
    return f"{stem}.{tag}.star"


def zip_name(run, tag):
    """File name of the download holding one run's starlists."""
    return f"{run}-starlists.{tag}.zip"


# --------------------------------------------------------------------------
# Metadata
# --------------------------------------------------------------------------


def _as_number(value):
    """Classify a form field as ("blank"|"bad"|"ok", float | None)."""
    if value is None or isinstance(value, bool):
        return ("blank", None) if value is None else ("bad", None)
    if isinstance(value, (int, float)):
        return ("ok", float(value)) if math.isfinite(value) else ("bad", None)
    text = str(value).strip()
    if not text:
        return "blank", None
    try:
        number = float(text)
    except ValueError:
        return "bad", None
    # `float()` accepts "nan"/"inf"/"-inf". They are classed as not a number
    # here, so the form says so; passed on, the schema would refuse them and
    # the form would report a range error instead.
    return ("ok", number) if math.isfinite(number) else ("bad", None)


# The StarList keys the metadata form can supply: what `validate_metadata`
# returns when every field is filled. `make_bandaid_processor` reads it to
# say whether the form can fix a prep frame's missing output keys.
FORM_METADATA_KEYS = frozenset({"observer", "site_elev", "site_lat", "site_lon"})


def _schema_refuses(fields):
    """The names of these StarList fields that the starlist schema refuses.

    Only the form's own fields are passed. The schema reports every failing
    field at once, each by name, so the "missing" errors for all the other
    StarList fields are dropped by keeping only the names given here.
    Imported here, not at the top: the schema package needs pydantic, and
    this module must import without it (as with `import bandaid` below).
    """
    from aavso_starlist_schema import StarList
    from pydantic import ValidationError

    try:
        StarList.model_validate(fields)
    except ValidationError as exc:
        return {e["loc"][0] for e in exc.errors()} & fields.keys()
    return set()


def validate_metadata(observer=None, site_elev=None, site_lat=None, site_lon=None,
                      require=()):
    """Turn the four form fields into bandaid's ``USER_META``.

    Returns ``(meta, errors)``; ``errors`` collects *every* problem, because a
    form that reveals its objections one at a time is miserable to fill in.

    bandaid's Seestar50 profile pulls ``site_lat``/``site_lon`` from the
    ``SITELAT``/``SITELONG`` header cards and applies ``USER_META`` last as an
    override, so blank lat/lon are omitted here rather than defaulted -- the
    header wins. Real Seestar frames carry no ``SITEELEV`` and no observer
    code, so those two have nothing to fall back to and are required.

    ``require`` names ``site_lat``/``site_lon`` when the chosen telescope's
    headers do not record them (the Dwarf 3): then a blank one is an error,
    since there is no header card to fall back to.

    Every value that is filled in must also pass the starlist schema, which
    bandaid applies when a frame's file is written: without the check here
    a mistyped code or elevation would photometer every frame and then skip
    every one. The schema decides (`_schema_refuses`); the messages are the
    form's own, since pydantic's are not fit for a form. A value the schema
    refuses is reported and left out of the result. The observer code must
    be typed in ASCII: `str.upper()` turns some other letters into A to Z
    ("ß" into "SS"), which the schema would then accept.
    """
    meta = {}
    errors = []

    # Clean up what was typed, then let the schema judge every value that
    # is there to judge, all in one call.
    text = "" if observer is None else str(observer).strip()
    code = text.upper() if text and text.isascii() else None
    elev_kind, elev = _as_number(site_elev)
    lat_kind, lat = _as_number(site_lat)
    lon_kind, lon = _as_number(site_lon)
    typed = {"observer": code, "site_elev": elev, "site_lat": lat, "site_lon": lon}
    candidates = {key: value for key, value in typed.items() if value is not None}
    refused = _schema_refuses(candidates) if candidates else set()

    if not text:
        errors.append("Observer code is required (your AAVSO obscode).")
    elif code is not None and "observer" not in refused:
        meta["observer"] = code
    else:
        errors.append(
            "Observer code must be 2 to 7 letters, as AAVSO issued it "
            "(no digits, spaces or punctuation)."
        )

    if elev_kind == "ok" and "site_elev" not in refused:
        meta["site_elev"] = elev
    elif elev_kind == "ok":
        errors.append("Site elevation must be between -500 and 9000 metres.")
    elif elev_kind == "blank":
        errors.append("Site elevation (m) is required; frame headers do not carry it.")
    else:
        errors.append("Site elevation must be a number (metres).")

    for key, label, limit, kind, value in (
        ("site_lat", "Latitude", 90, lat_kind, lat),
        ("site_lon", "Longitude", 180, lon_kind, lon),
    ):
        if kind == "blank":
            if key in require:
                errors.append(f"{label} is required; this telescope's frame headers "
                              "do not carry it.")
            continue  # otherwise fall back to the header card
        if kind == "bad":
            needed = "" if key in require else " or blank"
            errors.append(f"{label} must be a number (decimal degrees){needed}.")
        elif key in refused:
            errors.append(f"{label} must be between -{limit} and {limit} degrees.")
        else:
            meta[key] = value

    return meta, errors


# --------------------------------------------------------------------------
# Run bookkeeping
# --------------------------------------------------------------------------


class RunState:
    """Counters behind the progress bar.

    The total is exact from the first message: the drop handler enumerates
    every entry before reading a byte, so unlike polling a folder there is no
    "has the folder stopped growing yet?" guesswork.
    """

    def __init__(self):
        self.seed([], [])

    def seed(self, names, sizes):
        # Pre-parsed lists, not raw manifest entries: parsing browser input
        # can raise, and a seed that raised halfway would leave these
        # counters describing neither the old run nor the new one. The
        # caller (`_on_manifest`) validates everything first.
        self.names = list(names)
        self.name_set = set(self.names)
        self.total = len(self.names)
        self.total_bytes = sum(sizes)
        self.uploaded = 0
        self.processed = 0
        self.skipped = 0
        self.skips = []
        self.frame_times = []

    def file_uploaded(self, name):
        self.uploaded += 1

    def frame_ok(self, name, seconds=None):
        self.processed += 1
        if seconds is not None:
            self.frame_times.append(float(seconds))

    def frame_skipped(self, name, reason, seconds=None):
        # `seconds` is accepted and deliberately not recorded: see
        # `median_seconds` for why a skip stays out of the median.
        self.skipped += 1
        self.skips.append((os.path.basename(str(name)), reason))

    @property
    def median_seconds(self):
        """Median s/frame over photometered frames, or None before the first.

        Median rather than mean: browser stalls produce occasional multi-second
        outliers (one 9.1 s frame in the 67-frame profile) that would drag a
        mean away from the number that actually characterises a run.

        Skipped frames are left out (issue #25). A skip costs a different
        amount than a measurement: a skip during the Gaia batch-prep cooldown
        takes ~0 s, and a skip that bandaid raises partway through a frame
        takes however long it got. Mixing them in made the label lie: a stalled run
        of one 71 s prep failure and 19 cooldown skips read "median 0.0
        s/frame", as if it were fast. The skip count is already on the status
        line; this number answers only how long a measurement takes.
        """
        if not self.frame_times:
            return None
        return statistics.median(self.frame_times)

    @property
    def remaining(self):
        # Clamped: a front end that sends more files than it announced should
        # not make the progress bar read as negative.
        return max(0, self.total - self.processed - self.skipped)

    @property
    def finished(self):
        return self.total > 0 and self.processed + self.skipped >= self.total

    def summary(self):
        text = (
            f"{self.uploaded}/{self.total} uploaded · "
            f"{self.processed} photometered · "
            f"{self.skipped} skipped · "
            f"{self.remaining} remaining"
        )
        median = self.median_seconds
        if median is not None:
            text += f" · median {median:.1f} s/frame"
        return text


# --------------------------------------------------------------------------
# Tab-visibility warnings (issue #9)
# --------------------------------------------------------------------------
#
# Plain text throughout: the view escapes these before painting them into an
# HTML widget.


def format_duration(seconds):
    """``"45 s"``, ``"3 min 20 s"``, ``"1 h 5 min"``.

    Rounded to whole seconds *before* splitting into units, so 59.6 s reads
    "1 min" rather than "60 s"; seconds are dropped once the duration runs
    to hours. Anything negative, non-finite or non-numeric reads "0 s".
    """
    try:
        value = float(seconds)
    except (TypeError, ValueError):
        return "0 s"
    if not math.isfinite(value) or value <= 0:
        return "0 s"
    total = int(round(value))
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours} h {minutes} min" if minutes else f"{hours} h"
    if minutes:
        return f"{minutes} min {secs} s" if secs else f"{minutes} min"
    return f"{secs} s"


def running_notice(factor):
    """The persistent notice shown in the run panel while a run is going."""
    return (
        f"Keep this tab visible until the run finishes — switching tabs, "
        f"minimizing the window or covering it completely slows it ~{factor}×."
    )


def hidden_banner_text(hidden_ms, frames, factor, episodes=1, finished=False):
    """The banner shown when the user comes back to a hidden tab.

    ``hidden_ms`` and ``frames`` are totals over ``episodes`` hidden spells.
    ``finished`` drops the "keep this tab visible" instruction, which would
    contradict the done panel it usually sits above: the run normally ends
    while the user is away.
    """
    duration = format_duration(hidden_ms / 1000)
    if episodes > 1:
        when = f"This tab was hidden {episodes} times, {duration} in total"
    else:
        when = f"This tab was hidden for {duration}"
    if frames == 0:
        done = "no frames finished meanwhile"
    elif frames == 1:
        done = "1 frame finished meanwhile"
    else:
        done = f"{frames} frames finished meanwhile"
    advice = f"Hidden tabs run ~{factor}× slower"
    if not finished:
        advice += " — keep this tab visible until the run finishes"
    return f"{when}; {done}. {advice}."


def _episode_count(value):
    """A non-negative int from a browser-supplied number, or None.

    Rejects bool (an int subclass), strings, NaN, infinities and negatives:
    the hidden-episode message only feeds a banner, so a malformed one is
    dropped rather than guessed at.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value) or value < 0:
        return None
    return int(value)


# --------------------------------------------------------------------------
# Transport
# --------------------------------------------------------------------------


def protocol_name(name):
    """Reduce a browser-supplied file name to its basename.

    Splits on backslashes as well as slashes: this kernel's os.path is posix
    (Emscripten), so a Windows-style relative path from a foreign front end
    would otherwise stay one opaque component -- and never match between the
    manifest, the chunks, and the ``.star`` it produces.
    """
    key = os.path.basename(str(name).replace("\\", "/"))
    if not key or key in (".", ".."):
        raise ProtocolError(f"unusable file name {name!r}")
    return key


def _run_dir_name(folder, existing):
    """Pick the directory name for a new run under ``results/``.

    ``folder`` is the dropped or picked folder's name as the browser
    reported it, or, for loose files, the first file's name without its
    extension -- untrusted input, so it goes through `protocol_name` like
    every other browser-supplied name; a front end that sent nothing usable falls back
    to ``run``. Names already in ``existing`` are disambiguated the way
    file managers do: ``foo``, ``foo (1)``, ``foo (2)``, ...
    """
    if not folder:
        base = "run"
    else:
        try:
            base = protocol_name(folder)
        except ProtocolError:
            base = "run"
    taken = set(existing)
    name, n = base, 0
    while name in taken:
        n += 1
        name = f"{base} ({n})"
    return name


class ChunkAssembler:
    """Append incoming chunks to ``<tmpdir>/<name>``.

    Appending as the chunks arrive (rather than buffering the file and writing
    once) keeps peak memory at one chunk plus whatever MEMFS is already
    holding.
    """

    def __init__(self, tmpdir="/tmp"):
        self.tmpdir = str(tmpdir)
        os.makedirs(self.tmpdir, exist_ok=True)
        self._open = {}
        # Files fully assembled since the last reset. A chunk stream that
        # restarts at index 0 for a name already processed would otherwise
        # re-register as brand new, double-count in RunState, and could flip
        # the run to "done" with a real manifest entry still un-uploaded.
        self._completed = set()

    @property
    def pending(self):
        return sorted(self._open)

    def path_for(self, name):
        return os.path.join(self.tmpdir, self._key(name))

    @staticmethod
    def _key(name):
        # The name comes from the browser, and /tmp is the kernel's own
        # filesystem: reduce it to a basename so a crafted manifest cannot
        # write outside tmpdir.
        return protocol_name(name)

    def add(self, name, index, nchunks, data):
        """Append one chunk. Returns the finished path, or None if more remain."""
        key = self._key(name)
        if key in self._completed:
            raise ProtocolError(f"{key}: file was already uploaded in this run")
        try:
            index, nchunks = int(index), int(nchunks)
        except (TypeError, ValueError):
            raise ProtocolError(f"{key}: chunk index/count are not integers") from None
        if nchunks < 1 or not 0 <= index < nchunks:
            raise ProtocolError(f"{key}: chunk {index} of {nchunks} is out of range")
        try:
            # No .tobytes(): file.write takes the memoryview directly, so the
            # chunk is not copied a second time while the comm buffer is
            # still alive.
            payload = memoryview(data)
        except TypeError:
            raise ProtocolError(f"{key}: chunk {index} carried no binary buffer") from None
        if not payload.contiguous:
            # Transport buffers are observed contiguous, but that is not
            # contractual, and write() needs a contiguous view.
            payload = payload.tobytes()

        entry = self._open.get(key)
        if entry is None:
            if index != 0:
                raise ProtocolError(f"{key}: first chunk is index {index}, expected 0")
            entry = {"nchunks": nchunks, "next": 0, "path": self.path_for(key)}
            open(entry["path"], "wb").close()  # truncate any stale copy
            self._open[key] = entry
        elif nchunks != entry["nchunks"]:
            self.discard(key)
            raise ProtocolError(
                f"{key}: chunk count changed from {entry['nchunks']} to {nchunks}"
            )
        elif index != entry["next"]:
            self.discard(key)
            raise ProtocolError(
                f"{key}: chunk {index} arrived out of order (expected {entry['next']})"
            )

        with open(entry["path"], "ab") as fh:
            fh.write(payload)
        entry["next"] += 1
        if entry["next"] < entry["nchunks"]:
            return None
        del self._open[key]
        self._completed.add(key)
        return entry["path"]

    def discard(self, name):
        """Drop a partially received file and delete its bytes."""
        key = self._key(name)
        entry = self._open.pop(key, None)
        path = entry["path"] if entry else self.path_for(key)
        try:
            os.remove(path)
        except OSError:
            pass

    def mark_completed(self, name):
        """Refuse any future chunks for ``name`` (until the next reset)."""
        self._completed.add(self._key(name))

    def reset(self):
        for key in list(self._open):
            self.discard(key)
        self._completed.clear()


class FrameProcessor:
    """Run one frame and guarantee its MEMFS copy is gone afterwards.

    A per-frame failure is never fatal to the run: `process_frame` may return
    a reason string for an expected skip (bandaid's `FrameError` cases -- no
    WCS solution, too few stars), and any exception is turned into a skip too,
    so one bad frame out of 350 does not end the session.
    """

    def __init__(self, process_frame):
        self.process_frame = process_frame

    def run(self, path, name):
        try:
            reason = self.process_frame(path, name)
        except Exception as exc:  # noqa: BLE001 - deliberately broad; see docstring
            return False, f"{type(exc).__name__}: {exc}"
        finally:
            # Leaking 4 MB per frame would exhaust the kernel heap over a
            # 350-frame run, so this has to happen on the failure path too.
            try:
                os.remove(path)
            except OSError:
                pass
        return (False, str(reason)) if reason else (True, None)


class LazyProcessor:
    """A `process_frame(path, name)` callable built from a zero-arg factory
    the first time it is actually needed, with a latch so a factory that
    fails is never retried mid-run.

    The view uses this to defer `make_bandaid_processor` (39 MB of CNN
    weights, a bandaid import) to the first dropped frame -- the form has to
    be usable before that starts. If the factory raises, the exception
    propagates unchanged out of that first call (so the frame that triggered
    it is reported with the real exception), but the failure is latched: every
    later call returns a skip reason instead of re-invoking the factory, so a
    350-frame folder drains in seconds rather than re-attempting the same
    failing setup 350 times.
    """

    def __init__(self, factory):
        self.factory = factory
        self._built = None
        self._error = None

    def __call__(self, path, name):
        if self._error is not None:
            return f"pipeline setup failed earlier: {self._error}"
        if self._built is None:
            try:
                self._built = self.factory()
            except Exception as exc:  # noqa: BLE001 - any setup failure latches
                self._error = f"{type(exc).__name__}: {exc}"
                raise
        return self._built(path, name)

    def reset(self):
        """Re-arm for a new run: clear the latch, and if a real processor was
        already built, propagate to its own `reset` hook too -- batch prep
        is a judgement about one folder's first frame, and a second dropped
        folder needs its own.
        """
        self._error = None
        reset = getattr(self._built, "reset", None)
        if reset is not None:
            reset()

    def finish(self):
        """A run's frames have run out: pass that on to a built processor
        that wants to know (`make_bandaid_processor`'s end-of-run star
        flags). Nothing to do if no processor was built or it has no hook.
        """
        finish = getattr(self._built, "finish", None)
        if finish is not None:
            finish()

    def pending(self):
        """Names of the frames a built processor may still rewrite (see
        `make_bandaid_processor`); empty when there is none or it keeps none.
        """
        pending = getattr(self._built, "pending", None)
        return pending() if pending is not None else frozenset()


# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------


def build_results_zip(results_dir):
    """Zip every ``*.star`` under ``results_dir``, flattened to basenames."""
    root = Path(results_dir)
    if not root.is_dir():
        raise ValueError(f"No results directory at {root}.")
    paths = sorted(root.rglob("*.star"), key=lambda p: (p.name, str(p)))
    if not paths:
        raise ValueError(f"No .star files in {root} yet - photometer some frames first.")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for path in paths:
            # A fixed timestamp keeps the bytes reproducible, so re-downloading
            # an unchanged results/ gives a byte-identical zip.
            info = zipfile.ZipInfo(path.name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, path.read_bytes())
    return buf.getvalue()


# --------------------------------------------------------------------------
# Controller
# --------------------------------------------------------------------------


class PhotometryDashboard:
    """Message handler for the whole run.

    Wire protocol (`docs/dashboard.md` has the prose version)::

        JS  -> kernel  {type:"manifest", files:[{name,size},...], folder}
        JS  -> kernel  {type:"chunk", name, index, nchunks} + 1 buffer
        kernel -> JS   {type:"ack", name, index}          <- the back-pressure
        kernel -> JS   {type:"file_done", name, ok, reason}
        kernel -> JS   {type:"run_done"}
        JS  -> kernel  {type:"zip_request", run?}   <- omitted run = most recent
        kernel -> JS   {type:"zip", filename} + 1 buffer  <- <run>-starlists.<tag>.zip
        kernel -> JS   {type:"error", reason}
        JS  -> kernel  {type:"cancel", reason?, message?}
        JS  -> kernel  {type:"hidden_episode", hidden_ms, frames}
        kernel -> JS   {type:"hidden_episode_error", reason}  <- never `error`

    The opt-in tester reports (`docs/dashboard.md` §11) add
    ``report_start``/``report_row``/``report_end`` (kernel -> JS) and
    ``report_status`` (JS -> kernel). The view sends and handles those, via
    the ``on_frame``/``on_end`` hooks below and its own ``on_msg``
    listener; nothing here dispatches on them.

    ``hidden_episode`` is sent when the tab becomes visible again after
    being hidden during a run (often after the run ended, so it is accepted
    in any phase): how long it was hidden and how many ``file_done`` the
    front end received meanwhile. It only feeds the run panel's banner
    (`hidden_notice`), so a malformed one is ignored, and a handler failure
    replies ``hidden_episode_error``, which the front end ignores -- an
    ``error`` would cancel the run. ``slowdown_factor`` (default
    `SLOWDOWN_FACTOR`) is pushed to the drop zone by `attach()`, like
    ``chunk_bytes``.

    Each accepted manifest gets its own subdirectory of ``results/``, named
    after ``folder`` (sanitized; disambiguated ``foo``, ``foo (1)``, ...;
    ``run`` when the front end sends no folder), and `zip_request` downloads
    one run's directory -- so a second drop can never silently overwrite or
    shadow an earlier drop's starlists. The zip is named with the build's
    `provenance_tag` (the bandaid and browser-photom SHAs), as each `.star`
    inside it is; ``provenance`` overrides the tag, for tests.

    The ack exists to catch a wedged kernel -- each carries a run-cancelling
    timeout on the browser side -- not to pace individual chunks; pacing and
    memory bounding instead come from the browser's `DONE_LOOKAHEAD` file
    window over per-file `file_done` barriers (`startUpload` in `dropzone.js`).
    `file_done` is what stops the browser starting the next file. Because a
    frame runs inside the handler, the kernel is busy for that whole time --
    a cancel lands at frame granularity.
    """

    def __init__(
        self,
        process_frame,
        drop_zone,
        zip_widget,
        *,
        results_dir="results",
        tmpdir="/tmp",
        chunk_bytes=CHUNK_BYTES,
        slowdown_factor=SLOWDOWN_FACTOR,
        provenance=None,
        on_change=None,
        on_manifest=None,
        on_frame=None,
        on_end=None,
    ):
        self.drop_zone = drop_zone
        self.zip_widget = zip_widget
        self.results_dir = str(results_dir)
        self.chunk_bytes = int(chunk_bytes)
        self.slowdown_factor = int(slowdown_factor)
        if self.slowdown_factor <= 0:
            # The browser side falls back to SLOWDOWN_FACTOR for a
            # nonpositive value while the Python notice and banner would
            # quote it as given; refuse rather than warn with two numbers.
            raise ValueError(
                f"slowdown_factor must be positive, got {slowdown_factor!r}"
            )
        self.provenance = provenance_tag() if provenance is None else str(provenance)
        self.on_change = on_change
        self.on_manifest = on_manifest
        # Tester-report hooks (feedback_report, the view's `_report_*`).
        # `on_frame(dashboard, name, ok, reason, elapsed_s)` once per frame
        # the run counts, after the counters move and before its file_done
        # goes out; `on_end(dashboard, outcome)` once when the run ends:
        # "done" before run_done goes out, "failed" on a cancel the front
        # end sent with a reason (its upload loop died: an `error` reply, a
        # read error, a timeout), "cancelled" on a bare cancel (nothing in
        # the front end sends one today -- there is no Stop button -- so it
        # is the fallback for a cancel without a reason). For "failed" only,
        # a third argument carries the cancel's own words,
        # `{"reason": ..., "message": ...}` exactly as the front end sent
        # them (unvalidated; the view cleans them into the report's
        # `run.failure`), so an `on_end` hook must accept an optional third
        # parameter; "done" and "cancelled" still call it with two. Both
        # hooks are called through `_call_hook`, so a hook that raises
        # cannot touch the run: reporting must never cost a frame.
        self.on_frame = on_frame
        self.on_end = on_end

        self.state = RunState()
        self.assembler = ChunkAssembler(tmpdir)
        self.frames = FrameProcessor(process_frame)
        self.phase = "setup"
        self._results_cleared = False
        # Run-dir names in manifest order, most recent last. current_run_dir
        # defaults to results/ itself only as a safe placeholder: no frame
        # can run before a manifest, and every manifest points it at its own
        # freshly made run directory first.
        self._runs = []
        self.current_run_name = None
        self.current_run_dir = self.results_dir
        # (hidden_ms, frames) per reported hidden-tab episode of the current
        # run; reset by each accepted manifest.
        self.hidden_episodes = []
        self.hidden_notice_dismissed = False
        os.makedirs(self.results_dir, exist_ok=True)

    # -- wiring ------------------------------------------------------------

    def attach(self):
        self.drop_zone.on_msg(self._dispatch)
        self.zip_widget.on_msg(self._dispatch)
        self.drop_zone.chunk_bytes = self.chunk_bytes
        self.drop_zone.slowdown_factor = self.slowdown_factor
        return self

    def _dispatch(self, _widget, content, buffers):
        self.handle_message(content, buffers)

    # One row per message kind the front end can send: which method handles
    # it, and -- if that handler (or dispatch itself) raises -- which widget
    # attribute and message type report the failure. `handle_message` and the
    # unexpected-exception fallback both consult this table, rather than each
    # hand-carrying its own copy of the routing, so a new message kind cannot
    # get the two out of sync (a `zip_request` failure has to come back as
    # `zip_error` on `zip_widget`: the download button is re-enabled only by
    # a `zip`/`zip_error` reply, and an `error` on the drop zone would leave
    # it stuck at "Preparing..."; every other kind's failure belongs on
    # `drop_zone`, whose upload loop treats `error` as "reject every pending
    # waiter and cancel the run").
    _HANDLERS = {
        "manifest": (lambda self, content, buffers: self._on_manifest(content),
                     "drop_zone", "error"),
        "chunk": (lambda self, content, buffers: self._on_chunk(content, buffers),
                  "drop_zone", "error"),
        "zip_request": (lambda self, content, buffers: self._on_zip_request(content),
                         "zip_widget", "zip_error"),
        "cancel": (lambda self, content, buffers: self._on_cancel(content),
                   "drop_zone", "error"),
        # Deliberately NOT "error": this message only feeds a banner, often
        # arrives after the run ended, and an `error` would cancel a run
        # still in progress. The front end ignores unknown reply types.
        "hidden_episode": (lambda self, content, buffers: self._on_hidden_episode(content),
                           "drop_zone", "hidden_episode_error"),
    }

    def handle_message(self, content, buffers=()):
        kind = None
        try:
            # Inside the try on purpose: `content` is whatever the front end
            # sent, and a non-mapping here must come back as an error message
            # like any other malformed input, not raise out of the handler.
            kind = (content or {}).get("type")
            entry = self._HANDLERS.get(kind)
            if entry is not None:
                handler, _target_attr, _error_type = entry
                handler(self, content, buffers or [])
            # Anything else is ignored: an unknown message must not kill the run.
        except Exception as exc:  # noqa: BLE001 - deliberately broad; see below
            # An error message from here is what unwinds the front end's
            # upload loop; its own watchdog timeouts are a last resort many
            # minutes long. A handler that raised instead of replying would
            # leave the loop waiting on an ack that is never coming -- and for
            # the whole of phase "running" the view hides the drop zone, so
            # the user sees a frozen progress line and nothing else. Report it
            # and let the JS unwind. (`kind` stays None if parsing itself
            # blew up; _report_failure then replies on the drop zone, its
            # fallback for a kind not in `_HANDLERS`.)
            self._report_failure(kind, f"{type(exc).__name__}: {exc}")

    # -- handlers ----------------------------------------------------------

    def _on_manifest(self, content):
        files = content.get("files") or []
        if not files:
            # `finished` requires total > 0, so seeding an empty manifest
            # would park the run at "running" forever, with the drop zone
            # hidden and no way to retry short of a kernel restart. The
            # front end rejects 0-file drops; this guards every other one.
            self._send(self.drop_zone,
                       {"type": "error", "reason": "manifest listed no files"})
            return
        # Parse the whole manifest into locals before touching disk or
        # state: a malformed entry raises here, comes back as an `error`
        # via handle_message's catch-all, and leaves the previous run's
        # results and counters exactly as they were.
        names = [protocol_name(f.get("name", "")) for f in files]
        sizes = [int(f.get("size", 0)) for f in files]
        folder = content.get("folder")
        # Output files are keyed on the stem (<run>/<stem>.star), so names
        # that differ only in extension -- a.fit and a.fits -- would
        # silently overwrite each other's starlist just like exact
        # duplicates. Refuse rather than guess which one the user meant.
        # The front end refuses non-flat folders, but a flat folder can
        # still hold a.fit beside a.fits, so this is reachable from it.
        by_stem = {}
        for n in names:
            by_stem.setdefault(Path(n).stem, []).append(n)
        collisions = [
            f'{" and ".join(group)} would all produce "{stem}.star"'
            for stem, group in sorted(by_stem.items())
            if len(group) > 1
        ]
        if collisions:
            self._send(self.drop_zone, {
                "type": "error",
                "reason": "output name collision(s) in manifest: "
                          + "; ".join(collisions),
            })
            return
        if not self._results_cleared:
            # Session-scoped results lifecycle: the first drop after a
            # kernel start clears previous sessions' starlists (the Voici
            # page has no file browser to do it by hand), while later drops
            # in the same session keep adding, as the done panel promises.
            self._clear_results()
            self._results_cleared = True
        run_name = _run_dir_name(
            folder,
            set(self._runs)
            | {p.name for p in Path(self.results_dir).iterdir() if p.is_dir()},
        )
        run_dir = Path(self.results_dir) / run_name
        os.makedirs(run_dir)
        self._runs.append(run_name)
        self.current_run_name = run_name
        self.current_run_dir = str(run_dir)
        self.assembler.reset()  # a second drop starts clean
        self.state.seed(names, sizes)
        self.hidden_episodes = []
        self.hidden_notice_dismissed = False
        self.phase = "running"
        if self.on_manifest is not None:
            self.on_manifest(self)
        # A 0-byte .fits is never a processable frame: skip it here rather
        # than exercise the one transport case (an empty binary buffer) that
        # has never been verified in a browser. The front end filters these
        # client-side; this covers any other front end -- including refusing
        # their chunks, via the completed set.
        for name, size in zip(names, sizes):
            if size == 0:
                self.assembler.mark_completed(name)
                self.state.frame_skipped(name, "empty file (0 bytes)")
                self._call_hook(self.on_frame, name, False, "empty file (0 bytes)", None)
                self._send(self.drop_zone, {
                    "type": "file_done", "name": name, "ok": False,
                    "reason": "empty file (0 bytes)",
                })
        self._finish_if_done()
        self._changed()

    def _clear_results(self):
        root = Path(self.results_dir)
        for path in root.rglob("*.star"):
            try:
                path.unlink()
            except OSError:
                pass
        # Prune the previous session's now-empty run directories too, or a
        # fresh session's "foo" would start life as "foo (1)" because of a
        # husk. rmdir refuses a non-empty directory, so anything still
        # holding foreign files survives.
        for path in sorted((p for p in root.rglob("*") if p.is_dir()), reverse=True):
            try:
                path.rmdir()
            except OSError:
                pass

    def _on_chunk(self, content, buffers):
        try:
            name = content["name"]
            index = content["index"]
            nchunks = content["nchunks"]
            base = protocol_name(name)
            if self.phase != "running":
                # No accepted manifest is expecting bytes right now: refuse
                # rather than stage data for a run that does not exist (or
                # ended while this chunk was queued).
                raise ProtocolError(f"{base}: no active run to receive chunks")
            if base not in self.state.name_set:
                # `finished` is count-based, so an un-announced file would
                # otherwise stand in for an announced one: the run could
                # complete with a manifest entry silently missing from the
                # results. (The assembler's completed set already refuses
                # re-sends of a name that has been counted.)
                raise ProtocolError(f"{base}: file was not in the accepted manifest")
            if not buffers:
                raise ProtocolError(f"{base}: chunk message carried no buffer")
            path = self.assembler.add(base, index, nchunks, buffers[0])
        except KeyError as exc:
            self._send(self.drop_zone, {"type": "error", "reason": f"malformed chunk message: missing {exc}"})
            return
        except ProtocolError as exc:
            self._send(self.drop_zone, {"type": "error", "reason": str(exc)})
            return

        self._send(self.drop_zone, {"type": "ack", "name": base, "index": index})
        if path is None:
            return

        self.state.file_uploaded(base)
        # Timed here rather than inside process_frame, so the number covers
        # everything a frame costs the kernel -- including the MEMFS cleanup
        # -- and so an injected test processor needs no timing code at all.
        started = time.monotonic()
        ok, reason = self.frames.run(path, base)
        elapsed = time.monotonic() - started
        if ok:
            self.state.frame_ok(base, elapsed)
        else:
            self.state.frame_skipped(base, reason, elapsed)
        self._call_hook(self.on_frame, base, ok, reason, elapsed)
        self._send(
            self.drop_zone,
            {"type": "file_done", "name": base, "ok": ok, "reason": reason},
        )
        self._finish_if_done()
        self._changed()

    def _finish_if_done(self):
        if self.state.finished and self.phase == "running":
            self.phase = "done"
            # The end hook before _push_runs: the hook is fenced, the glob
            # in _push_runs is not, and a raise there must not leave a
            # tester report open with no report_end (the page would close
            # it as `cancelled` at the next drop, a finished run stored
            # with the wrong outcome).
            self._call_hook(self.on_end, "done")
            self._push_runs()
            self._send(self.drop_zone, {"type": "run_done"})

    def _push_runs(self):
        # Only runs that actually produced a starlist: an all-skip run has
        # nothing to download, and offering it in the chooser would just
        # yield a zip_error.
        self.zip_widget.runs = [
            r for r in self._runs
            if any((Path(self.results_dir) / r).glob("*.star"))
        ]

    def _on_zip_request(self, content):
        run = (content or {}).get("run")
        if run is None:
            if not self._runs:
                self._send(self.zip_widget, {
                    "type": "zip_error",
                    "reason": "No results yet - photometer some frames first.",
                })
                return
            run = self._runs[-1]
        elif run not in self._runs:
            # Membership in the session's own run list is the traversal
            # guard: a name never reaches the filesystem unless this kernel
            # created a directory called exactly that.
            self._send(self.zip_widget, {
                "type": "zip_error",
                "reason": f"No run named {run!r} in this session.",
            })
            return
        try:
            data = build_results_zip(Path(self.results_dir) / run)
        except ValueError as exc:
            self._send(self.zip_widget, {"type": "zip_error", "reason": str(exc)})
            return
        self._send(self.zip_widget,
                   {"type": "zip", "filename": zip_name(run, self.provenance)},
                   [data])

    def _on_cancel(self, content=None):
        if self.phase != "running":
            # The JS error path and its watchdog timers send cancels freely,
            # and the kernel dispatches queued messages in order -- so a
            # cancel can arrive just after run_done. A finished run must not
            # be relabeled Stopped (every starlist is already on disk), and
            # outside a run there is nothing staged worth clearing.
            return
        # Only observable between frames: the kernel is single-threaded and a
        # frame runs to completion inside its own handler.
        self.assembler.reset()
        self.phase = "cancelled"
        # Every cancel the front end sends today carries a `reason` (a
        # kernel `error` reply, a file that would not read, a watchdog
        # timeout): the run died, and a tester report says "failed". A bare
        # cancel -- none is sent now; there is no Stop button -- would be
        # the tester's own doing and reads as "cancelled". The run panel
        # shows "Stopped" either way. The hook goes before _push_runs for
        # the reason given in _finish_if_done. A failed run's hook also gets
        # the cancel's `reason` and `message` (the status-line text the
        # front end showed), passed on as sent; the first cancel of a run
        # is the one that counts, since the phase check above drops the
        # rest (the error path's own `upload` cancel trails the `error` one).
        reason = content.get("reason") if isinstance(content, dict) else None
        if reason:
            failure = {"reason": reason, "message": content.get("message")}
            self._call_hook(self.on_end, "failed", failure)
        else:
            self._call_hook(self.on_end, "cancelled")
        self._push_runs()
        self._changed()

    def _on_hidden_episode(self, content):
        # Accepted in any phase: the run usually finishes while the user is
        # away, so this typically lands after run_done (or a cancel).
        if not isinstance(content, dict):
            return
        hidden_ms = _episode_count(content.get("hidden_ms"))
        frames = _episode_count(content.get("frames"))
        if hidden_ms is None or frames is None:
            return
        if hidden_ms < HIDDEN_NOTICE_MIN_MS and frames == 0:
            return
        self.hidden_episodes.append((hidden_ms, frames))
        self.hidden_notice_dismissed = False
        self._changed()

    def dismiss_hidden_notice(self):
        """Hide the hidden-tab banner until the next reported episode."""
        self.hidden_notice_dismissed = True
        self._changed()

    @property
    def hidden_notice(self):
        """Banner text totalled over this run's hidden episodes, or None."""
        if not self.hidden_episodes or self.hidden_notice_dismissed:
            return None
        return hidden_banner_text(
            sum(ms for ms, _ in self.hidden_episodes),
            sum(n for _, n in self.hidden_episodes),
            self.slowdown_factor,
            episodes=len(self.hidden_episodes),
            finished=self.phase in ("done", "cancelled"),
        )

    # -- helpers -----------------------------------------------------------

    def _report_failure(self, kind, reason):
        """Tell the browser a handler died, on the channel it is listening to.

        Routed through `_HANDLERS`, the same table `handle_message` dispatches
        on, so a kind's error target can never drift out of sync with its
        handler. A `kind` not in the table (parsing `content` itself failed,
        so `kind` is still `None`) falls back to the drop zone.
        """
        _handler, target_attr, error_type = self._HANDLERS.get(
            kind, (None, "drop_zone", "error")
        )
        target, message = getattr(self, target_attr), {"type": error_type, "reason": reason}
        try:
            self._send(target, message)
        except Exception:  # noqa: BLE001 - the comm itself is gone
            # Nothing left to report with, and raising here would only replace
            # one silent failure with another.
            pass

    def _call_hook(self, hook, *args):
        # For the reporting hooks only. The view's own hooks already catch
        # everything; this is the second fence, so that a reporting bug can
        # never surface as an `error` reply (which cancels the run).
        if hook is None:
            return
        try:
            hook(self, *args)
        except Exception:  # noqa: BLE001 - reporting must never break a run
            pass

    def _send(self, widget, content, buffers=None):
        widget.send(content, buffers=buffers)

    def _changed(self):
        if self.on_change is not None:
            self.on_change(self)


# --------------------------------------------------------------------------
# The real photometry (browser only)
# --------------------------------------------------------------------------

# After a batch prep that failed *slowly* because no Gaia server answered,
# later frames skip prep for this long instead of retrying it on every frame,
# doubling per further slow Gaia failure up to the cap. A retry is not cheap
# when a server hangs rather than refuses: each one blocks the kernel for as
# long as the hung requests take to time out, and a night with Gaia down
# would spend hours retrying. In a folder drop a skipped frame costs only
# its upload, so the cooldown outlasts the rest of the drop: at most one
# slow attempt per drop, and re-dropping the folder (which calls `reset()`)
# retries at once.
GAIA_RETRY_FIRST_S = 60
GAIA_RETRY_MAX_S = 600
# Only a Gaia failure that took longer than this starts a cooldown. Every
# server refusing outright fails in well under a second, a server that hangs
# takes a minute or more; a fast failure costs nothing to retry, and the next
# frame may find the network back.
GAIA_SLOW_PREP_S = 10
# How every cooldown skip reason starts; the view collapses a run of them
# into one counted log line.
GAIA_COOLDOWN_SKIP_PREFIX = "batch prep not retried"
# How every cooldown skip reason ends, "<separator><N>s"; the collapsed line
# keeps the newest frame's remaining time.
GAIA_COOLDOWN_RETRY_SEP = ", next retry in "

# One dashboard log line per bandaid warning, and a cap on its length: the
# panel is a 12-line ring buffer. bandaid's own messages fit (its longest, a
# per-server "Gaia query to <server> failed" line naming the browser's
# NetworkError and the failed URL, is under 200 characters); the cap is for a
# multi-line or unexpectedly long message, which would otherwise fill it.
BANDAID_LOG_MAX_CHARS = 200
_BANDAID_HANDLER_NAME = "browser-photom-dashboard-log"


def _one_line(text, limit=BANDAID_LOG_MAX_CHARS):
    """`text`'s first line, at most `limit` characters, with an ellipsis if
    anything was cut."""
    text = str(text)
    lines = text.splitlines()
    line = lines[0].rstrip() if lines else ""
    cut = len(lines) > 1 or len(line) > limit
    if len(line) > limit - 1 and cut:
        line = line[: limit - 1].rstrip()
    return f"{line}\u2026" if cut else line


class _BandaidLogHandler(logging.Handler):
    """Forwards bandaid's warnings to the dashboard log, one line each.

    bandaid attaches a `NullHandler` to its package logger and configures
    nothing else, so without this its warnings -- notably the catalog's
    "Gaia query to <server> failed, skipping it" before each fallback to
    the next VizieR mirror or, last, GAVO -- reach neither the log panel
    nor the browser console, and a fallback is a minute or two of
    unexplained silence.
    """

    def __init__(self, log):
        super().__init__(level=logging.WARNING)
        self.set_name(_BANDAID_HANDLER_NAME)
        self.target = log
        self.seen = set()

    def emit(self, record):
        try:
            # A record with exc_info is bandaid reporting a frame it is also
            # handing back to us as a skip or error result (`skipping %s` in
            # `_warn_frame_skip`, `unexpected error on %s`), which the view
            # already logs as a "[skip]" line; repeating it would halve what
            # the panel can show.
            if record.exc_info:
                return
            # The catalog's warnings (one per failed Gaia server, the
            # contaminant row limit) come once per prep attempt and say
            # something new each time. The rest can fire on every frame --
            # field below the horizon, pointing beyond the catalog margin,
            # dropped filters, up to three lines a frame -- so each message
            # template is shown once per run (the processor's `reset()`
            # clears `seen`).
            if record.name != "bandaid.catalog":
                key = (record.name, record.msg)
                if key in self.seen:
                    return
                self.seen.add(key)
            self.target(f"bandaid: {_one_line(record.getMessage())}")
        except Exception:  # noqa: BLE001 - a log line must never break a frame
            pass


def _route_bandaid_warnings(log):
    """Attach the one `_BandaidLogHandler` to the ``bandaid`` logger, or
    point an existing one at `log`.

    Found by name rather than class so a re-imported module (a notebook
    re-running its setup cell) does not stack a second handler; the newest
    processor's `log` wins, since an older one may belong to a view that is
    gone, and its once-per-run `seen` set starts over, since a new processor
    is a new run. Propagation and the logger's level are left as bandaid set
    them.
    """
    logger = logging.getLogger("bandaid")
    for handler in logger.handlers:
        if handler.get_name() == _BANDAID_HANDLER_NAME:
            handler.target = log
            handler.seen.clear()
            return handler
    handler = _BandaidLogHandler(log)
    logger.addHandler(handler)
    return handler


def make_bandaid_processor(
    user_meta, results_dir, *, log,
    on_result=None, on_qa=None, provenance=None, clock=time.monotonic,
    on_reflag=None,
):
    """Build the real `process_frame(path, name)` used in the browser.

    This is the one place the repo calls bandaid's pipeline (`prepare_batch`,
    `process_frame`, `write_starlist_set`), so a bandaid signature change
    (the pin in `pixi.toml`) has exactly one call to update.

    `process_frame(path, name)` returns None when the frame was measured and
    its `.star` file written, or a string saying why it was skipped: a batch
    prep failure, a per-frame `FrameError` (bandaid's ``skipped`` outcome, or
    one the writer raises), or an unexpected error inside bandaid (its
    ``error`` outcome, reported as ``<ExceptionType>: <message>``, the same
    text `FrameProcessor` would have produced had it propagated). A
    `FrameMetadataError` from `prepare_batch` (output keys the form and the
    header leave unfilled, or a header keyword on the prep frame that is
    missing or unparsable: DATE-OBS, pointing, gain, NAXIS) is reported as a
    batch prep failure too; an undetectable instrument already arrives as a
    `BatchPrepError`. Any other exception from
    `prepare_batch` that is not a `BatchPrepError`, and any exception outside
    bandaid's per-frame step -- a failed write that is not a `FrameError`, a
    hook that raises -- propagates.
    The `.star` is named `starlist_name(<stem of name>, tag)`, where the tag
    is this build's `provenance_tag` (bandaid and browser-photom SHAs) unless
    ``provenance`` overrides it. After bandaid writes it, its
    `photometry_software` lists get this build's `browser_photom_software`
    entry beside bandaid's (`add_software_entry`); a schema refusal there
    propagates like any other failed write that is not a `FrameError`.

    `user_meta` is read on every frame (by every prep attempt as well as by
    the per-frame step), so the view can keep it live while the form is
    still editable. `results_dir` is a zero-arg callable returning the
    directory to write into, re-read on every frame -- that is how the
    dashboard points frames at the current run's directory (which the kernel
    creates per manifest) through a processor that is only built once per
    session. `log` takes one line of text. `on_result(by_filter)` is called
    after each measured frame's `.star` file is written, with the per-filter
    tables (the dashboard reads the resolved site position from them). `on_qa(name, qa, schema_version)` is called
    once for every
    frame that reached bandaid's per-frame step, measured or not, with the
    frame's final QA record: bandaid's own `FrameResult.qa` (a dict keyed by
    `bandaid.QA_MANIFEST_COLUMNS`, every value a plain str/int/float/bool/
    None), or that record with the ``skipped`` status of `qa_record_skipped`
    when the writer raised a `FrameError` after photometry -- the same row
    bandaid's own `process_batch` would have put in its QA manifest -- and
    the `FrameResult.schema_version` the record was built under (the tester
    reports carry it as ``qa_schema``, so a report says which column set its
    rows follow). A frame
    that never got past batch prep has no record. Floats may be non-finite
    (``g_cut`` is ``inf`` on a sparse frame, ``fwhm`` and
    ``solve_offset_deg`` can be NaN): a sender that needs strict JSON maps
    them to None itself. None of the hooks should raise: an exception
    from `on_result` or `on_qa` would count a frame as failed after the
    frame is already on disk. bandaid, astropy, numpy and scipy are imported here
    rather than at module scope, so the host test environment never needs
    them.

    The environment knobs themselves (warnings filter, keyring
    backend, negative-import cache, pyodide_http, IERS settings) live in
    `env_setup.py`.

    bandaid's WARNING-level log records are forwarded to `log` as one
    ``bandaid: ...`` line each (see `_BandaidLogHandler`). A batch prep that
    fails because every Gaia server failed (its ``__cause__`` is bandaid's
    `GaiaQueryError`) and took longer than `GAIA_SLOW_PREP_S` is not
    retried on the next frame: frames inside a cooldown of
    `GAIA_RETRY_FIRST_S`, doubling per further slow Gaia failure up to
    `GAIA_RETRY_MAX_S`, are skipped without calling bandaid. Any other prep
    failure is retried on the next frame and leaves the cooldown step as it
    is. `clock` is the monotonic clock the prep attempt and the cooldown are
    measured on, injectable for tests. The log line that announces a cooldown
    ends by saying how to retry at once: a new drop, which calls `reset()`.

    Batch prep asks bandaid (`incremental_star_flags`) to build an instrument's
    per-batch star-flag list as the frames arrive (for the Seestar, the
    static list of pixels the camera always replaces, built at the 20th
    frame that reaches the flagger; bandaid PR #199). The frames written
    before the list exists are flagged without it, so the processor keeps
    each one's tables and path and, after every later frame, asks bandaid's
    `reflag_stars` whether the list is settled; when it is, each kept frame's
    `.star` file is written again with the list's flags applied and
    `on_reflag(name, qa, schema_version, reason)` gets the QA record that
    replaces its first one. `reason` is None, except when the rewrite left
    no usable star: the file is then removed, `qa` is a skipped record and
    `reason` says why. Like the other hooks it should not raise. The
    returned callable also has `pending()`, the names of the frames still
    kept (a frame in it may yet be rewritten, so its QA record is not
    final), and `finish()`, to call when a run's frames have run out: it
    lets bandaid build the list from fewer frames (15 to 19) and rewrites
    what is still kept; afterwards nothing is pending. A caller must not
    pass a frame to the processor a second time before `reset()`: every
    bandaid call counts toward the 20 frames.
    """
    from pathlib import Path as _Path

    import env_setup

    env_setup.configure()

    import bandaid
    from bandaid import (
        BatchPrepError,
        FrameError,
        FrameMetadataError,
        GaiaQueryError,
        PhotometryConfig,
        finish_star_flags,
        prepare_batch,
        qa_record_ok,
        qa_record_skipped,
        reflag_stars,
    )

    # Here, at build time, rather than on the first `process_frame` call:
    # nothing of bandaid's runs before this returns, so no warning is missed,
    # and the per-frame path needs no installed-yet flag. The dashboard builds
    # the processor once per session, so "once per processor" is once per
    # session there; a rebuild re-targets the handler instead of adding one.
    log_handler = _route_bandaid_warnings(log)

    from ballet_sgemm import load_cnn

    cnn = load_cnn(log=log)

    # The default config: bandaid's measured-versus-modelled position policy
    # (`CentroidConfig.model_faint_positions`, on by default since bandaid
    # PR #147), which replaced this repo's own `fast_centroid` monkeypatch so
    # the dashboard and the bandaid CLI share one centroid policy. What still
    # separates their outputs (Ballet-backend round-off, issue #8) is
    # described once, in docs/dashboard.md.
    config = PhotometryConfig()
    tag = provenance_tag() if provenance is None else str(provenance)
    software = browser_photom_software()

    def write_starlist(by_filter, star_path):
        """bandaid's writer, then this repo's `photometry_software` entry.

        `bandaid.write_starlist_set` is looked up at call time, not bound
        at build time, so a caller (the tests do) can replace it after this
        runs. Its `FrameError` propagates before anything is added.
        """
        bandaid.write_starlist_set(by_filter, star_path)
        add_software_entry(star_path, software)
    # Batch prep is built from the first dropped frame that `prepare_batch`
    # accepts. Frames arrive one at a time, so each attempt hands it a
    # one-frame batch and a `BatchPrepError` leaves `prep` None for the next
    # frame to retry: the walk bandaid's own CLI does over the whole file
    # list up front (since e29ed5c, bandaid PR #177), one frame per drop.
    # The gaia_* keys are the retry cooldown after a slow Gaia failure:
    # gaia_wait is the current backoff step (None until Gaia first fails
    # slowly, cleared only by reset()), gaia_until the clock time before
    # which prep is not retried (None once the cooldown is lifted), gaia_at
    # when the last slow failure ended.
    # `held` is the frames written before the star-flag list was settled, as
    # (name, .star path, FrameResult); `settled` stops frames being kept once
    # bandaid has answered for every kept frame.
    batch = {"prep": None, "n": 0, "held": [], "settled": False}

    def clear_gaia():
        batch.update(gaia_wait=None, gaia_until=None, gaia_at=None)

    clear_gaia()

    def emit_qa(name, qa, schema_version):
        if on_qa is not None:
            on_qa(name, qa, schema_version)

    prep_options = {"incremental_star_flags": True}

    def rewrite_if_settled(name, star_path, result):
        """Rewrite one kept frame if bandaid's star-flag list is settled.

        Returns True when the frame need not be kept any more. Nothing here
        may raise: this runs inside a later frame's call, and an exception
        would report that frame as failed with its own file already on disk.
        """
        prep = batch["prep"]
        try:
            if not reflag_stars(result.by_filter, prep):
                return False
            before = result.qa.get("n_core_replaced")
            try:
                write_starlist(result.by_filter, star_path)
            except FrameError as exc:
                # Every star is now flagged (`NoUsableStarsError`), or the
                # rewritten list fails validation: the file written earlier
                # is no longer right, so it goes. The frame was already
                # counted as measured; the log line is the only notice.
                try:
                    os.remove(star_path)
                except OSError:
                    pass
                log(f"[reflag] {name}: starlist removed after re-flagging: {exc}")
                if on_reflag is not None:
                    on_reflag(
                        name,
                        qa_record_skipped(
                            name, exc, pointing_offset=result.pointing_offset,
                        ),
                        result.schema_version, str(exc),
                    )
                return True
            qa = qa_record_ok(
                result.file, result.by_filter,
                forced_targets=prep.forced_targets,
                pointing_offset=result.pointing_offset,
            )
            batch["reflagged"].append((before, qa.get("n_core_replaced")))
            if on_reflag is not None:
                on_reflag(name, qa, result.schema_version, None)
        except Exception as exc:  # noqa: BLE001 - see the docstring
            log(f"[reflag] {name}: left as first written "
                f"({type(exc).__name__}: {exc})")
        return True

    def settle_held(when):
        """Try every kept frame; log once when any were rewritten."""
        if not batch["held"]:
            return
        started = time.monotonic()
        kept = len(batch["held"])
        batch["reflagged"] = []
        batch["held"] = [h for h in batch["held"] if not rewrite_if_settled(*h)]
        done = kept - len(batch["held"])
        if done:
            pairs = batch["reflagged"]
            was = sum(b or 0 for b, _ in pairs)
            now = sum(a or 0 for _, a in pairs)
            log(f"Star flags settled {when}: {done} earlier starlist(s) "
                f"written again in {time.monotonic() - started:.2f} s "
                f"(flagged stars in them {was} -> {now}).")

    def process_frame(path, name):
        # `path` is already the MEMFS copy.
        started = time.monotonic()
        if batch["prep"] is None:
            if batch["gaia_until"] is not None:
                now = clock()
                if now < batch["gaia_until"]:
                    # No prep attempt and no bandaid call: with a server
                    # hanging, each retry blocks the kernel for a minute or
                    # more. No QA row either, as for any prep failure.
                    # The cause is left out: it is on the frame that started
                    # the cooldown, runs to a few hundred characters, and a
                    # dozen copies would push everything else out of the log
                    # panel.
                    return (
                        f"{GAIA_COOLDOWN_SKIP_PREFIX}: Gaia failed "
                        f"{int(now - batch['gaia_at'])}s ago (see the first "
                        f"skipped frame){GAIA_COOLDOWN_RETRY_SEP}"
                        f"{math.ceil(batch['gaia_until'] - now)}s"
                    )
                batch["gaia_until"] = None
                log(f"Retrying batch prep ({batch['gaia_wait']} s Gaia cooldown over).")
            # Said before the call, because nothing else is until it returns:
            # bandaid logs nothing until a Gaia server has failed, so a prep
            # whose first server hangs (70 s to bandaid's cap) followed the
            # weights download with over a minute of silence (seen 2026-11-05).
            log(f"Preparing the batch from {name}: star detection, plate solve "
                "and the Gaia query (a Gaia server that hangs costs about 70 s "
                "before the next one is tried)...")
            prep_started = clock()
            try:
                # The form's metadata goes to prep too: since 9baaf7c prep
                # checks the frame can fill the output schema, and observer
                # and site_elev are never in a Seestar header (the form
                # supplies them). A copy, read live like the per-frame call.
                batch["prep"] = prepare_batch(
                    path, cnn=cnn, config=config,
                    user_specific_metadata=dict(user_meta),
                    **prep_options,
                )
            except BatchPrepError as exc:
                # Fatal to *prep*, not to the run: leave it None so a later
                # frame retries, rather than one bad first frame killing all.
                # Too few stars, no usable PSF or a truncated catalog fails
                # fast and the next frame may well succeed, so retry at once;
                # it says nothing about Gaia either way (most of those are
                # raised before the catalog query), so the backoff step is
                # left alone. Every Gaia server failing is about the network,
                # not the frame; when that took minutes (a server hung), back
                # off.
                now = clock()
                took = now - prep_started
                if isinstance(exc.__cause__, GaiaQueryError) and took > GAIA_SLOW_PREP_S:
                    wait = (GAIA_RETRY_FIRST_S if batch["gaia_wait"] is None
                            else min(2 * batch["gaia_wait"], GAIA_RETRY_MAX_S))
                    batch.update(gaia_wait=wait, gaia_until=now + wait, gaia_at=now)
                    log(f"Gaia failed after {took:.0f} s; not retrying batch prep "
                        f"for {wait} s (drop the folder or files again to retry now).")
                # Unchanged for every cause: feedback reports and the view's
                # "[skip]" line show the "batch prep failed: " prefix.
                return f"batch prep failed: {exc}"
            except FrameMetadataError as exc:
                # A `FrameError`, not a `BatchPrepError`, because bandaid
                # raises it about the frame's metadata: a header keyword
                # missing or unparsable on the prep frame (DATE-OBS,
                # pointing, gain, NAXIS) and, since 9baaf7c, output keys
                # neither the header nor `user_meta` fill (e.g. blank form
                # lat/lon on a frame without SITELAT/SITELONG).
                # Uncaught it would reach `FrameProcessor.run` on every frame
                # as "FrameMetadataError: /tmp/<name>: ...". Either way each
                # attempt pays the calibration (the check runs after
                # detection, FWHM and the CNN); what this buys is the skip
                # reason, not less work. Handled as a prep failure:
                # prep stays None, the next frame retries, the Gaia cooldown
                # is left alone, no QA row. `exc.reason` leaves out the MEMFS
                # path, and bandaid's CLI advice ("...; map them in the
                # instrument profile's header_map or supply them with
                # --user-metadata") is cut: a browser user can act on neither.
                # In its place, say who can supply the keys bandaid names
                # ("... lacks required output keys: <k1>, <k2>; map them
                # ..."): the form only when every one is a form field.
                reason = exc.reason
                cut = reason.find("; map them")
                if cut < 0:
                    return f"batch prep failed: {reason}"
                reason = reason[:cut]
                _, sep, names = reason.rpartition("output keys: ")
                keys = set(names.split(", ")) if sep else set()
                who = ("the form or the frame header"
                       if keys and keys <= FORM_METADATA_KEYS
                       else "the frame header")
                return f"batch prep failed: {reason} ({who} has to supply them)"
            # No clear_gaia() here: once prep exists it is never attempted
            # again until `reset()`, which clears the cooldown itself.
            log(f"Batch prep done: {len(batch['prep'].photometry_coords)} photometry stars.")
        prep = batch["prep"]
        # bandaid's own per-frame step (consistency check, alignment,
        # photometry, the no-usable-stars check, and the QA record), the
        # same function its `process_batch` loops over. `label=name` (not
        # `path`) so the error messages, log lines and QA row carry the
        # dropped name, the one the user recognises. `fail_fast=False` turns
        # an unexpected error into an ``error`` result with a QA record
        # instead of an exception, so the row still reaches `on_qa`; the
        # skip text below matches what `FrameProcessor` prints for a raised
        # exception, so the dashboard reads the same either way.
        result = bandaid.process_frame(
            path, prep, user_specific_metadata=dict(user_meta), label=name,
            fail_fast=False,
        )
        qa = result.qa
        if not result.ok:
            emit_qa(name, qa, result.schema_version)
            if isinstance(result.error, FrameError):
                return str(result.error)
            return f"{result.reason_type}: {result.error}"
        by_filter = result.by_filter
        dest = _Path(results_dir())
        star_path = dest / starlist_name(_Path(name).stem, tag)
        try:
            write_starlist(by_filter, star_path)
        except FrameError as exc:
            # A frame-quality error at write time (`StarListValidationError`)
            # is this frame's problem, skipped like any other. Its QA row is
            # built as `process_batch` builds it since bandaid 702c844: the
            # frame was photometered, so the row keeps what was measured and
            # only its status changes. Anything else is a systemic write
            # failure and propagates.
            qa = {**qa, "status": qa_record_skipped(name, exc)["status"]}
            emit_qa(name, qa, result.schema_version)
            return str(exc)
        # One line per frame. The
        # dashboard's counters alone cannot answer "is this actually faster
        # than 3.4 s/frame?", which is the whole reason for this design. The
        # time is the whole call (prep on the first frame, write included);
        # bandaid's own step is `result.elapsed_s`.
        batch["n"] += 1
        if not batch["settled"]:
            # Keep this frame until bandaid's star-flag list is settled, and
            # ask about every kept frame now that one more has been counted.
            # Only a measured frame is kept (a skipped one has no tables to
            # ask with), so "nothing kept" means "settled" only here, right
            # after a frame was added. Before the per-frame line, so its
            # time includes the rewrites on the frame that settles them.
            batch["held"].append((name, star_path, result))
            settle_held(f"at frame {batch['n']}")
            batch["settled"] = not batch["held"]
        l4 = by_filter["L4"]
        log(f"[{batch['n']:>3d}] {time.monotonic() - started:5.1f}s  {name}  "
            f"{len(l4)} stars  fwhm={l4.meta['fwhm']:.2f}px")
        emit_qa(name, qa, result.schema_version)
        if on_result is not None:
            on_result(by_filter)
        return None

    def reset():
        # Called by the view on every new manifest. Batch prep is a
        # judgement about one folder's first frame (Gaia catalog, WCS,
        # photometry coords); running a second folder against it either
        # skips every frame with a misleading reason or silently
        # photometers the wrong catalog. The Gaia disk cache keeps re-prep
        # cheap when the next folder really is the same field.
        batch["prep"] = None
        batch["n"] = 0
        # The star-flag builder belongs to the prep, so the frames kept for
        # it go with it; their files stay as written.
        batch["held"] = []
        batch["settled"] = False
        # A new folder gets an immediate attempt: re-dropping is how a tester
        # says "try again now", and it may be a different field.
        clear_gaia()
        # And a new run shows each once-per-run bandaid warning afresh.
        log_handler.seen.clear()

    def finish():
        # Called by the view when a run's frames have run out (finished or
        # stopped). With 15 to 19 frames counted bandaid builds the list
        # now; with fewer it logs a WARNING and the kept frames stay as
        # written. Must not raise: the run's files are already on disk.
        if batch["prep"] is None or batch["settled"]:
            return
        try:
            finish_star_flags(batch["prep"])
            settle_held("at the end of the run")
        except Exception as exc:  # noqa: BLE001 - see above
            log(f"[reflag] end-of-run star flags failed: {type(exc).__name__}: {exc}")
        batch["held"] = []
        batch["settled"] = True

    def pending():
        return frozenset(name for name, _path, _result in batch["held"])

    process_frame.reset = reset
    process_frame.finish = finish
    process_frame.pending = pending
    return process_frame


# --------------------------------------------------------------------------
# The notebook entry point
# --------------------------------------------------------------------------


def run_dashboard():
    """Build and display the dashboard. This is all the notebook calls.

    The real bandaid pipeline is built lazily, on the first dropped frame --
    so the page renders (and the form is usable) without waiting on the
    39 MB weights download.
    """
    from dashboard_view import DashboardView

    return DashboardView().display()
