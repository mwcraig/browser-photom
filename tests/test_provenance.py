"""The software stamp in every output name and in every `.star`.

The bandaid and browser-photom SHAs ride in the `.star` and zip file names,
and each `.star`'s `photometry_software` list gets a `browser-photom
<version>` entry beside the one bandaid writes. The SHAs and the version
come from a generated `content/build_info.py` (scripts/write_build_info.py,
the `build-info` pixi task); without one they say "unknown" rather than the
kernel failing in its one output path.
"""

import json
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
from aavso_starlist_schema import StarListSet, validate_file
from pydantic import ValidationError

from photom_dashboard import (
    PhotometryDashboard,
    add_software_entry,
    browser_photom_software,
    provenance_tag,
    software_versions,
    starlist_name,
    zip_name,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
WRITE_SCRIPT = REPO_ROOT / "scripts" / "write_build_info.py"


# -- the tag and the names -------------------------------------------------


def test_tag_names_both_shas():
    tag = provenance_tag({"bandaid": "33bebf5", "browser_photom": "e2a4c9c"})
    assert tag == "bandaid-33bebf5.browser-photom-e2a4c9c"


def test_star_and_zip_names_carry_the_tag():
    tag = "bandaid-33bebf5.browser-photom-e2a4c9c"
    assert starlist_name("Light_EY_UMa_10.0s_IRCUT_20250305-040530", tag) == (
        "Light_EY_UMa_10.0s_IRCUT_20250305-040530.bandaid-33bebf5.browser-photom-e2a4c9c.star"
    )
    assert zip_name("ey_uma", tag) == "ey_uma-starlists.bandaid-33bebf5.browser-photom-e2a4c9c.zip"


def test_stamped_star_name_still_matches_the_star_glob():
    # build_results_zip, _push_runs and _clear_results all find starlists by
    # `*.star`; the stamp must not change that.
    assert Path(starlist_name("a", "bandaid-x.browser-photom-y")).match("*.star")


# -- where the SHAs come from ----------------------------------------------


@pytest.fixture
def no_build_info(monkeypatch):
    """Guarantee `import build_info` fails, whatever the host has generated:
    a None entry in sys.modules makes the import raise ImportError."""
    monkeypatch.setitem(sys.modules, "build_info", None)


def test_versions_are_unknown_without_build_info(no_build_info):
    assert software_versions() == {"bandaid": "unknown", "browser_photom": "unknown"}
    assert provenance_tag() == "bandaid-unknown.browser-photom-unknown"


def test_versions_come_from_build_info(monkeypatch, tmp_path):
    (tmp_path / "build_info.py").write_text(
        'BANDAID_SHA = "33bebf5"\nBROWSER_PHOTOM_SHA = "e2a4c9c-dirty"\n'
    )
    monkeypatch.delitem(sys.modules, "build_info", raising=False)
    monkeypatch.syspath_prepend(str(tmp_path))
    assert software_versions() == {"bandaid": "33bebf5", "browser_photom": "e2a4c9c-dirty"}
    assert provenance_tag() == "bandaid-33bebf5.browser-photom-e2a4c9c-dirty"


def test_dashboard_defaults_to_the_build_tag(monkeypatch, tmp_path):
    (tmp_path / "build_info.py").write_text(
        'BANDAID_SHA = "33bebf5"\nBROWSER_PHOTOM_SHA = "e2a4c9c"\n'
    )
    monkeypatch.delitem(sys.modules, "build_info", raising=False)
    monkeypatch.syspath_prepend(str(tmp_path))

    class Widget:
        def send(self, *a, **k):
            pass

        def on_msg(self, h):
            pass

    dash = PhotometryDashboard(
        lambda p, n: None, Widget(), Widget(),
        results_dir=tmp_path / "results", tmpdir=tmp_path / "tmp",
    )
    assert dash.provenance == "bandaid-33bebf5.browser-photom-e2a4c9c"


# -- browser-photom's entry in photometry_software --------------------------


def _use_build_info(monkeypatch, tmp_path, text):
    (tmp_path / "build_info.py").write_text(text)
    monkeypatch.delitem(sys.modules, "build_info", raising=False)
    monkeypatch.syspath_prepend(str(tmp_path))


def test_software_entry_is_unknown_without_build_info(no_build_info):
    assert browser_photom_software() == "browser-photom unknown"


@pytest.mark.parametrize("sha, expected", [
    ("848936b", "browser-photom 0.1.0+g848936b"),
    # PEP 440 local labels are dot-separated, as in hatch-vcs's own
    # `+g<sha>.d<date>` for a dirty tree.
    ("848936b-dirty", "browser-photom 0.1.0+g848936b.dirty"),
    ("unknown", "browser-photom 0.1.0"),
])
def test_software_entry_comes_from_build_info(monkeypatch, tmp_path, sha, expected):
    _use_build_info(monkeypatch, tmp_path,
                    f'BANDAID_SHA = "702c844"\nBROWSER_PHOTOM_SHA = "{sha}"\nVERSION = "0.1.0"\n')
    assert browser_photom_software() == expected


def test_software_entry_without_a_version_says_unknown(monkeypatch, tmp_path):
    # A build_info written before VERSION existed.
    _use_build_info(monkeypatch, tmp_path,
                    'BANDAID_SHA = "702c844"\nBROWSER_PHOTOM_SHA = "848936b"\n')
    assert browser_photom_software() == "browser-photom unknown"


BANDAID_ENTRY = "bandaid 0.1.dev1046+g702c844fb"


def _bandaid_star(path, n_lists=2):
    """A `.star` as bandaid writes it: schema-valid, bandaid's entry only."""
    from aavso_starlist_schema import SCHEMA_VERSION, StarItem, StarList

    star_lists = []
    for filt in ("TG", "TB", "TR")[:n_lists]:
        star_list = StarList.from_examples().model_dump()
        star_list.update(filter=filt, photometry_software=[BANDAID_ENTRY],
                         staritems=[StarItem.from_examples().model_dump()])
        star_lists.append(star_list)
    path.write_text(StarListSet.model_validate(
        {"schema_version": SCHEMA_VERSION, "star_lists": star_lists}
    ).model_dump_json(indent=2))
    return path


def test_add_software_entry_lists_both_and_validates(tmp_path):
    star = _bandaid_star(tmp_path / "a.star")
    before = json.loads(star.read_text())
    add_software_entry(star, "browser-photom 0.1.0+g848936b")
    after = json.loads(star.read_text())
    assert [sl["photometry_software"] for sl in after["star_lists"]] == [
        [BANDAID_ENTRY, "browser-photom 0.1.0+g848936b"],
    ] * 2
    # Nothing but the entry changed, and the file is still valid.
    for sl in before["star_lists"]:
        sl["photometry_software"].append("browser-photom 0.1.0+g848936b")
    assert after == before
    validate_file(star, as_written=True)


def test_add_software_entry_keeps_the_writers_layout(tmp_path):
    star = _bandaid_star(tmp_path / "a.star")
    expected = star.read_text().replace(
        f'"{BANDAID_ENTRY}"\n', f'"{BANDAID_ENTRY}",\n        "browser-photom unknown"\n',
    )
    add_software_entry(star, "browser-photom unknown")
    assert star.read_text() == expected


def test_add_software_entry_twice_adds_it_once(tmp_path):
    star = _bandaid_star(tmp_path / "a.star")
    add_software_entry(star, "browser-photom unknown")
    once = star.read_text()
    add_software_entry(star, "browser-photom unknown")
    assert star.read_text() == once


def test_add_software_entry_leaves_the_file_alone_when_the_schema_refuses(tmp_path):
    star = _bandaid_star(tmp_path / "a.star")
    before = star.read_text()
    with pytest.raises(ValidationError):
        add_software_entry(star, "browser-photom " + "9" * 63)  # over 63 characters
    assert star.read_text() == before


# -- the generator ---------------------------------------------------------


def _git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def _init_repo(path):
    path.mkdir()
    _git(path, "init", "-q")
    _git(path, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q",
         "--allow-empty", "-m", "init")
    return subprocess.run(
        ["git", "-C", str(path), "rev-parse", "--short=7", "HEAD"],
        check=True, capture_output=True, text=True,
    ).stdout.strip()


def test_write_build_info_records_both_checkouts(tmp_path):
    repo_sha = _init_repo(tmp_path / "repo")
    bandaid_sha = _init_repo(tmp_path / "bandaid")
    out = tmp_path / "build_info.py"

    subprocess.run(
        [sys.executable, str(WRITE_SCRIPT), "--repo", str(tmp_path / "repo"),
         "--bandaid", str(tmp_path / "bandaid"), "--out", str(out)],
        check=True, capture_output=True,
    )
    ns = {}
    exec(out.read_text(), ns)
    assert ns["BANDAID_SHA"] == bandaid_sha
    assert ns["BROWSER_PHOTOM_SHA"] == repo_sha
    # By default the version is this repo's own pixi.toml version.
    with open(REPO_ROOT / "pixi.toml", "rb") as f:
        assert ns["VERSION"] == tomllib.load(f)["workspace"]["version"]


def test_write_build_info_reads_the_version_from_pixi_toml(tmp_path):
    _init_repo(tmp_path / "repo")
    _init_repo(tmp_path / "bandaid")
    pixi_toml = tmp_path / "pixi.toml"
    pixi_toml.write_text('[workspace]\nname = "x"\nversion = "2.3.4"\n')
    out = tmp_path / "build_info.py"
    subprocess.run(
        [sys.executable, str(WRITE_SCRIPT), "--repo", str(tmp_path / "repo"),
         "--bandaid", str(tmp_path / "bandaid"), "--pixi-toml", str(pixi_toml),
         "--out", str(out)],
        check=True, capture_output=True,
    )
    ns = {}
    exec(out.read_text(), ns)
    assert ns["VERSION"] == "2.3.4"


def test_write_build_info_fails_without_a_version(tmp_path):
    _init_repo(tmp_path / "repo")
    _init_repo(tmp_path / "bandaid")
    pixi_toml = tmp_path / "pixi.toml"
    pixi_toml.write_text('[workspace]\nname = "x"\n')
    result = subprocess.run(
        [sys.executable, str(WRITE_SCRIPT), "--repo", str(tmp_path / "repo"),
         "--bandaid", str(tmp_path / "bandaid"), "--pixi-toml", str(pixi_toml),
         "--out", str(tmp_path / "out.py")],
        capture_output=True, text=True,
    )
    assert result.returncode != 0
    assert "version" in result.stderr
    assert not (tmp_path / "out.py").exists()


def test_write_build_info_marks_a_dirty_tree_but_ignores_untracked(tmp_path):
    repo = tmp_path / "repo"
    repo_sha = _init_repo(repo)
    bandaid_sha = _init_repo(tmp_path / "bandaid")
    (repo / "tracked.txt").write_text("v1\n")
    _git(repo, "add", "tracked.txt")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "add")
    repo_sha = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--short=7", "HEAD"],
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    # Untracked files alone (the fetched clones live inside the repo and are
    # untracked/ignored) do not make a build dirty ...
    (repo / "untracked.txt").write_text("x\n")
    out = tmp_path / "build_info.py"
    subprocess.run(
        [sys.executable, str(WRITE_SCRIPT), "--repo", str(repo),
         "--bandaid", str(tmp_path / "bandaid"), "--out", str(out)],
        check=True, capture_output=True,
    )
    ns = {}
    exec(out.read_text(), ns)
    assert ns["BROWSER_PHOTOM_SHA"] == repo_sha
    assert ns["BANDAID_SHA"] == bandaid_sha

    # ... but a modified tracked file does.
    (repo / "tracked.txt").write_text("v2\n")
    subprocess.run(
        [sys.executable, str(WRITE_SCRIPT), "--repo", str(repo),
         "--bandaid", str(tmp_path / "bandaid"), "--out", str(out)],
        check=True, capture_output=True,
    )
    ns = {}
    exec(out.read_text(), ns)
    assert ns["BROWSER_PHOTOM_SHA"] == f"{repo_sha}-dirty"


def test_write_build_info_fails_loudly_outside_a_checkout(tmp_path):
    (tmp_path / "notgit").mkdir()
    _init_repo(tmp_path / "bandaid")
    result = subprocess.run(
        [sys.executable, str(WRITE_SCRIPT), "--repo", str(tmp_path / "notgit"),
         "--bandaid", str(tmp_path / "bandaid"), "--out", str(tmp_path / "out.py")],
        capture_output=True,
    )
    assert result.returncode != 0
    assert not (tmp_path / "out.py").exists()
