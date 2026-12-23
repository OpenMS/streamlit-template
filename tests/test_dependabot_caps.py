"""Dependabot leaves out exactly the versions the pinned Streamlit does not allow.

Streamlit caps several of the packages pinned in requirements.txt (pandas<4,
protobuf<8, ...). A Dependabot PR beyond such a cap can never install, so
.github/dependabot.yml ignores those versions. This test reads Streamlit's own
requirements, so a Streamlit update that raises, adds or drops a cap fails here
until the ignore list follows it (for a package the app holds back, see below:
only a cap that falls below the
app's own bound, so that the ignore entry no longer covers it, fails). The table in docs/review-queue.md is not read
here: update it by hand with the ignore list.

An app that holds packages back for its own reasons (an older NumPy for a tool
that needs it) names them in `ci.dependabot_holds` of app.yaml. Their ignore
entries are the app's: any bound is accepted, as long as it leaves out at least
what Streamlit's cap does. Every other entry must match Streamlit's cap exactly.
"""

import re
from importlib import metadata
from pathlib import Path

import pytest
import yaml
from packaging.requirements import Requirement
from packaging.version import Version

ROOT = Path(__file__).resolve().parent.parent


def _pins():
    pins = {}
    for line in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines():
        match = re.match(r"^([A-Za-z0-9_.\-]+)==([^\s;#]+)", line)
        if match:
            pins[match.group(1).lower()] = match.group(2)
    return pins


def _holds():
    """Packages the app holds back itself (`ci.dependabot_holds` in app.yaml)."""
    spec = ROOT / "app.yaml"
    if not spec.exists():
        return set()
    ci = (yaml.safe_load(spec.read_text(encoding="utf-8")) or {}).get("ci") or {}
    return {name.lower() for name in ci.get("dependabot_holds") or []}


def _covers(ignored, cap, held=False):
    """True when the ignored bound fits the cap: equal to it, or, for a package
    the app holds back, a lower bound that leaves out at least what it does."""
    if ignored is None or ignored == cap or not held:
        return ignored == cap
    own, theirs = ignored.lstrip(">="), cap.lstrip(">=")
    return ignored.startswith(">=") and Version(own) <= Version(theirs)


def _streamlit_caps():
    """{package: upper bound} for each pinned package Streamlit caps."""
    pins = _pins()
    caps = {}
    for text in metadata.requires("streamlit") or []:
        req = Requirement(text)
        if req.marker and "extra" in str(req.marker):
            continue
        name = req.name.lower()
        if name not in pins:
            continue
        for spec in req.specifier:
            if spec.operator == "<":
                caps[name] = f">={spec.version}"
            elif spec.operator == "<=":
                caps[name] = f">{spec.version}"
    return caps


def _ignored():
    config = yaml.safe_load((ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8"))
    pip = next(u for u in config["updates"] if u["package-ecosystem"] == "pip")
    ignored = {}
    for entry in pip.get("ignore", []):
        versions = entry.get("versions", [])
        bounds = [v for v in versions if v.startswith(">")]
        ignored[entry["dependency-name"].lower()] = bounds[0] if bounds else None
    return ignored


def test_streamlit_is_the_pinned_version():
    try:
        installed = metadata.version("streamlit")
    except metadata.PackageNotFoundError:
        pytest.skip("streamlit is not installed")
    assert installed == _pins()["streamlit"], (
        "install requirements.txt to compare the caps of the pinned Streamlit"
    )


def test_every_streamlit_cap_is_ignored():
    ignored, holds = _ignored(), _holds()
    missing = {
        name: cap for name, cap in _streamlit_caps().items()
        if not _covers(ignored.get(name), cap, name in holds)
    }
    assert not missing, (
        "add or update these ignore entries in .github/dependabot.yml "
        f"(versions: [<bound>]) and the table in docs/review-queue.md: {missing}"
    )


def test_no_ignore_entry_outlives_its_cap():
    caps, holds = _streamlit_caps(), _holds()
    stale = sorted(name for name in _ignored() if name not in caps and name not in holds)
    assert not stale, (
        "Streamlit no longer caps these, so drop their ignore entries from "
        f".github/dependabot.yml and the log in docs/review-queue.md: {stale}"
    )


def test_only_a_held_package_may_be_held_back_further():
    assert _covers(">=3", ">=3")
    assert not _covers(">=3", ">=4")  # Streamlit raised its cap
    assert _covers(">=1.25", ">=3", held=True)  # an older NumPy for the app
    assert not _covers(">=4", ">=3", held=True)
    assert not _covers(None, ">=3", held=True)
