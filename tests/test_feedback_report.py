"""feedback_report: the kernel's half of the opt-in tester reports.

Every chunk the worker receives is validated against
`feedback/report.schema.json` and refused whole on any mismatch, so the
tests here build real chunks -- from realistic and from deliberately hostile
QA records, reasons, names and comments -- and validate each one against
that same file with `jsonschema`. `build_chunk` assembles a chunk the way
`buildReportChunk` in dropzone.js does (the JS tests pin that side).

Also: the copied QA column list against the pinned bandaid checkout and the
schema, the build-time endpoint (`write_build_info.py`, `feedback_url()`).
"""

import ast
import json
import math
import subprocess
import sys
from pathlib import Path

import jsonschema
import pytest

from feedback_report import (
    COMMENT_MAX_CHARS,
    FAILURE_REASONS,
    NO_QA_STATUS,
    QA_COLUMNS,
    ROWS_PER_CHUNK,
    build_chunk,
    build_header,
    chunk_json,
    clean_comment,
    clean_failure,
    clean_row,
    endpoint_url,
    new_report_id,
    obscode_problem,
    site_degrees,
)
from photom_dashboard import feedback_url

REPO_ROOT = Path(__file__).resolve().parent.parent
SCHEMA_PATH = REPO_ROOT / "feedback" / "report.schema.json"
BANDAID_SCRIPTS = REPO_ROOT / "bandaid-src" / "src" / "bandaid" / "scripts.py"
WRITE_SCRIPT = REPO_ROOT / "scripts" / "write_build_info.py"

REPORT_ID = "0123456789abcdef0123456789abcdef"


@pytest.fixture(scope="module")
def validator():
    schema = json.loads(SCHEMA_PATH.read_text())
    jsonschema.Draft202012Validator.check_schema(schema)
    return jsonschema.Draft202012Validator(schema)


def valid(validator, chunk):
    # Through JSON and back, as the worker sees it: a tuple or a non-finite
    # float that survived would show up here, not just in the validator.
    wire = json.loads(chunk_json(chunk))
    errors = sorted(validator.iter_errors(wire), key=lambda e: list(e.path))
    assert not errors, "\n".join(f"{list(e.path)}: {e.message}" for e in errors)
    return wire


def header(**kw):
    args = dict(report_id=REPORT_ID, obscode="XXXX", site_lat=39.7, site_lon=-105.2,
                build="bandaid-d6ba44a.browser-photom-4840cff-dirty", qa_schema=1,
                comment="", n_total=3, n_processed=1, n_skipped=1, median_s=3.4)
    args.update(kw)
    return build_header(**args)


def ok_qa(name="Light_EY_UMa_001.fit"):
    """A measured frame's record, shaped like bandaid's qa_record_ok, with the
    non-finite floats FrameResult's docstring warns about."""
    return {
        "file": name, "status": "ok", "n_detected": 412, "sky_median": 1234.5678901,
        "fwhm": float("nan"), "wcs_solved": True, "pointing_offset_deg": 0.0123,
        "wcs_pixscale": 2.39, "solve_offset_deg": float("nan"), "n_good_stars": 120,
        "n_snr20": 80, "dropped_filters": "TB", "n_centroid_drift": 3,
        "n_drift_rejected": 1, "n_forced_measured": None, "n_edge_dropped": 4,
        "g_cut": float("inf"), "n_cnn_class": 25, "plane_fallback": False,
        "plane_n_used": 18, "plane_n_clipped": 2, "plane_rms": 0.11,
        "plane_dx_center": -0.02, "plane_dy_center": 0.03, "plane_dx_slope_x": 1e-4,
        "plane_dx_slope_y": -2e-4, "plane_dy_slope_x": 3e-5, "plane_dy_slope_y": 0.0,
        "n_core_replaced": 2,
    }


def skipped_qa(name="b.fit", kind="WCSSolveError"):
    """qa_record_skipped's shape: every column present, mostly None."""
    record = dict.fromkeys(QA_COLUMNS)
    record.update(file=name, status=f"skipped: {kind}", wcs_solved=False,
                  wcs_pixscale=2.6)
    return record


# --------------------------------------------------------------------------
# Column list
# --------------------------------------------------------------------------


def test_qa_columns_are_exactly_the_schema_row_keys_bar_the_dashboards_own(validator):
    props = set(validator.schema["$defs"]["qa_row"]["properties"])
    assert props - set(QA_COLUMNS) == {"reason", "elapsed_s"}
    assert set(QA_COLUMNS) <= props


@pytest.mark.skipif(not BANDAID_SCRIPTS.exists(),
                    reason="bandaid-src checkout not present (run `pixi run fetch-bandaid`)")
def test_qa_columns_match_the_pinned_bandaid():
    # Parsed, not imported: the host env has no bandaid (see test_bandaid_api).
    tree = ast.parse(BANDAID_SCRIPTS.read_text())
    for node in tree.body:
        if (isinstance(node, ast.Assign)
                and any(getattr(t, "id", None) == "QA_MANIFEST_COLUMNS" for t in node.targets)):
            assert tuple(ast.literal_eval(node.value)) == QA_COLUMNS
            return
    pytest.fail("QA_MANIFEST_COLUMNS not found in bandaid scripts.py")


# --------------------------------------------------------------------------
# Rows
# --------------------------------------------------------------------------


def test_a_measured_frame_row_validates_with_non_finite_floats_nulled(validator):
    row = clean_row(ok_qa(), name="Light_EY_UMa_001.fit", elapsed_s=3.41234567)
    assert row["fwhm"] is None and row["solve_offset_deg"] is None and row["g_cut"] is None
    assert row["status"] == "ok" and row["reason"] is None
    assert row["plane_fallback"] is False
    assert row["sky_median"] == 1234.57  # 6 significant figures
    assert row["elapsed_s"] == 3.41235
    valid(validator, build_chunk(header(), [row]))


def test_a_skipped_frame_row_keeps_status_and_reason(validator):
    row = clean_row(skipped_qa(), name="b.fit",
                    reason="WCS solve failed: too few stars", elapsed_s=1.0)
    assert row["status"] == "skipped: WCSSolveError"
    assert row["wcs_solved"] is False and row["wcs_pixscale"] == 2.6
    assert row["reason"] == "WCS solve failed: too few stars"
    valid(validator, build_chunk(header(), [row]))


def test_a_frame_bandaid_never_saw_still_gets_a_row(validator):
    row = clean_row(None, name="c.fit", reason="batch prep failed: no Gaia stars",
                    elapsed_s=None)
    assert row == {"file": "c.fit", "status": NO_QA_STATUS,
                   "reason": "batch prep failed: no Gaia stars", "elapsed_s": None}
    valid(validator, build_chunk(header(), [row]))


def test_unknown_qa_keys_are_dropped_and_wrong_types_nulled(validator):
    qa = ok_qa()
    qa.update(
        extra_column=1, raw_header="SIMPLE  =  T",  # not in the schema
        n_detected=True,              # bool is not a count
        n_good_stars=-3,              # negative count
        n_snr20=12.0,                 # integral float: accepted as 12
        sky_median="1234",            # string is not a number
        pointing_offset_deg=1e13,     # beyond the schema's 1e12
        wcs_solved="yes",
        dropped_filters="TR;<b>x</b>",
        plane_fallback="no plane: <script>",
    )
    row = clean_row(qa, name="a.fit")
    assert "extra_column" not in row and "raw_header" not in row
    assert row["n_detected"] is None and row["n_good_stars"] is None
    assert row["n_snr20"] == 12 and isinstance(row["n_snr20"], int)
    assert row["sky_median"] is None and row["pointing_offset_deg"] is None
    assert row["wcs_solved"] is None
    assert row["dropped_filters"] is None and row["plane_fallback"] is None
    valid(validator, build_chunk(header(), [row]))


def test_a_string_plane_fallback_within_the_pattern_is_kept(validator):
    row = clean_row({**ok_qa(), "plane_fallback": "too few stars"}, name="a.fit")
    assert row["plane_fallback"] == "too few stars"
    valid(validator, build_chunk(header(), [row]))


@pytest.mark.parametrize("status, expected", [
    ("skipped: Weird-Name!", "skipped: unknown"),
    ("error: 9Lives", "error: unknown"),
    ("", "error: unknown"),
    (None, "error: unknown"),
    ("error: astropy.io.fits.VerifyError", "error: astropy.io.fits.VerifyError"),
])
def test_a_status_outside_the_pattern_keeps_its_outcome(validator, status, expected):
    row = clean_row({**skipped_qa(), "status": status}, name="a.fit")
    assert row["status"] == expected
    valid(validator, build_chunk(header(), [row]))


def test_hostile_file_names_and_reasons_are_made_to_fit(validator):
    reason = ("HTTPError: 503 for https://gea.esac.esa.int/tap-server/tap/sync?x=1\n"
              "Traceback (most recent call last):\n\t... see www.example.com " + "x" * 500)
    row = clean_row(None, name="..\\evil/\x00na\x1bme" + "y" * 300 + ".fit",
                    reason=reason, elapsed_s=float("nan"))
    assert "/" not in row["file"] and "\\" not in row["file"]
    assert len(row["file"]) <= 200
    assert "://" not in row["reason"] and "www." not in row["reason"]
    assert row["reason"].startswith("HTTPError: 503 for [url]")
    assert len(row["reason"]) <= 300
    assert row["elapsed_s"] is None
    valid(validator, build_chunk(header(), [row]))


# --------------------------------------------------------------------------
# Header fields
# --------------------------------------------------------------------------


@pytest.mark.parametrize("value, limit, expected", [
    (39.5, 90, 40), (39.49, 90, 39), (-105.5, 180, -105), (-0.4, 90, 0),
    (250.0, 180, -110),           # 0..360 longitude folded
    (180.4, 180, -180),
    (91, 90, None), (float("nan"), 90, None), ("39.7", 90, 40), ("north", 90, None),
    (None, 90, None), (True, 90, None),
])
def test_site_degrees(value, limit, expected):
    assert site_degrees(value, limit) == expected


@pytest.mark.parametrize("code", ["XXXX", "xxxx", "X1", "ABCDEFGHIJ"])
def test_obscode_problem_accepts_real_codes(code):
    assert obscode_problem(code) is None


@pytest.mark.parametrize("code", ["", None, "AB-C", "ABCDEFGHIJK", "LG EB", "ÅBC"])
def test_obscode_problem_explains_codes_the_schema_refuses(code):
    assert obscode_problem(code)


def test_build_header_refuses_an_obscode_the_worker_would_reject():
    with pytest.raises(ValueError):
        header(obscode="AB-C")


def test_build_header_refuses_a_malformed_report_id():
    with pytest.raises(ValueError):
        header(report_id="XYZ")


def test_new_report_ids_fit_the_schema_and_differ(validator):
    a, b = new_report_id(), new_report_id()
    assert a != b
    valid(validator, build_chunk(header(report_id=a), []))


def test_a_header_with_nothing_known_yet_validates(validator):
    h = header(site_lat=None, site_lon=None, qa_schema=0, n_total=0, n_processed=0,
               n_skipped=0, median_s=None, build="unknown")
    wire = valid(validator, build_chunk(h, []))
    assert wire["site_lat"] is None and wire["qa_schema"] == 0


def test_a_build_tag_with_odd_characters_is_sanitised(validator):
    h = header(build="bandaid-abc/def ghi")
    assert h["build"] == "bandaid-abc_def_ghi"
    valid(validator, build_chunk(h, []))


# --------------------------------------------------------------------------
# The comment (one function: clean_comment)
# --------------------------------------------------------------------------


def test_a_plain_comment_is_sent_as_is(validator):
    comment, problem = clean_comment("Clouds after 2am.\nFrames 40-60 look soft.")
    assert problem is None
    wire = valid(validator, build_chunk(header(comment=comment), []))
    assert wire["comment"] == "Clouds after 2am.\nFrames 40-60 look soft."


def test_line_endings_and_tabs_are_normalised_and_controls_dropped(validator):
    comment, problem = clean_comment("a\r\nb\rc\td\x00e\x1b")
    assert (comment, problem) == ("a\nb\nc de", None)
    valid(validator, build_chunk(header(comment="a\r\nb\rc\td\x00e\x1b"), []))


@pytest.mark.parametrize("text", [
    "see https://example.com", "www.example.com", "ftp://x", "WWW.EXAMPLE.COM",
])
def test_a_comment_with_a_link_is_blanked_with_a_reason(validator, text):
    comment, problem = clean_comment(text)
    assert comment == ""
    assert "Links aren't accepted" in problem
    # The chunk still validates -- the rows are not lost to the comment.
    rows = [clean_row(ok_qa(), name="a.fit", elapsed_s=1.0)]
    wire = valid(validator, build_chunk(header(comment=text), rows))
    assert wire["comment"] == "" and len(wire["rows"]) == 1


def test_a_comment_over_the_limit_is_blanked_with_a_reason(validator):
    comment, problem = clean_comment("x" * (COMMENT_MAX_CHARS + 1))
    assert comment == "" and str(COMMENT_MAX_CHARS) in problem
    assert clean_comment("x" * COMMENT_MAX_CHARS) == ("x" * COMMENT_MAX_CHARS, None)
    valid(validator, build_chunk(header(comment="x" * (COMMENT_MAX_CHARS + 1)), []))


def test_the_comment_rule_agrees_with_the_schema(validator):
    # clean_comment's verdict and the schema's must never disagree on what
    # comes out of clean_comment, whatever went in.
    for text in ["ok", "a://b", "www.", "x" * 2000, "é ünïcode ✓", "line\nline",
                 "\x7f", "http:/ /not-a-link", "a.www.b", "broken \ud83d emoji",
                 "w\u200bww.hidden", "\ufeffbom", "a\u2028b", "\u202eright-to-left"]:
        comment, _problem = clean_comment(text)
        valid(validator, build_chunk(header(comment=comment), []))


def test_format_and_surrogate_characters_are_dropped_not_sent():
    # An unpaired surrogate (a pasted broken emoji) cannot be UTF-8 encoded,
    # so it would fail the comm message -- and take the rows with it. A
    # zero-width space would let "www." past the no-links rule.
    assert clean_comment("fine \ud83d here") == ("fine  here", None)
    assert clean_comment("w\u200bww.example")[0] == ""      # unmasked, then refused
    row = clean_row(ok_qa(), name="\ufeffa\ud800.fit", reason="x\u202ey\udfff")
    assert row["file"] == "a.fit" and row["reason"] == "xy"
    for value in (row["file"], row["reason"], clean_comment("a\ud800")[0]):
        value.encode("utf-8")


def test_the_pattern_guards_refuse_a_trailing_newline_like_the_worker_does(validator):
    # Python's `$` matches before a final newline; the worker's JavaScript
    # regexes do not. A guard using `match` would pass "ok\n" that the worker
    # refuses, and lose the whole chunk. jsonschema shares Python's leniency,
    # so `valid` alone cannot catch this: pin the cleaned values themselves.
    row = clean_row({**ok_qa(), "status": "error: Foo\n", "dropped_filters": "V;B\n",
                     "plane_fallback": "plane\n"}, name="a.fit")
    assert row["status"] == "error: unknown"
    assert row["dropped_filters"] is None and row["plane_fallback"] is None
    assert obscode_problem("LG\nEB") is not None       # (a trailing one is stripped first)
    assert header(build="bandaid-1\n")["build"] == "bandaid-1_"
    for value in (row["status"], header()["obscode"], header()["build"]):
        assert not value.endswith("\n")
    valid(validator, build_chunk(header(), [row]))


# --------------------------------------------------------------------------
# Chunks
# --------------------------------------------------------------------------


def _worst_chunk(char):
    worst = clean_row(
        {**ok_qa(), "n_forced_measured": 9999999},
        name=char * 250 + ".fit",
        reason=char * 400,
        elapsed_s=99999.123456,
    )
    return build_chunk(header(comment=char * COMMENT_MAX_CHARS), [worst] * ROWS_PER_CHUNK)


def test_a_full_first_chunk_of_latin_text_validates_and_is_under_the_beacon_cap(validator):
    chunk = _worst_chunk("é")
    valid(validator, chunk)
    assert len(chunk_json(chunk).encode()) < 60_000


def test_a_full_first_chunk_of_wide_text_is_valid_but_over_the_cap(validator):
    # Which is why the page flushes by bytes before it reaches ROWS_PER_CHUNK
    # (dropzone.js `fits`); the kernel's count alone does not bound the body.
    chunk = _worst_chunk("😀")
    valid(validator, chunk)
    assert len(chunk_json(chunk).encode()) > 60_000


def test_build_chunk_overrides_outcome_and_hidden_time_without_touching_the_header(validator):
    h = header()
    chunk = build_chunk(h, [], seq=4, final=True, outcome="page_closed", hidden_ms=1234)
    assert chunk["run"]["outcome"] == "page_closed" and chunk["run"]["hidden_ms"] == 1234
    assert h["run"]["outcome"] == "running" and h["run"]["hidden_ms"] is None
    assert (chunk["seq"], chunk["final"]) == (4, True)
    valid(validator, chunk)


@pytest.mark.parametrize("outcome", ["running", "done", "cancelled", "page_closed"])
def test_every_outcome_validates(validator, outcome):
    valid(validator, build_chunk(header(), [], final=outcome != "running", outcome=outcome))


def test_chunk_json_is_strict():
    chunk = build_chunk(header(), [])
    chunk["run"]["median_s"] = math.inf
    with pytest.raises(ValueError):
        chunk_json(chunk)


# --------------------------------------------------------------------------
# The build-time endpoint
# --------------------------------------------------------------------------


@pytest.mark.parametrize("value, expected", [
    ("https://bp.example.workers.dev/report", "https://bp.example.workers.dev/report"),
    ("  http://localhost:8787/report ", "http://localhost:8787/report"),
    ("", ""), (None, ""), ("javascript:alert(1)", ""), ("bp.workers.dev/report", ""),
    ("https://", ""), ("https://a.b/\nx", ""),
    # Mixed content from the https page, and credentials fetch/sendBeacon
    # throw on: both would make every send fail.
    ("http://bp.example.workers.dev/report", ""),
    ("https://user:pw@bp.example.workers.dev/report", ""),
    ("http://127.0.0.1:8787/report", "http://127.0.0.1:8787/report"),
    # Hosts the browser's URL parser throws on (Copilot, PR #16).
    ("https://?x", ""), ("https://[broken/report", ""),
    ("https://x.workers.dev:invalid/report", ""),
    ("https://x.workers.dev:8443/report", "https://x.workers.dev:8443/report"),
    # Any path but the worker's /report is a 404 on every send.
    ("https://x.workers.dev", ""), ("https://x.workers.dev/report/", ""),
    ("https://h:65536/report", ""), ("https://example.123/report", ""),
    # Parse, but the Fetch standard blocks the port before any connection.
    ("https://h:25/report", ""), ("https://h:0/report", ""),
    ("http://localhost:6000/report", ""),
])
def test_endpoint_url(value, expected):
    assert endpoint_url(value) == expected


def test_rows_per_chunk_matches_the_page_and_fits_the_schema():
    # ROWS_PER_CHUNK (the preview's idea of a chunk) and dropzone.js's
    # REPORT_ROWS_PER_CHUNK (what the page sends) are two copies of one
    # number, and the schema caps a chunk's rows.
    import json
    import re
    from pathlib import Path
    content = Path(__file__).resolve().parents[1] / "content"
    js = (content / "dropzone.js").read_text()
    page = int(re.search(r"^export const REPORT_ROWS_PER_CHUNK = (\d+);", js, re.M).group(1))
    assert ROWS_PER_CHUNK == page
    schema = json.loads((content.parent / "feedback" / "report.schema.json").read_text())
    assert ROWS_PER_CHUNK <= schema["properties"]["rows"]["maxItems"]


def test_feedback_url_is_empty_without_build_info(monkeypatch):
    monkeypatch.setitem(sys.modules, "build_info", None)
    assert feedback_url() == ""


def test_feedback_url_is_empty_for_an_older_build_info(monkeypatch, tmp_path):
    (tmp_path / "build_info.py").write_text("BANDAID_SHA = 'a'\nBROWSER_PHOTOM_SHA = 'b'\n")
    monkeypatch.delitem(sys.modules, "build_info", raising=False)
    monkeypatch.syspath_prepend(str(tmp_path))
    assert feedback_url() == ""


def test_feedback_url_comes_from_build_info(monkeypatch, tmp_path):
    (tmp_path / "build_info.py").write_text("FEEDBACK_URL = 'https://x.example/report'\n")
    monkeypatch.delitem(sys.modules, "build_info", raising=False)
    monkeypatch.syspath_prepend(str(tmp_path))
    assert feedback_url() == "https://x.example/report"


def _git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def _init_repo(path):
    path.mkdir()
    _git(path, "init", "-q")
    _git(path, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q",
         "--allow-empty", "-m", "init")


def _write_build_info(tmp_path, env_value):
    for name in ("repo", "bandaid"):
        if not (tmp_path / name).exists():
            _init_repo(tmp_path / name)
    out = tmp_path / "build_info.py"
    env = {k: v for k, v in __import__("os").environ.items()
           if k != "BROWSER_PHOTOM_FEEDBACK_URL"}
    if env_value is not None:
        env["BROWSER_PHOTOM_FEEDBACK_URL"] = env_value
    proc = subprocess.run(
        [sys.executable, str(WRITE_SCRIPT), "--repo", str(tmp_path / "repo"),
         "--bandaid", str(tmp_path / "bandaid"), "--out", str(out)],
        capture_output=True, text=True, env=env,
    )
    return proc, out


@pytest.mark.parametrize("env_value, expected", [
    (None, ""), ("", ""), ("https://bp.example.workers.dev/report",
                           "https://bp.example.workers.dev/report"),
])
def test_write_build_info_writes_the_feedback_url(tmp_path, env_value, expected):
    proc, out = _write_build_info(tmp_path, env_value)
    assert proc.returncode == 0, proc.stderr
    ns = {}
    exec(out.read_text(), ns)
    assert ns["FEEDBACK_URL"] == expected


def test_write_build_info_fails_on_a_feedback_url_that_is_not_a_url(tmp_path):
    proc, out = _write_build_info(tmp_path, "not a url")
    assert proc.returncode != 0
    assert "BROWSER_PHOTOM_FEEDBACK_URL" in proc.stderr
    assert not out.exists()


def test_c1_controls_and_the_remaining_invisible_characters_are_dropped(validator):
    # A UTF-8 terminal reads U+009B as CSI, just like ESC [; a soft hyphen
    # hides "www." the way a zero-width space did; tag characters are
    # invisible copies of ASCII. The schema refuses all of them, so the
    # producer drops them rather than lose the chunk.
    assert clean_comment("cleared\x9b2J\x85 w­ww.example")[0] == ""   # unmasked, then refused
    assert clean_comment("a\x9bb؜c\U000e0041d￿e") == ("abcde", None)
    row = clean_row(ok_qa(), name="\x9b31mevil᠎.fit", reason="x­y \U000e0041z￹")
    assert row["file"] == "31mevil.fit" and row["reason"] == "xy z"
    assert clean_comment("fine ️❤ emoji") == ("fine ️❤ emoji", None)   # VS stays
    valid(validator, build_chunk(header(comment="a\x9bb"), [row]))


# --------------------------------------------------------------------------
# run.failure (issue #19)
# --------------------------------------------------------------------------

KERNEL_ERROR = {"reason": "error", "message": "manifest refused: duplicate stem 'a'"}


@pytest.mark.parametrize("reason", FAILURE_REASONS)
def test_a_failed_final_chunk_carries_the_failure(validator, reason):
    h = header(failure={"reason": reason, "message": "ack: kernel not responding"})
    chunk = valid(validator, build_chunk(h, [], seq=3, final=True, outcome="failed"))
    assert chunk["run"]["failure"] == {"reason": reason, "message": "ack: kernel not responding"}


def test_failure_rides_only_on_the_final_failed_chunk(validator):
    h = header(failure=KERNEL_ERROR)
    assert h["run"]["failure"] == KERNEL_ERROR      # the header keeps it ...
    # ... but no chunk other than the final "failed" one does.
    for kw in (dict(final=False), dict(final=False, outcome="failed"),
               dict(final=True, outcome="done"), dict(final=True, outcome="cancelled"),
               dict(final=True, outcome="page_closed"),
               dict(final=True, outcome="report_error"), dict(final=True)):
        chunk = valid(validator, build_chunk(h, [], **kw))
        assert "failure" not in chunk["run"], kw
    assert h["run"]["failure"] == KERNEL_ERROR      # build_chunk did not touch it


def test_no_failure_means_no_key_not_null(validator):
    for failure in (None, {}, "error", {"reason": "nope", "message": "x"},
                    {"reason": None}, {"reason": ["error"]}, {"message": "x"}):
        h = header(failure=failure)
        assert "failure" not in h["run"], failure
        valid(validator, build_chunk(h, [], final=True, outcome="failed"))


def test_the_failure_message_is_cleaned_like_a_skip_reason(validator):
    text = ("HTTPError: 503 for https://gea.esac.esa.int/tap\nTraceback (most\trecent)"
            "\x9b\u200b\ud800 " + "x" * 400)
    cleaned = clean_failure({"reason": "error", "message": text})
    assert cleaned["reason"] == "error"
    assert cleaned["message"].startswith("HTTPError: 503 for [url] Traceback (most recent)")
    assert len(cleaned["message"]) == 300
    assert "\n" not in cleaned["message"]
    valid(validator, build_chunk(header(failure={"reason": "error", "message": text}), [],
                                 final=True, outcome="failed"))


@pytest.mark.parametrize("message", [None, "", "   ", "www.", 12, "\x00\x01"])
def test_a_missing_or_unusable_failure_message_is_empty(validator, message):
    cleaned = clean_failure({"reason": "upload", "message": message})
    assert cleaned["reason"] == "upload"
    assert isinstance(cleaned["message"], str)
    valid(validator, build_chunk(header(failure={"reason": "upload", "message": message}), [],
                                 final=True, outcome="failed"))
    assert clean_failure({"reason": "upload"}) == {"reason": "upload", "message": ""}


def test_the_schema_refuses_a_failure_the_builders_never_make(validator):
    base = json.loads(chunk_json(build_chunk(header(), [], final=True, outcome="failed")))

    def errors(failure):
        chunk = json.loads(json.dumps(base))
        chunk["run"]["failure"] = failure
        return list(validator.iter_errors(chunk))

    assert not errors({"reason": "timeout", "message": ""})
    assert not errors({"reason": "error", "message": "x" * 300})
    assert errors({"reason": "crash", "message": ""})
    assert errors({"reason": "error", "message": "x" * 301})
    assert errors({"reason": "error", "message": "see https://example.org"})
    assert errors({"reason": "error", "message": "see WWW.example.org"})
    assert errors({"reason": "error", "message": "bell\x07"})
    assert errors({"reason": "error"})                       # message is required
    assert errors({"reason": "error", "message": "", "stack": "x"})
    assert errors(None)                                      # absent, never null
