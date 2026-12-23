"""Files an import is still downloading, usable before they arrive.

An import (``job.run_import``) runs in the background. Each file and Bruker
folder it was asked for gets its final name when the import starts
(``assign_names``), so the path it will have in its upload folder is known
from the first second: file selection lists it (marked as downloading), a
workflow can be started with it, and the run waits for it as its first step
(``wait_for``, called by ``tasks.execute_workflow``).

Only the files of whole archives are unknown until they are unpacked; they
show up once they are there. Streamlit-free: the run uses it too.
"""
import json
import time
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional

from src.data_import import job

JOB_FOLDER = "link-import"
# How often a waiting run looks at the import again
POLL_SECONDS = 2.0


def job_dir(workflow_dir) -> Path:
    return Path(workflow_dir, JOB_FOLDER)


def assign_names(items: List[dict], targets: Dict[str, dict]) -> List[dict]:
    """Give every file and folder item the name it will have in its upload
    folder (``dest_name``): a .gz loses its extension, and a name taken by an
    earlier item of the same import gets ``_2``, ``_3``. Kept in the request,
    so a restarted import keeps the names. Archives are left out: their
    files are known only once they are unpacked."""
    used = set()
    for item in items:
        if item.get("kind") == "archive" or item.get("target") not in targets:
            continue
        name = item.get("dest_name") or (
            item["name"] if item.get("kind") == "folder" else job._strip_gz(item["name"])
        )
        stem, dot, ext = name.partition(".")
        n = 2
        while (item["target"], name.lower()) in used:
            name = f"{stem}_{n}{dot}{ext}"
            n += 1
        used.add((item["target"], name.lower()))
        item["dest_name"] = name
    return items


def _request(directory: Path) -> dict:
    try:
        with open(Path(directory, "request.json"), "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def pending_items(workflow_dir) -> List[dict]:
    """The items the running import of ``workflow_dir`` has not finished yet:
    ``{"id", "name", "key", "path", "size"}``, in request order."""
    directory = job_dir(workflow_dir)
    status = job.read_status(directory)
    if not job.is_running(status):
        return []
    request = _request(directory)
    targets = request.get("targets") or {}
    done = {e.get("id") for e in status.get("imported", [])} | set(status.get("failed") or {})
    pending = []
    for item in request.get("items") or []:
        target = targets.get(item.get("target"))
        if item.get("id") in done or not item.get("dest_name") or not target:
            continue
        pending.append({
            "id": item["id"], "name": item["dest_name"], "key": item["target"],
            "path": str(Path(target["dir"], item["dest_name"])), "size": item.get("size") or 0,
        })
    return pending


def _item_paths(workflow_dir) -> Dict[str, str]:
    """Path -> item id of every named item of the last import, whether it is
    still downloading, done or failed."""
    request = _request(job_dir(workflow_dir))
    targets = request.get("targets") or {}
    paths = {}
    for item in request.get("items") or []:
        target = targets.get(item.get("target"))
        if item.get("dest_name") and target and item.get("id"):
            paths[str(Path(target["dir"], item["dest_name"]))] = item["id"]
    return paths


def pending_files(workflow_dir, key: Optional[str] = None) -> List[str]:
    """Paths of the files still downloading, of upload ``key`` or of all."""
    return [p["path"] for p in pending_items(workflow_dir) if key is None or p["key"] == key]


def _paths_in(value) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from _paths_in(v)
    elif isinstance(value, dict):
        for v in value.values():
            yield from _paths_in(v)


def awaited(workflow_dir, params: dict) -> List[str]:
    """The files of the last import that ``params`` (a workflow's settings)
    use and that have not arrived: still downloading, failed, or left
    unfinished when the import ended. A run waits for them (or names why
    they are missing) instead of starting without them."""
    items = _item_paths(workflow_dir)
    if not items:
        return []
    pending = set(pending_files(workflow_dir))
    status = job.read_status(job_dir(workflow_dir))
    imported = {e.get("id") for e in status.get("imported", [])}
    failed = set(status.get("failed") or {})

    def not_arrived(path):
        if path in pending or items[path] in failed:
            return True
        return items[path] not in imported and not Path(path).exists()

    return list(dict.fromkeys(
        p for p in _paths_in(params) if p in items and not_arrived(p)
    ))


def wait_for(
    workflow_dir,
    paths: List[str],
    log: Callable[[str], None] = lambda message: None,
    on_arrived: Callable[[str], None] = lambda path: None,
    poll: Optional[float] = None,
    timeout: Optional[float] = None,
) -> Dict[str, str]:
    """Wait until the import has finished each of ``paths``.

    Returns the paths that did not arrive, each with why (the import's error,
    cancelled or stopped); an empty dict when all are there.
    """
    poll = POLL_SECONDS if poll is None else poll
    waiting = list(paths)
    missing: Dict[str, str] = {}
    started = time.monotonic()
    directory = job_dir(workflow_dir)
    ids = _item_paths(workflow_dir)
    while waiting:
        still = set(pending_files(workflow_dir))
        failed = job.read_status(directory).get("failed") or {}
        for path in list(waiting):
            if path in still:
                continue
            waiting.remove(path)
            # A failed download counts as missing even when an older file of
            # the same name is still there.
            if ids.get(path) not in failed and Path(path).exists():
                log(f"Downloaded {Path(path).name}")
                on_arrived(path)
            else:
                missing[path] = _why_missing(directory, ids.get(path))
        if not waiting:
            break
        if timeout is not None and time.monotonic() - started > timeout:
            for path in waiting:
                missing[path] = "still downloading when the run stopped waiting"
            break
        time.sleep(poll)
    return missing


def _why_missing(directory: Path, item_id: Optional[str]) -> str:
    status = job.read_status(directory)
    error = (status.get("failed") or {}).get(item_id) if item_id else None
    if error:
        return error
    if status.get("state") == "cancelled":
        return "the import was cancelled"
    if job.is_interrupted(status):
        return "the import stopped; continue it on the page where it was started"
    return "the import did not deliver it"


def running_imports(workspace) -> List[Path]:
    """The workflow folders of ``workspace`` whose import is running."""
    found = []
    for status_file in sorted(Path(workspace).glob(f"*/{JOB_FOLDER}/status.json")):
        if job.is_running(job.read_status(status_file.parent)):
            found.append(status_file.parent.parent)
    return found
