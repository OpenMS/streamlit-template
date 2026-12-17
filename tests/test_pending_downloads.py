"""
Files an import is still downloading: their names are known when the import
starts (pending.assign_names), they can be selected at once, a run waits for
them as its first step, and the download badge summarises the import.
"""
import json
import os
import sys
import threading
import time
from pathlib import Path

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.append(PROJECT_ROOT)

from src.data_import import job, pending  # noqa: E402
from src.workflow import tasks  # noqa: E402
from src.workflow.job_timeout import count_input_files  # noqa: E402
from src.workflow.progress import RunProgress  # noqa: E402


def _targets(tmp_path):
    folder = tmp_path / "wf" / "input-files" / "mzML-files"
    folder.mkdir(parents=True)
    return {"mzML-files": {"dir": str(folder), "file_types": ["mzML"]}}


def _running_import(tmp_path, names=("a.mzML", "b.mzML")):
    """A workflow folder with a running import of ``names``."""
    targets = _targets(tmp_path)
    items = [{"id": f"id{i}", "name": n, "kind": "file", "target": "mzML-files", "size": 10}
             for i, n in enumerate(names)]
    pending.assign_names(items, targets)
    directory = pending.job_dir(tmp_path / "wf")
    directory.mkdir(parents=True)
    (directory / "request.json").write_text(json.dumps({"items": items, "targets": targets}))
    job.write_status(directory, {
        "state": "running", "heartbeat": time.time(), "imported": [], "errors": [],
        "total_items": len(items), "done_items": 0,
    })
    return tmp_path / "wf", Path(targets["mzML-files"]["dir"]), items


def _after_awaited(monkeypatch):
    """An event set once the run has looked up the files it waits for, so a
    test delivers them only after the run knows it is waiting."""
    looked_up = threading.Event()
    original = pending.awaited

    def awaited(*args, **kwargs):
        result = original(*args, **kwargs)
        looked_up.set()
        return result

    monkeypatch.setattr(pending, "awaited", awaited)
    return looked_up


def test_assign_names_strips_gz_and_makes_names_unique(tmp_path):
    targets = _targets(tmp_path)
    items = [
        {"name": "run.mzML.gz", "kind": "file", "target": "mzML-files"},
        {"name": "run.mzML", "kind": "file", "target": "mzML-files"},
        {"name": "RUN.mzML", "kind": "file", "target": "mzML-files"},
        {"name": "data.zip", "kind": "archive", "target": "*"},
        {"name": "x.d", "kind": "folder", "target": "mzML-files"},
    ]
    pending.assign_names(items, targets)
    assert [i.get("dest_name") for i in items] == [
        "run.mzML", "run_2.mzML", "RUN_3.mzML", None, "x.d"]


def test_assign_names_keeps_names_given_before(tmp_path):
    targets = _targets(tmp_path)
    items = [{"name": "a.mzML", "kind": "file", "target": "mzML-files", "dest_name": "kept.mzML"}]
    assert pending.assign_names(items, targets)[0]["dest_name"] == "kept.mzML"


def test_pending_files_lists_the_files_not_yet_downloaded(tmp_path):
    wf, folder, _ = _running_import(tmp_path)
    assert pending.pending_files(wf) == [str(folder / "a.mzML"), str(folder / "b.mzML")]
    assert pending.pending_files(wf, "other-key") == []

    status = job.read_status(pending.job_dir(wf))
    status["imported"] = [{"id": "id0", "name": "a.mzML", "key": "mzML-files"}]
    job.write_status(pending.job_dir(wf), status)
    assert pending.pending_files(wf) == [str(folder / "b.mzML")]

    status["state"] = "finished"
    job.write_status(pending.job_dir(wf), status)
    assert pending.pending_files(wf) == []


def test_a_stalled_import_has_no_pending_files(tmp_path):
    wf, _, _ = _running_import(tmp_path)
    status = job.read_status(pending.job_dir(wf))
    status["heartbeat"] = time.time() - job.STALE_AFTER - 5
    job.write_status(pending.job_dir(wf), status)
    assert pending.pending_files(wf) == []
    assert pending.running_imports(tmp_path) == []


def test_awaited_names_only_the_files_the_settings_use(tmp_path):
    wf, folder, _ = _running_import(tmp_path)
    params = {"mzML-files": [str(folder / "b.mzML"), str(folder / "old.mzML")],
              "Tool": {"x": 1}}
    assert pending.awaited(wf, params) == [str(folder / "b.mzML")]
    assert pending.awaited(wf, {"mzML-files": []}) == []


def test_running_imports_finds_the_workflow_folders(tmp_path):
    wf, _, _ = _running_import(tmp_path)
    assert pending.running_imports(tmp_path) == [wf]


def test_wait_for_returns_when_the_file_arrives(tmp_path):
    wf, folder, _ = _running_import(tmp_path, names=("a.mzML",))
    target = folder / "a.mzML"

    def deliver():
        time.sleep(0.1)
        target.write_text("data")
        status = job.read_status(pending.job_dir(wf))
        status["imported"] = [{"id": "id0", "name": "a.mzML", "key": "mzML-files"}]
        status["state"] = "finished"
        job.write_status(pending.job_dir(wf), status)

    arrived = []
    threading.Thread(target=deliver).start()
    missing = pending.wait_for(wf, [str(target)], on_arrived=arrived.append, poll=0.02, timeout=5)
    assert missing == {}
    assert arrived == [str(target)]


def test_wait_for_names_why_a_file_did_not_arrive(tmp_path):
    wf, folder, _ = _running_import(tmp_path)
    status = job.read_status(pending.job_dir(wf))
    status["failed"] = {"id0": "HTTP 404"}
    status["state"] = "cancelled"
    job.write_status(pending.job_dir(wf), status)
    missing = pending.wait_for(wf, [str(folder / "a.mzML"), str(folder / "b.mzML")], poll=0.01)
    # The ids were read while the import ran, so the 404 is reported.
    assert missing[str(folder / "b.mzML")] == "the import was cancelled"


def test_wait_for_gives_up_after_its_timeout(tmp_path):
    wf, folder, _ = _running_import(tmp_path, names=("a.mzML",))
    missing = pending.wait_for(wf, [str(folder / "a.mzML")], poll=0.01, timeout=0.05)
    assert "still downloading" in missing[str(folder / "a.mzML")]


class _Logger:
    def __init__(self):
        self.lines = []

    def log(self, message, level=0):
        self.lines.append(message)


class _Executor:
    def __init__(self, workflow_dir):
        self.progress = RunProgress(workflow_dir)


def test_a_run_waits_for_its_files_as_its_first_step(tmp_path, monkeypatch):
    wf, folder, _ = _running_import(tmp_path, names=("a.mzML",))
    target = folder / "a.mzML"
    looked_up = _after_awaited(monkeypatch)

    def deliver():
        assert looked_up.wait(5)
        target.write_text("data")
        status = job.read_status(pending.job_dir(wf))
        status["imported"] = [{"id": "id0", "name": "a.mzML", "key": "mzML-files"}]
        job.write_status(pending.job_dir(wf), status)

    threading.Thread(target=deliver).start()
    logger, executor = _Logger(), _Executor(wf)
    original = pending.POLL_SECONDS
    pending.POLL_SECONDS = 0.02
    try:
        tasks._wait_for_downloads(wf, {"mzML-files": [str(target)]}, logger, executor)
    finally:
        pending.POLL_SECONDS = original
    state = json.loads((wf / "logs" / "progress.json").read_text())
    step = state["steps"][0]
    assert step["tool"] == "Download" and step["kind"] == "download"
    assert step["files"][0]["status"] != "failed"
    assert any("All 1 file(s) downloaded" in line for line in logger.lines)


def test_a_run_fails_naming_the_files_that_did_not_arrive(tmp_path, monkeypatch):
    wf, folder, _ = _running_import(tmp_path, names=("a.mzML",))
    looked_up = _after_awaited(monkeypatch)

    def fail():
        assert looked_up.wait(5)
        status = job.read_status(pending.job_dir(wf))
        status["failed"] = {"id0": "HTTP 404"}
        job.write_status(pending.job_dir(wf), status)

    threading.Thread(target=fail).start()
    logger, executor = _Logger(), _Executor(wf)
    pending.POLL_SECONDS, original = 0.02, pending.POLL_SECONDS
    try:
        tasks._wait_for_downloads(wf, {"mzML-files": [str(folder / "a.mzML")]}, logger, executor)
    except tasks.WorkflowExecutionError as e:
        assert "a.mzML (HTTP 404)" in str(e)
    else:
        raise AssertionError("the run should fail")
    finally:
        pending.POLL_SECONDS = original


def test_a_run_without_pending_files_does_not_wait(tmp_path):
    logger, executor = _Logger(), _Executor(tmp_path)
    tasks._wait_for_downloads(tmp_path, {"mzML-files": ["x.mzML"]}, logger, executor)
    assert logger.lines == []
    assert not (tmp_path / "logs" / "progress.json").exists()


def test_files_still_downloading_count_for_the_time_limit(tmp_path):
    present = tmp_path / "a.mzML"
    present.write_text("x")
    missing = str(tmp_path / "b.mzML")
    params = {"mzML-files": [str(present), missing]}
    assert count_input_files(params) == 1
    assert count_input_files(params, pending=[missing]) == 2


def test_badge_summary():
    from src.data_import.badge import _size, summary
    info = summary({"total_items": 3, "done_items": 5, "bytes_done": 10, "bytes_total": 20,
                    "active": {"t1": "a.raw"}, "imported": [{}], "errors": ["x"],
                    "state": "running"})
    assert info["done"] == 3 and info["total"] == 3
    assert info["active"] == ["a.raw"] and info["imported"] == 1 and info["errors"] == 1
    assert _size(512) == "512 B" and _size(1536) == "1.5 KB"


def test_awaited_includes_files_whose_download_failed(tmp_path):
    wf, folder, _ = _running_import(tmp_path)
    status = job.read_status(pending.job_dir(wf))
    status["failed"] = {"id0": "HTTP 404"}
    status["state"] = "finished"
    job.write_status(pending.job_dir(wf), status)
    params = {"mzML-files": [str(folder / "a.mzML")]}
    assert pending.awaited(wf, params) == [str(folder / "a.mzML")]


def test_a_failed_download_over_an_old_file_is_reported(tmp_path):
    wf, folder, _ = _running_import(tmp_path, names=("a.mzML",))
    (folder / "a.mzML").write_text("an older copy")
    status = job.read_status(pending.job_dir(wf))
    status["failed"] = {"id0": "HTTP 404"}
    status["state"] = "finished"
    job.write_status(pending.job_dir(wf), status)
    missing = pending.wait_for(wf, [str(folder / "a.mzML")], poll=0.01, timeout=1)
    assert missing == {str(folder / "a.mzML"): "HTTP 404"}


def test_a_file_on_disk_and_still_listed_by_the_import_is_offered_once(tmp_path, monkeypatch):
    """The import names its files by absolute path; the page lists the folder
    by the workflow's own (relative) path. A file in both is one option."""
    from types import SimpleNamespace
    from src.workflow.StreamlitUI import StreamlitUI

    wf, folder, items = _running_import(tmp_path)
    (folder / items[0]["dest_name"]).write_text("arrived")
    monkeypatch.chdir(tmp_path)
    ui = SimpleNamespace(workflow_dir=Path("wf"))
    ui._downloading = lambda key: StreamlitUI._downloading(
        SimpleNamespace(workflow_dir=wf), key
    )
    options = StreamlitUI._input_file_options(ui, "mzML-files")
    assert sorted(Path(o).name for o in options) == ["a.mzML", "b.mzML"]


def test_the_badge_loads_the_download_code_only_for_a_workspace_with_an_import():
    """Every page draws the badge, so importing it must not load the download
    code (the import job and requests): a workspace without an import never
    needs it."""
    import subprocess

    code = (
        "import sys\n"
        "import src.data_import.badge as badge\n"
        "from src.data_import import pending\n"
        "assert badge.STATUS_FILES == f'*/{pending.JOB_FOLDER}/status.json'\n"
    )
    loaded = (
        "import sys\n"
        "import src.data_import.badge\n"
        "print(','.join(m for m in ('src.data_import.job', 'src.data_import.pending',"
        " 'requests') if m in sys.modules))\n"
    )
    out = subprocess.run([sys.executable, "-c", loaded], cwd=PROJECT_ROOT,
                         capture_output=True, text=True, check=True).stdout.strip()
    assert out == "", f"importing the badge loaded {out}"
    subprocess.run([sys.executable, "-c", code], cwd=PROJECT_ROOT, check=True)


def test_the_badge_shows_nothing_for_a_workspace_without_an_import(tmp_path, monkeypatch):
    from unittest.mock import MagicMock
    from src.data_import import badge

    st = MagicMock()
    st.session_state = {}
    monkeypatch.setattr(badge, "st", st)
    (tmp_path / "wf").mkdir()
    badge.import_badge(tmp_path)
    assert not st.method_calls
