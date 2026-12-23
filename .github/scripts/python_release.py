#!/usr/bin/env python3
"""Move an app to the newest Python its dependencies install on.

Used by .github/workflows/python-release.yml, in the template and in every app
made from it. Standard library, plus `uv` on the PATH for the install check.

The app's Python is the minor version in `.python-version`, which CI, the
Docker images and the desktop apps read. Dependabot cannot update it, so this
script does: it lists the stable Python minor versions newer than that one
(from the manifest actions/setup-python installs from), and tries, newest
first, whether the app's requirements install on each with wheels only. The
newest that does is written to `.python-version`; the ones above it are
reported with what blocks them.

    python .github/scripts/python_release.py [--manifest FILE] [--dry-run]

Writes `key=value` lines to $GITHUB_OUTPUT (or stdout): status (up-to-date,
blocked, upgraded), old, new, notes.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

MANIFEST = "https://raw.githubusercontent.com/actions/python-versions/main/versions-manifest.json"
REQUIREMENTS = ("requirements.txt", "requirements-app.txt")
NODEPS = "requirements-nodeps.txt"


def parse_minor(text: str):
    m = re.match(r"\s*(\d+)\.(\d+)", text)
    return (int(m.group(1)), int(m.group(2))) if m else None


def stable_minors(manifest: list) -> list:
    """Stable minor versions with a Linux x64 build, newest first."""
    found = set()
    for entry in manifest:
        if not entry.get("stable"):
            continue
        if not any(f.get("platform") == "linux" and f.get("arch") == "x64"
                   for f in entry.get("files", [])):
            continue
        v = parse_minor(entry.get("version", ""))
        if v:
            found.add(v)
    return sorted(found, reverse=True)


def fmt(v) -> str:
    return f"{v[0]}.{v[1]}"


def blocker(output: str) -> str:
    """The lines of uv's error that say what does not install."""
    lines = [l.strip(" ╰─▶") .strip() for l in output.splitlines()]
    lines = [l for l in lines if l and not l.startswith(("hint:", "Using ", "Resolved", "Would"))]
    return " ".join(lines)[:400] or "no output"


def installs(version, root: Path):
    """(True, "") when the requirements install on Python `version` from wheels."""
    with tempfile.TemporaryDirectory() as tmp:
        venv = Path(tmp, "venv")
        r = subprocess.run(["uv", "venv", "-q", "--python", fmt(version), str(venv)],
                           capture_output=True, text=True)
        if r.returncode:
            return False, f"no Python {fmt(version)}: " + blocker(r.stderr + r.stdout)
        py = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        reqs = [a for f in REQUIREMENTS if (root / f).is_file() for a in ("-r", str(root / f))]
        checks = [reqs]
        if (root / NODEPS).is_file():
            checks.append(["--no-deps", "-r", str(root / NODEPS)])
        for args in checks:
            r = subprocess.run(["uv", "pip", "install", "--dry-run", "-q", "--only-binary", ":all:",
                                "--python", str(py), *args], capture_output=True, text=True)
            if r.returncode:
                return False, blocker(r.stderr + r.stdout)
    return True, ""


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--manifest", help="a versions-manifest.json to read instead of downloading it")
    ap.add_argument("--dry-run", action="store_true", help="do not write .python-version")
    ap.add_argument("--root", default=".")
    args = ap.parse_args(argv)
    root = Path(args.root)

    out_path = os.environ.get("GITHUB_OUTPUT")

    def done(status, **values):
        lines = [f"status={status}"] + [f"{k}={v}" for k, v in values.items()]
        if out_path:
            with open(out_path, "a") as fh:
                fh.write("\n".join(lines) + "\n")
        print("\n".join(lines))
        return 0

    pyver = root / ".python-version"
    current = parse_minor(pyver.read_text()) if pyver.is_file() else None
    if not current:
        print(".python-version is missing or holds no X.Y version", file=sys.stderr)
        return 1

    if args.manifest:
        manifest = json.loads(Path(args.manifest).read_text())
    else:
        with urllib.request.urlopen(MANIFEST, timeout=60) as resp:
            manifest = json.load(resp)
    newer = [v for v in stable_minors(manifest) if v > current]
    if not newer:
        return done("up-to-date", old=fmt(current))

    notes = []
    for v in newer:
        ok, why = installs(v, root)
        if ok:
            if not args.dry_run:
                pyver.write_text(fmt(v) + "\n")
            return done("upgraded", old=fmt(current), new=fmt(v), notes=" | ".join(notes))
        notes.append(f"Python {fmt(v)}: {why}")
    return done("blocked", old=fmt(current), new=fmt(newer[0]), notes=" | ".join(notes))


if __name__ == "__main__":
    sys.exit(main())
