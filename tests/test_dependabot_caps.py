"""Dependabot leaves out exactly the versions the pinned Streamlit does not allow.

Streamlit caps several of the packages pinned in requirements.txt (pandas<4,
protobuf<8, ...). A Dependabot PR beyond such a cap can never install, so
.github/dependabot.yml ignores those versions. This test reads Streamlit's own
requirements, so a Streamlit update that raises, adds or drops a cap fails here
until the ignore list follows it. The table in docs/review-queue.md is not read
here: update it by hand with the ignore list.

An app may ignore more than Streamlit's caps: entries for packages Streamlit
does not require (an app's own pins), and a lower bound than Streamlit's cap
for a package the app holds back further (an older NumPy, for example).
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
    for line in (ROOT / "requirements.txt").read_text().splitlines():
        match = re.match(r"^([A-Za-z0-9_.\-]+)==([^\s;#]+)", line)
        if match:
            pins[match.group(1).lower()] = match.group(2)
    return pins


def _streamlit_requires():
    """Names of the packages Streamlit itself requires (extras left out)."""
    names = set()
    for text in metadata.requires("streamlit") or []:
        req = Requirement(text)
        if not (req.marker and "extra" in str(req.marker)):
            names.add(req.name.lower())
    return names


def _covers(ignored, cap):
    """True when the ignored bound leaves out at least what the cap does."""
    if ignored is None or ignored == cap:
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
    config = yaml.safe_load((ROOT / ".github" / "dependabot.yml").read_text())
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
    ignored = _ignored()
    missing = {
        name: cap for name, cap in _streamlit_caps().items()
        if not _covers(ignored.get(name), cap)
    }
    assert not missing, (
        "add or update these ignore entries in .github/dependabot.yml "
        f"(versions: [<bound>]) and the table in docs/review-queue.md: {missing}"
    )


def test_no_ignore_entry_outlives_its_cap():
    caps = _streamlit_caps()
    required = _streamlit_requires()
    # Entries for packages Streamlit does not require belong to the app.
    stale = sorted(name for name in _ignored() if name in required and name not in caps)
    assert not stale, (
        "Streamlit no longer caps these, so drop their ignore entries from "
        f".github/dependabot.yml and the log in docs/review-queue.md: {stale}"
    )


def test_an_app_may_hold_back_further():
    assert _covers(">=3", ">=3")
    assert _covers(">=1.25", ">=3")  # an older NumPy than Streamlit needs
    assert not _covers(">=4", ">=3")
    assert not _covers(None, ">=3")
