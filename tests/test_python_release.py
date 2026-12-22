"""Tests for .github/scripts/python_release.py (no network, no uv)."""

import importlib.util
import re
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / ".github" / "scripts" / "python_release.py"
spec = importlib.util.spec_from_file_location("python_release", SCRIPT)
pr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pr)


def entry(version, stable=True, platform="linux", arch="x64"):
    return {"version": version, "stable": stable,
            "files": [{"platform": platform, "arch": arch}]}


MANIFEST = [
    entry("3.15.0-alpha.1", stable=False),
    entry("3.14.2"), entry("3.14.1"),
    entry("3.13.9"),
    entry("3.12.10", platform="win32"),
    entry("3.12.9"),
]


def test_stable_minors_newest_first_without_prereleases():
    assert pr.stable_minors(MANIFEST) == [(3, 14), (3, 13), (3, 12)]


def test_template_python_version_is_a_minor_version():
    text = (SCRIPT.parents[2] / ".python-version").read_text()
    # An app keeps its own Python and python-release.yml moves it, so only
    # the form is fixed here: a minor version, so the newest patch is used.
    assert re.fullmatch(r"3\.\d+", text.strip())
    major, minor = pr.parse_minor(text)
    assert (major, minor) >= (3, 11)


def test_parse_minor():
    assert pr.parse_minor("3.12\n") == (3, 12)
    assert pr.parse_minor(" 3.13 ") == (3, 13)


@pytest.mark.parametrize("ok_for, status, new", [
    ({(3, 13)}, "upgraded", "3.13"),
    (set(), "blocked", "3.14"),
])
def test_picks_newest_that_installs(tmp_path, monkeypatch, ok_for, status, new):
    (tmp_path / ".python-version").write_text("3.12\n")
    manifest = tmp_path / "m.json"
    manifest.write_text(__import__("json").dumps(MANIFEST))
    out = tmp_path / "out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.setattr(pr, "installs", lambda v, root: (v in ok_for, f"no wheel on {v}"))
    assert pr.main(["--manifest", str(manifest), "--root", str(tmp_path)]) == 0
    values = dict(line.split("=", 1) for line in out.read_text().splitlines())
    assert values["status"] == status
    assert values["new"] == new
    assert "(3, 14)" in values["notes"]
    expected = "3.13\n" if status == "upgraded" else "3.12\n"
    assert (tmp_path / ".python-version").read_text() == expected


def test_up_to_date(tmp_path, monkeypatch):
    (tmp_path / ".python-version").write_text("3.14\n")
    manifest = tmp_path / "m.json"
    manifest.write_text(__import__("json").dumps(MANIFEST))
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    monkeypatch.setattr(pr, "installs", lambda v, root: pytest.fail("nothing to try"))
    assert pr.main(["--manifest", str(manifest), "--root", str(tmp_path)]) == 0
