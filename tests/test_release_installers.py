"""The daily installer check (.github/scripts/release_installers.py) and the
desktop build's rebuild of a release (build-desktop-app.yaml, `release_tag`)."""

import importlib.util
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / ".github" / "scripts" / "release_installers.py"
spec = importlib.util.spec_from_file_location("release_installers", SCRIPT)
ri = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ri)

ALL = ["App-Setup.exe", "App-macOS-arm64.dmg", "App-Linux-x86_64.AppImage",
       "App-command-line-tools-Windows-x86_64.exe"]


def release(tag="v2.6.0", assets=(), published="2026-12-02T13:52:28Z", draft=False):
    return {"tag_name": tag, "html_url": f"https://github.com/o/r/releases/tag/{tag}",
            "assets": [{"name": n} for n in assets], "published_at": published, "draft": draft}


def run(event, status="completed", conclusion="success"):
    return {"event": event, "status": status, "conclusion": conclusion, "html_url": "https://x"}


def test_missing_platforms():
    assert ri.missing_platforms(ALL) == []
    assert ri.missing_platforms([]) == ["Windows", "macOS", "Linux"]
    # The command line tools installer is no app installer.
    assert ri.missing_platforms(ALL[1:]) == ["Windows"]


def test_newest_release_skips_drafts():
    old = release("v1", published="2026-11-01T00:00:00Z")
    new = release("v2", published="2026-12-01T00:00:00Z")
    draft = release("v3", published=None, draft=True)
    assert ri.newest_release([old, draft, new])["tag_name"] == "v2"
    assert ri.newest_release([]) is None


def test_complete_release_and_working_nightly():
    assert ri.plan(release(assets=ALL), [run("schedule")], "") == ([], None, False)


def test_missing_installers_are_rebuilt_once():
    problems, rebuild, failing = ri.plan(release(), [run("schedule")], "")
    assert rebuild == "v2.6.0" and not failing and len(problems) == 1
    # The next day, the rebuild did not attach them: report, do not rebuild again.
    problems, rebuild, failing = ri.plan(release(), [], ri.marker("v2.6.0"))
    assert rebuild is None and failing


def test_no_rebuild_while_a_desktop_build_runs():
    problems, rebuild, failing = ri.plan(release(), [run("release", status="in_progress", conclusion=None)], "")
    assert rebuild is None and not failing and "running" in problems[0]


def test_nightly_that_did_not_start_fails_the_check():
    problems, rebuild, failing = ri.plan(release(assets=ALL), [run("schedule", conclusion="startup_failure"), run("schedule")], "")
    assert failing and "startup failure" in problems[0]
    # Only the newest nightly counts.
    assert ri.plan(release(assets=ALL), [run("schedule"), run("schedule", conclusion="failure")], "")[2] is False


def test_desktop_build_attaches_a_rebuilt_release():
    wf = yaml.safe_load((ROOT / ".github/workflows/build-desktop-app.yaml").read_text())
    on = wf.get("on", wf.get(True))
    assert "release_tag" in on["workflow_dispatch"]["inputs"]
    assert "inputs.release_tag" in wf["jobs"]["release"]["if"]
    upload = wf["jobs"]["release"]["steps"][-1]
    assert "inputs.release_tag" in upload["env"]["RELEASE_TAG"]
    # Every job that checks out the app builds from the release's tag.
    for name, job in wf["jobs"].items():
        for step in job.get("steps", []):
            if str(step.get("uses", "")).startswith("actions/checkout"):
                assert "inputs.release_tag" in step["with"]["ref"], name


def test_a_rebuild_run_counts_as_rebuilt_once():
    release = {"tag_name": "v2.6.0", "html_url": "u", "assets": []}
    run = {"event": "workflow_dispatch", "status": "completed", "conclusion": "failure",
           "display_title": ri.rebuild_title("v2.6.0"), "html_url": "r"}
    problems, rebuild, failing = ri.plan(release, [run], None)
    assert rebuild is None and failing and problems


def test_rebuild_runs_carry_their_tag_in_the_name():
    text = (ROOT / ".github" / "workflows" / "build-desktop-app.yaml").read_text()
    assert "format('Rebuild installers of {0}', inputs.release_tag)" in text
    assert 'select(.event == "schedule")][0].head_sha' in text
