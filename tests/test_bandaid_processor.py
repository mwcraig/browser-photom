"""make_bandaid_processor's own logic, with bandaid stubbed out.

The host env never installs bandaid, so these tests put fake `bandaid`,
`env_setup` and `ballet_sgemm` modules in `sys.modules` for the duration of
each test; `make_bandaid_processor` imports them lazily, so it picks up the
fakes. What is under test is the code around bandaid's calls: routing
bandaid's warnings to the dashboard log, and the batch-prep retry policy.
"""

import logging
import sys
import types
from pathlib import Path

import pytest
from aavso_starlist_schema import SCHEMA_VERSION, StarItem, StarList, StarListSet

from photom_dashboard import (
    BANDAID_LOG_MAX_CHARS,
    GAIA_RETRY_FIRST_S,
    GAIA_RETRY_MAX_S,
    GAIA_SLOW_PREP_S,
    make_bandaid_processor,
)


class BatchPrepError(Exception):
    pass


class GaiaQueryError(Exception):
    pass


class FrameError(Exception):
    pass


class FrameMetadataError(FrameError):
    def __init__(self, reason, *, file=None):
        self.reason = reason
        self.file = file
        super().__init__(reason)

    def __str__(self):
        return f"{self.file}: {self.reason}" if self.file is not None else self.reason


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


BANDAID_ENTRY = "bandaid 0.1.dev1046+g702c844fb"


def starlist_set_json(n_lists=1):
    """A schema-valid `.star` document with bandaid's entry only, as
    bandaid's own writer leaves it (`model_dump_json(indent=2)`)."""
    star_list = StarList.from_examples().model_dump()
    star_list["photometry_software"] = [BANDAID_ENTRY]
    star_list["staritems"] = [StarItem.from_examples().model_dump()]
    return StarListSet.model_validate(
        {"schema_version": SCHEMA_VERSION, "star_lists": [star_list] * n_lists}
    ).model_dump_json(indent=2)


class Table(list):
    meta = {"fwhm": 3.0}
    # Set by the stub's reflag_stars: the list's flags are in this table.
    flagged = False


class FakeBandaid(types.ModuleType):
    """Just enough of bandaid's surface for `make_bandaid_processor`."""

    BatchPrepError = BatchPrepError
    FrameError = FrameError
    FrameMetadataError = FrameMetadataError
    GaiaQueryError = GaiaQueryError

    def __init__(self):
        super().__init__("bandaid")
        self.prep_calls = []
        # The user_specific_metadata each prep attempt was given, in order.
        self.prep_metadata = []
        self.frame_calls = []
        # (exception, seconds the attempt takes) pairs to play out in order;
        # once they run out, prep succeeds instantly.
        self.prep_outcomes = []
        self.clock = None
        # Keyword arguments each prep attempt got beyond the usual three.
        self.prep_options = []
        # Incremental star flags: the stub's list is "built" once this many
        # frames have been through process_frame (bandaid's is 20), or at
        # finish_star_flags with at least `finish_at`.
        self.build_at = 3
        self.finish_at = 2
        self.built = False
        self.finished = False
        self.writes = []
        self.write_error = None

    def PhotometryConfig(self):  # noqa: N802 - mirrors bandaid's class name
        return object()

    def prepare_batch(self, path, *, cnn, config, user_specific_metadata, **options):
        self.prep_calls.append(path)
        self.prep_metadata.append(user_specific_metadata)
        self.prep_options.append(options)
        if self.prep_outcomes:
            exc, took = self.prep_outcomes.pop(0)
            self.clock.now += took
            raise exc
        return types.SimpleNamespace(photometry_coords=[1, 2, 3], forced_targets=None)

    def process_frame(self, path, prep, *, user_specific_metadata, label, fail_fast):
        self.frame_calls.append(label)
        return types.SimpleNamespace(
            ok=True, qa={"file": label, "status": "ok", "fwhm": 3.2},
            schema_version=1,
            by_filter={"L4": Table([1, 2])}, error=None, reason_type=None,
            pointing_offset=0.0, file=label,
        )

    def write_starlist_set(self, by_filter, dest):
        if self.write_error is not None and by_filter["L4"].flagged:
            raise self.write_error
        self.writes.append((str(dest), by_filter["L4"].flagged))
        Path(dest).write_text(starlist_set_json())

    def reflag_stars(self, by_filter, prep):
        if len(self.frame_calls) >= self.build_at:
            self.built = True
        if not self.built:
            return False
        by_filter["L4"].flagged = True
        return True

    def finish_star_flags(self, prep):
        self.finished = True
        if len(self.frame_calls) >= self.finish_at:
            self.built = True

    def qa_record_ok(self, file, by_filter, *, forced_targets=None, pointing_offset=None):
        return {"file": file, "status": "ok", "n_core_replaced": 5}

    def qa_record_skipped(self, name, exc, *, pointing_offset=None):
        return {"file": name, "status": "skipped"}


GAIA_REASON = (
    "batch prep failed: could not query Gaia for the field at "
    "(26.0481, 12.7537): no Gaia server answered the query"
)


def gaia_failure(took=68.0):
    """Every server failed, after `took` seconds (68 s: run A's CfA 504)."""
    try:
        try:
            raise GaiaQueryError("no Gaia server answered the query")
        except GaiaQueryError as cause:
            raise BatchPrepError(
                "could not query Gaia for the field at (26.0481, 12.7537): "
                "no Gaia server answered the query"
            ) from cause
    except BatchPrepError as exc:
        return exc, took


def other_failure(took=0.2):
    try:
        try:
            raise ValueError("too few")
        except ValueError as cause:
            raise BatchPrepError("cannot measure an FWHM on a.fit: too few stars") from cause
    except BatchPrepError as exc:
        return exc, took


# What bandaid 98183ca logs per failed server from the browser: the first
# line of the JS error, which for a refused host names the failed URL.
SERVER_WARNING = "Gaia query to %s failed, skipping it: %s"
CFA_FAILURE = (
    "JsGenericError: NetworkError: Failed to execute 'send' on 'XMLHttpRequest': "
    "Failed to load 'https://vizier.cfa.harvard.edu/viz-bin/votable'."
)


def cooldown_line(wait, took=68):
    return (f"Gaia failed after {took} s; not retrying batch prep for {wait} s"
            " (drop the folder or files again to retry now).")


@pytest.fixture
def fake(monkeypatch):
    bandaid = FakeBandaid()
    monkeypatch.setitem(sys.modules, "bandaid", bandaid)
    monkeypatch.setitem(
        sys.modules, "env_setup",
        types.SimpleNamespace(configure=lambda: None),
    )
    monkeypatch.setitem(
        sys.modules, "ballet_sgemm",
        types.SimpleNamespace(load_cnn=lambda log=print: object()),
    )
    logger = logging.getLogger("bandaid")
    before = list(logger.handlers)
    yield bandaid
    # The handler is process-global; leave the logger as we found it.
    logger.handlers[:] = before


@pytest.fixture
def build(fake, tmp_path):
    def build(user_meta=None, **kw):
        lines = []
        clock = Clock()
        fake.clock = clock
        qa = []
        proc = make_bandaid_processor(
            {} if user_meta is None else user_meta, lambda: tmp_path,
            log=lines.append, provenance="tag", clock=clock,
            on_qa=lambda *a: qa.append(a), **kw,
        )
        return proc, lines, clock, qa
    return build


def our_handlers():
    return [h for h in logging.getLogger("bandaid").handlers
            if h.get_name() == "browser-photom-dashboard-log"]


# -- bandaid's warnings in the dashboard log ---------------------------------


def test_a_bandaid_warning_reaches_the_log_whole(build):
    # bandaid's longest real line (the CfA host has the longest name) must
    # fit under the cap: nothing of it is cut.
    _proc, lines, _clock, _qa = build()
    logging.getLogger("bandaid.catalog").warning(
        SERVER_WARNING, "vizier.cfa.harvard.edu", CFA_FAILURE,
    )
    assert lines == ["bandaid: " + SERVER_WARNING % ("vizier.cfa.harvard.edu", CFA_FAILURE)]
    assert 190 < len(lines[0]) - len("bandaid: ") <= BANDAID_LOG_MAX_CHARS


def test_a_multi_line_warning_keeps_its_first_line_only(build):
    _proc, lines, _clock, _qa = build()
    logging.getLogger("bandaid.catalog").warning(
        SERVER_WARNING, "vizier.cds.unistra.fr", "OSError: refused\nsecond line",
    )
    assert lines == [
        "bandaid: Gaia query to vizier.cds.unistra.fr failed, skipping it: "
        "OSError: refused…"
    ]


def test_an_over_long_warning_is_cut_to_the_line_limit(build):
    _proc, lines, _clock, _qa = build()
    # Nothing bandaid says today is this long; the cap is for whatever a
    # future version or a library below it says in one breath.
    logging.getLogger("bandaid.catalog").warning(
        SERVER_WARNING, "vizier.cfa.harvard.edu",
        "JsGenericError: NetworkError: " + "at Module._apply_try_catch (xpython.js:7:1950) " * 40,
    )
    [line] = lines
    body = line.removeprefix("bandaid: ")
    assert BANDAID_LOG_MAX_CHARS - 2 <= len(body) <= BANDAID_LOG_MAX_CHARS
    assert body.endswith("…")
    assert body.startswith("Gaia query to vizier.cfa.harvard.edu failed")
    assert "NetworkError" in body


def test_info_records_and_frame_skips_bandaid_returns_are_not_forwarded(build):
    _proc, lines, _clock, _qa = build()
    logger = logging.getLogger("bandaid.scripts")
    logger.setLevel(logging.INFO)
    try:
        logger.info("CNN-class magnitude cut")
        # bandaid's per-frame skip warning carries exc_info and comes back to
        # the view as a skip reason, which it logs itself.
        logger.warning("skipping %s: %s", "a.fit", "no stars", exc_info=FrameError("x"))
    finally:
        logger.setLevel(logging.NOTSET)
    assert lines == []


def test_the_handler_is_installed_once_and_follows_the_newest_log(build):
    _p1, first, _c1, _q1 = build()
    logging.getLogger("bandaid.photometry").warning("once per run")
    _p2, second, _c2, _q2 = build()
    assert len(our_handlers()) == 1
    logging.getLogger("bandaid").warning("hello")
    assert first == ["bandaid: once per run"] and second == ["bandaid: hello"]
    # A rebuilt processor is a new run and its once-per-run warnings start
    # over.
    logging.getLogger("bandaid.photometry").warning("once per run")
    assert second[-1] == "bandaid: once per run"


def test_a_failing_log_callback_does_not_break_bandaid(fake, tmp_path):
    def broken(_message):
        raise RuntimeError("view is gone")

    make_bandaid_processor({}, lambda: tmp_path, log=broken, provenance="t")
    logging.getLogger("bandaid").warning("still fine")  # must not raise


def test_per_frame_warnings_are_shown_once_per_run_and_again_after_reset(build):
    proc, lines, _clock, _qa = build()
    horizon = "Field center is %.1f deg below the horizon"
    for alt in (3.0, 4.0, 5.0):  # different args, same template
        logging.getLogger("bandaid.photometry").warning(horizon, alt)
    logging.getLogger("bandaid.writers").warning("%s: dropping filter(s) %s", "a", "TB")
    logging.getLogger("bandaid.writers").warning("%s: dropping filter(s) %s", "b", "TB")
    assert lines == [
        "bandaid: Field center is 3.0 deg below the horizon",
        "bandaid: a: dropping filter(s) TB",
    ]
    proc.reset()  # a new manifest
    logging.getLogger("bandaid.photometry").warning(horizon, 6.0)
    assert lines[-1] == "bandaid: Field center is 6.0 deg below the horizon"


def test_catalog_warnings_are_always_shown(build):
    _proc, lines, _clock, _qa = build()
    for _ in range(2):
        logging.getLogger("bandaid.catalog").warning(
            SERVER_WARNING, "vizier.cds.unistra.fr", "OSError: refused",
        )
    assert len(lines) == 2


# -- batch prep retries ------------------------------------------------------


PREP_LINE = ("Preparing the batch from a.fit: star detection, plate solve and the "
             "Gaia query (a Gaia server that hangs costs about 70 s before the "
             "next one is tried)...")


def test_prep_is_announced_before_the_call_and_only_when_it_is_attempted(build, fake):
    # The line comes before prepare_batch runs, so a hung Gaia server is not
    # a minute of silence; and only on frames that attempt prep: not once
    # prep exists, and not for a frame skipped inside a Gaia cooldown.
    proc, lines, clock, _qa = build()
    assert proc("a.fit", "a.fit") is None
    assert lines[:2] == [PREP_LINE, "Batch prep done: 3 photometry stars."]
    assert len(lines) == 3  # then the frame's own line
    assert proc("b.fit", "b.fit") is None
    assert len(lines) == 4

    proc, lines, clock, _qa = build()
    fake.build_at = 99  # no star-flag line among the ones checked below
    fake.prep_outcomes = [gaia_failure()]
    proc("a.fit", "a.fit")
    assert lines[0] == PREP_LINE
    clock.now += 12
    proc("b.fit", "b.fit")
    assert lines.count(PREP_LINE) == 1
    clock.now += GAIA_RETRY_FIRST_S
    assert proc("c.fit", "c.fit") is None
    assert lines[-4:-1] == [
        f"Retrying batch prep ({GAIA_RETRY_FIRST_S} s Gaia cooldown over).",
        PREP_LINE.replace("from a.fit", "from c.fit"),
        "Batch prep done: 3 photometry stars.",
    ]


def test_a_non_gaia_prep_failure_retries_on_the_next_frame(build, fake):
    proc, lines, _clock, qa = build()
    fake.prep_outcomes = [other_failure()]
    assert proc("a.fit", "a.fit") == "batch prep failed: cannot measure an FWHM on a.fit: too few stars"
    assert qa == []
    assert proc("b.fit", "b.fit") is None
    assert fake.prep_calls == ["a.fit", "b.fit"]
    assert not any("Gaia failed" in line or "cooldown" in line for line in lines)


def test_prep_gets_a_copy_of_the_live_form_metadata(build, fake):
    # bandaid 9baaf7c's prepare_batch checks the prep frame can fill the
    # output schema, and observer and site_elev come only from the form.
    user_meta = {"observer": "XYZ", "site_elev": 100.0}
    proc, _lines, _clock, _qa = build(user_meta=user_meta)
    fake.prep_outcomes = [other_failure()]
    proc("a.fit", "a.fit")
    # A copy: editing the form afterwards does not rewrite what prep saw...
    user_meta["site_elev"] = 250.0
    assert fake.prep_metadata == [{"observer": "XYZ", "site_elev": 100.0}]
    # ...but the edit reaches the next prep attempt.
    assert proc("b.fit", "b.fit") is None
    assert fake.prep_metadata[1] == {"observer": "XYZ", "site_elev": 250.0}


def missing_keys_failure(keys):
    # A hand copy of bandaid 9baaf7c's message; the source of truth is
    # `_check_output_metadata` in bandaid's photometry.py.
    return FrameMetadataError(
        "the metadata of the frame the batch is prepared from lacks required "
        f"output keys: {keys}; map them in the instrument "
        "profile's header_map or supply them with --user-metadata",
        file="/tmp/a.fit",
    ), 2.0


MISSING_KEYS_PREFIX = (
    "batch prep failed: the metadata of the frame the batch is prepared from "
    "lacks required output keys: "
)


def test_missing_output_metadata_in_prep_is_a_prep_failure(build, fake):
    # Blank form lat/lon on a frame without SITELAT/SITELONG: bandaid
    # 9baaf7c's prep raises FrameMetadataError, a FrameError.
    proc, lines, _clock, qa = build()
    fake.prep_outcomes = [missing_keys_failure("site_lat, site_lon")]
    assert proc("a.fit", "a.fit") == (
        MISSING_KEYS_PREFIX
        + "site_lat, site_lon (the form or the frame header has to supply them)"
    )
    assert qa == []
    # Prep is retried at once on the next frame, with no Gaia cooldown.
    assert proc("b.fit", "b.fit") is None
    assert len(fake.prep_calls) == 2
    assert not any("Gaia failed" in line or "cooldown" in line for line in lines)


def test_a_missing_key_the_form_cannot_supply_points_at_the_header(build, fake):
    proc, _lines, _clock, _qa = build()
    fake.prep_outcomes = [missing_keys_failure("exposure, site_lat")]
    assert proc("a.fit", "a.fit") == (
        MISSING_KEYS_PREFIX
        + "exposure, site_lat (the frame header has to supply them)"
    )


def test_other_prep_metadata_errors_keep_their_reason_without_the_path(build, fake):
    proc, _lines, _clock, qa = build()
    reason = (
        "no observation time in the metadata of the frame the batch is "
        "prepared from (obs_time, usually DATE-OBS)"
    )
    fake.prep_outcomes = [(FrameMetadataError(reason, file="/tmp/a.fit"), 0.5)]
    assert proc("a.fit", "a.fit") == "batch prep failed: " + reason
    assert qa == []
    assert proc("b.fit", "b.fit") is None


@pytest.mark.parametrize("took", [0.3, GAIA_SLOW_PREP_S])
def test_a_fast_gaia_failure_retries_on_the_next_frame(build, fake, took):
    # Every server refusing fails in ~0.3 s; retrying that costs nothing.
    proc, lines, _clock, _qa = build()
    fake.prep_outcomes = [gaia_failure(took)]
    assert proc("a.fit", "a.fit") == GAIA_REASON
    assert proc("b.fit", "b.fit") is None
    assert fake.prep_calls == ["a.fit", "b.fit"]
    assert not any("not retrying" in line for line in lines)


def test_a_slow_gaia_failure_keeps_its_reason_and_starts_a_cooldown(build, fake):
    proc, lines, clock, qa = build()
    fake.prep_outcomes = [gaia_failure(GAIA_SLOW_PREP_S + 1)]
    assert proc("a.fit", "a.fit") == GAIA_REASON
    assert lines[-1] == cooldown_line(GAIA_RETRY_FIRST_S, took=GAIA_SLOW_PREP_S + 1)

    clock.now += 12
    assert proc("b.fit", "b.fit") == (
        "batch prep not retried: Gaia failed 12s ago (see the first skipped "
        "frame), next retry in 48s"
    )
    # Neither prep nor bandaid's per-frame step ran, and no QA row was made.
    assert fake.prep_calls == ["a.fit"]
    assert fake.frame_calls == []
    assert qa == []


def test_the_first_frame_after_the_cooldown_retries_prep(build, fake):
    proc, lines, clock, _qa = build()
    fake.prep_outcomes = [gaia_failure()]
    proc("a.fit", "a.fit")
    assert lines[-1] == cooldown_line(GAIA_RETRY_FIRST_S)
    clock.now += GAIA_RETRY_FIRST_S
    assert proc("b.fit", "b.fit") is None
    assert fake.prep_calls == ["a.fit", "b.fit"]
    assert f"Retrying batch prep ({GAIA_RETRY_FIRST_S} s Gaia cooldown over)." in lines
    assert lines[-2].startswith("Batch prep done")


def test_each_further_slow_gaia_failure_doubles_the_cooldown_up_to_the_cap(build, fake):
    proc, lines, clock, _qa = build()
    fake.prep_outcomes = [gaia_failure() for _ in range(7)]
    waits = []
    for i in range(7):
        proc(f"{i}.fit", f"{i}.fit")
        waits.append(int(lines[-1].split(" for ")[1].split(" s")[0]))
        # One second short of the cooldown is still skipped...
        clock.now += waits[-1] - 1
        assert proc("x.fit", "x.fit").startswith("batch prep not retried")
        clock.now += 1
    assert waits == [60, 120, 240, 480, 600, 600, 600]
    assert GAIA_RETRY_MAX_S == 600
    assert len(fake.prep_calls) == 7


def test_a_non_gaia_failure_after_a_gaia_retry_leaves_the_backoff_step_alone(build, fake):
    # Too few stars (like the instrument and edge-margin checks) is raised
    # before bandaid's catalog query, so it says nothing about Gaia: the next
    # slow Gaia failure continues the ladder at 120 s rather than restarting
    # at 60 s. Otherwise one cloudy frame per window would pin the backoff
    # at its first step while Gaia stays down.
    proc, lines, clock, _qa = build()
    fake.prep_outcomes = [gaia_failure(), other_failure(), gaia_failure()]
    proc("a.fit", "a.fit")
    clock.now += 60
    assert proc("b.fit", "b.fit").startswith("batch prep failed: cannot measure an FWHM")
    # ...and, being fast and not Gaia, it is retried on the very next frame.
    assert proc("c.fit", "c.fit") == GAIA_REASON
    assert fake.prep_calls == ["a.fit", "b.fit", "c.fit"]
    assert lines[-1] == cooldown_line(2 * GAIA_RETRY_FIRST_S)


def test_a_new_drop_after_a_successful_retry_starts_again_at_the_first_step(build, fake):
    # Success clearing the backoff is not observable on its own: once prep
    # exists it is never attempted again until reset(), which clears the
    # cooldown anyway. What a tester sees is this sequence.
    proc, lines, clock, _qa = build()
    fake.prep_outcomes = [gaia_failure(), gaia_failure()]
    proc("a.fit", "a.fit")
    clock.now += 60
    proc("b.fit", "b.fit")
    assert lines[-1] == cooldown_line(120)
    clock.now += 120
    assert proc("c.fit", "c.fit") is None
    proc.reset()
    fake.prep_outcomes = [gaia_failure()]
    proc("d.fit", "d.fit")
    assert lines[-1] == cooldown_line(GAIA_RETRY_FIRST_S)


def test_reset_clears_the_cooldown(build, fake):
    proc, lines, clock, _qa = build()
    fake.prep_outcomes = [gaia_failure(), gaia_failure(), gaia_failure()]
    proc("a.fit", "a.fit")
    clock.now += 60
    proc("b.fit", "b.fit")  # now at 120 s
    proc.reset()  # the tester drops the folder again
    clock.now += 1
    # Retried at once, and a fresh failure starts again from the first step.
    proc("c.fit", "c.fit")
    assert fake.prep_calls == ["a.fit", "b.fit", "c.fit"]
    assert lines[-1] == cooldown_line(GAIA_RETRY_FIRST_S)


# -- incremental star flags (bandaid PR #199) ---------------------------------


def test_a_frame_the_writer_rejects_keeps_its_measured_numbers(fake, build, tmp_path):
    # bandaid 702c844's `process_batch` keeps a photometered frame's
    # diagnostics when the writer rejects its starlist, and changes only the
    # status; the dashboard's row must be the same one.
    def write(by_filter, dest):
        raise FrameError("observer: String should match pattern '^[A-Z]{2,7}$'")

    fake.write_starlist_set = write
    proc, _, _, qa = build()
    assert proc("/tmp/a.fit", "a.fit") == (
        "observer: String should match pattern '^[A-Z]{2,7}$'"
    )
    assert [(name, record) for name, record, _ in qa] == [
        ("a.fit", {"file": "a.fit", "status": "skipped", "fwhm": 3.2}),
    ]
    assert list(tmp_path.glob("*.star")) == []


def test_star_flags_rewrite_the_kept_frames_once_the_list_is_built(fake, build):
    reflagged = []
    proc, lines, _, _ = build(
        on_reflag=lambda *a: reflagged.append(a),
    )
    for name in "abcd":
        assert proc(f"/tmp/{name}.fit", f"{name}.fit") is None
    assert fake.prep_options == [{"incremental_star_flags": True}]
    # Four first writes without the list, then a, b and c again with it (c is
    # the frame the list was built on; bandaid has already flagged it, and
    # writing it again changes nothing). d came after: it is not kept.
    stems = [(Path(dest).name.split(".")[0], flagged) for dest, flagged in fake.writes]
    assert stems == [
        ("a", False), ("b", False), ("c", False),
        ("a", True), ("b", True), ("c", True),
        ("d", False),
    ]
    assert [(name, qa["n_core_replaced"], reason) for name, qa, _, reason in reflagged] == [
        ("a.fit", 5, None), ("b.fit", 5, None), ("c.fit", 5, None),
    ]
    settled = [line for line in lines if line.startswith("Star flags settled")]
    assert len(settled) == 1 and "at frame 3: 3 earlier starlist(s)" in settled[0]
    assert proc.pending() == frozenset()
    # Each frame went to bandaid exactly once.
    assert fake.frame_calls == ["a.fit", "b.fit", "c.fit", "d.fit"]
    proc.finish()
    assert not fake.finished  # already settled: nothing to finish


def test_star_flags_finish_settles_a_short_run(fake, build):
    proc, lines, _, _ = build()
    for name in "ab":
        proc(f"/tmp/{name}.fit", f"{name}.fit")
    assert len(fake.writes) == 2
    assert proc.pending() == {"a.fit", "b.fit"}
    proc.finish()
    assert proc.pending() == frozenset()
    assert fake.finished
    assert [flagged for _, flagged in fake.writes] == [False, False, True, True]
    assert any("at the end of the run: 2 earlier" in line for line in lines)
    proc.finish()  # a second call has nothing left to do
    assert len(fake.writes) == 4


def test_star_flags_finish_with_too_few_frames_leaves_files_as_written(fake, build):
    proc, lines, _, _ = build()
    proc("/tmp/a.fit", "a.fit")
    proc.finish()
    assert fake.finished and len(fake.writes) == 1
    assert not any("Star flags settled" in line for line in lines)


def test_star_flags_a_skipped_first_frame_does_not_end_the_keeping(fake, build):
    # Only measured frames are kept, so "nothing kept" must not be read as
    # "settled" after a frame that was skipped.
    proc, _, _, _ = build()
    ok = fake.process_frame
    fake.process_frame = lambda path, prep, **kw: types.SimpleNamespace(
        ok=False, qa={"file": kw["label"]}, schema_version=1, by_filter={},
        error=FrameError("no WCS"), reason_type="WCSSolveError",
        pointing_offset=None, file=kw["label"],
    )
    assert proc("/tmp/a.fit", "a.fit") == "no WCS"
    fake.process_frame = ok
    for name in "bcd":
        proc(f"/tmp/{name}.fit", f"{name}.fit")
    rewritten = [Path(dest).name.split(".")[0] for dest, flagged in fake.writes if flagged]
    assert rewritten == ["b", "c", "d"]


def test_star_flags_reset_drops_the_kept_frames(fake, build):
    proc, _, _, _ = build()
    for name in "ab":
        proc(f"/tmp/{name}.fit", f"{name}.fit")
    proc.reset()
    fake.frame_calls.clear()
    for name in "xyz":
        proc(f"/tmp/{name}.fit", f"{name}.fit")
    rewritten = [Path(dest).name.split(".")[0] for dest, flagged in fake.writes if flagged]
    assert rewritten == ["x", "y", "z"]
    assert len(fake.prep_calls) == 2


def test_star_flags_a_rewrite_with_no_usable_star_removes_the_file(fake, build, tmp_path):
    reflagged = []
    proc, lines, _, _ = build(
        on_reflag=lambda *a: reflagged.append(a),
    )
    proc("/tmp/a.fit", "a.fit")
    proc("/tmp/b.fit", "b.fit")
    assert len(list(tmp_path.glob("*.star"))) == 2
    fake.write_error = FrameError("no usable stars in any filter")
    # The third frame settles the list; its own call must still succeed.
    assert proc("/tmp/c.fit", "c.fit") is None
    assert [p.name.split(".")[0] for p in tmp_path.glob("*.star")] == []
    # Each gets a skipped record and the reason, in place of its first one.
    assert [(name, qa["status"], reason) for name, qa, _, reason in reflagged] == [
        (n, "skipped", "no usable stars in any filter") for n in ("a.fit", "b.fit", "c.fit")
    ]
    assert sum("starlist removed after re-flagging" in line for line in lines) == 3


def test_star_flags_a_failing_reflag_never_fails_the_frame(fake, build):
    proc, lines, _, _ = build()

    def boom(by_filter, prep):
        raise KeyError("TR")

    fake.reflag_stars = boom
    # reflag_stars is bound at build time, so rebuild with the broken one.
    proc, lines, _, _ = build()
    assert proc("/tmp/a.fit", "a.fit") is None
    assert any("left as first written (KeyError" in line for line in lines)


# -- browser-photom's entry in photometry_software ----------------------------


@pytest.fixture
def build_info(monkeypatch, tmp_path):
    (tmp_path / "build_info.py").write_text(
        'BANDAID_SHA = "702c844"\nBROWSER_PHOTOM_SHA = "848936b"\nVERSION = "0.1.0"\n'
    )
    monkeypatch.delitem(sys.modules, "build_info", raising=False)
    monkeypatch.syspath_prepend(str(tmp_path))


def software_lists(path):
    return [sl.photometry_software
            for sl in StarListSet.model_validate_json(Path(path).read_text()).star_lists]


def test_a_written_starlist_names_bandaid_and_browser_photom(fake, build, tmp_path, build_info):
    proc, _, _, _ = build()
    assert proc("/tmp/a.fit", "a.fit") is None
    [star] = tmp_path.glob("*.star")
    assert software_lists(star) == [[BANDAID_ENTRY, "browser-photom 0.1.0+g848936b"]]


def test_a_rewritten_starlist_names_browser_photom_once(fake, build, tmp_path, build_info):
    proc, _, _, _ = build()
    for name in ("a", "b", "c"):
        assert proc(f"/tmp/{name}.fit", f"{name}.fit") is None
    # The third frame settles the flags and all three are written again.
    assert [flagged for _, flagged in fake.writes] == [False] * 3 + [True] * 3
    stars = sorted(tmp_path.glob("*.star"))
    assert len(stars) == 3
    for star in stars:
        assert software_lists(star) == [[BANDAID_ENTRY, "browser-photom 0.1.0+g848936b"]]

