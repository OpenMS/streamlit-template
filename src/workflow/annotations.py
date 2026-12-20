"""What users and assistants mark in a workspace: annotations on views, notes on files.

Everything lives in ``<workspace>/annotations/``, so it travels with the
workspace: a shared workspace link, a workspace saved as one file
(``workspace_archive``) or a copy of the folder shows the same labels and notes.

* **Views.** The Viewer draws each experiment inside
  ``openms_insight.annotate_views(store, scope=[dataset])`` and each component
  inside a nested block named after it, so a label put on a spectrum in one
  view is there whenever that dataset's component is drawn, in any view. The
  files are ``annotations/<dataset>/<component>/<Insight type>/<key>.json``
  (openms-insight's ``AnnotationStore`` format: one document per data shown,
  written as operations so a browser and an assistant never overwrite each
  other).
* **Files and datasets.** Notes on an input or result file, or on a dataset as
  a whole, are documents of the scope ``files``, keyed by the file's path in
  the workspace (``datasets/<id>`` for a dataset), holding items of the kind
  ``view`` (a note on the whole thing).

Streamlit-free, so the assistant's tools (``src/agent_access``) and the workflow
process use it too. An openms-insight without ``AnnotationStore`` (before the
version that brought it) still keeps file notes, in the same format, through a
small store of this module's own; views then simply offer no annotations.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import threading
import uuid
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, List, Optional

FOLDER = "annotations"
FILES_SCOPE = "files"
MAX_TEXT = 2000
MAX_ITEMS = 500
_SAFE = re.compile(r"[^A-Za-z0-9._-]+")
_LOCK = threading.Lock()


def _insight():
    """openms-insight's annotation module, or None where it has none."""
    try:
        from openms_insight.core import user_annotations
    except Exception:  # pragma: no cover - depends on the installed version
        return None
    return user_annotations


def supported() -> bool:
    """Whether views can be annotated (openms-insight brings ``annotate_views``)."""
    return _insight() is not None


def folder(workspace: os.PathLike | str) -> Path:
    """The annotations folder of ``workspace``."""
    return Path(workspace, FOLDER)


def safe_part(value: Any) -> str:
    """A file or folder name made from ``value``, as openms-insight makes it."""
    module = _insight()
    if module is not None:
        return module.safe_part(value)
    text = _SAFE.sub("_", str(value)).strip("._")
    return (text or "_")[:120]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class _PlainStore:
    """The part of openms-insight's ``AnnotationStore`` file notes need, for an
    openms-insight that has none. Same files, same format."""

    def __init__(self, path: os.PathLike | str):
        self.folder = Path(path)

    def path(self, scope: Any, key: Any) -> Path:
        parts = scope if isinstance(scope, (list, tuple)) else [scope]
        return self.folder.joinpath(*(safe_part(p) for p in parts), f"{safe_part(key)}.json")

    def load(self, scope: Any, key: Any) -> dict:
        try:
            doc = json.loads(self.path(scope, key).read_text(encoding="utf-8"))
            items = [i for i in doc.get("items", []) if isinstance(i, dict) and i.get("id")]
            return {"schema": 1, "key": safe_part(key), "revision": int(doc.get("revision", 0)),
                    "items": items}
        except (OSError, ValueError, TypeError, AttributeError):
            return {"schema": 1, "key": safe_part(key), "revision": 0, "items": []}

    def keys(self, scope: Any) -> List[str]:
        where = self.path(scope, "_").parent
        if not where.is_dir():
            return []
        return [f.stem for f in sorted(where.glob("*.json")) if self.load(scope, f.stem)["items"]]

    def apply(self, scope: Any, key: Any, ops: Any, author: Optional[str] = None) -> dict:
        with _LOCK:
            doc = self.load(scope, key)
            items = doc["items"]
            changed = False
            for op in ops:
                if op.get("op") == "put":
                    item = dict(op["item"])
                    item.setdefault("id", uuid.uuid4().hex[:12])
                    old = next((i for i in items if i["id"] == item["id"]), None)
                    item["author"] = (old or {}).get("author") or author or "user"
                    item["created"] = (old or {}).get("created") or _now()
                    item["updated"] = _now()
                    items = [i for i in items if i["id"] != item["id"]] + [item]
                    changed = True
                elif op.get("op") == "remove":
                    kept = [i for i in items if i["id"] != op.get("id")]
                    changed |= len(kept) != len(items)
                    items = kept
                elif op.get("op") == "clear" and items:
                    items, changed = [], True
            if not changed:
                return doc
            doc["items"] = items[-MAX_ITEMS:]
            doc["revision"] += 1
            path = self.path(scope, key)
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(doc, handle, indent=1)
            os.replace(tmp, path)
            return doc

    def put(self, scope: Any, key: Any, item: dict, author: Optional[str] = None) -> Optional[dict]:
        item = {**item, "id": item.get("id") or uuid.uuid4().hex[:12]}
        doc = self.apply(scope, key, [{"op": "put", "item": item}], author)
        return next((i for i in doc["items"] if i["id"] == item["id"]), None)

    def remove(self, scope: Any, key: Any, item_id: str) -> bool:
        before = self.load(scope, key)["revision"]
        return self.apply(scope, key, [{"op": "remove", "id": item_id}])["revision"] != before


def store(workspace: os.PathLike | str):
    """The annotation store of ``workspace`` (openms-insight's where it has one)."""
    module = _insight()
    if module is not None:
        return module.AnnotationStore(folder(workspace))
    return _PlainStore(folder(workspace))


# --- Views ------------------------------------------------------------------


@contextmanager
def annotating(workspace: Optional[os.PathLike | str], scope: Any, author: str = "user") -> Iterator[None]:
    """Let every Insight view drawn inside be annotated, kept in ``workspace``
    under ``scope`` (a dataset id, or a list of names). Nested without a
    workspace it adds ``scope`` to the enclosing block's. Does nothing where
    openms-insight cannot annotate."""
    module = _insight()
    if module is None or (workspace is None and scope is None):
        with nullcontext():
            yield
        return
    target = module.AnnotationStore(folder(workspace)) if workspace is not None else None
    with module.annotate_views(target, scope=scope, author=author if target is not None else None):
        yield


def view_annotations(workspace: os.PathLike | str, dataset: Optional[str] = None) -> List[dict]:
    """Every annotation kept for the views of ``dataset`` (all datasets: None),
    each with the ``scope`` and ``key`` it belongs to. File notes are not views."""
    root = folder(workspace)
    if not root.is_dir():
        return []
    base = root / safe_part(dataset) if dataset is not None else root
    found = []
    the_store = store(workspace)
    for path in sorted(base.rglob("*.json")):
        relative = path.relative_to(root)
        scope = list(relative.parts[:-1])
        if not scope or scope[0] == FILES_SCOPE:
            continue
        doc = the_store.load(scope, path.stem)
        for item in doc["items"]:
            found.append({**item, "scope": scope, "key": path.stem})
    return found


def remove_dataset(workspace: os.PathLike | str, dataset: str) -> None:
    """Delete the view annotations of ``dataset`` (its results were deleted)."""
    target = folder(workspace) / safe_part(dataset)
    if target.is_symlink():
        target.unlink()
    elif target.is_dir() and safe_part(dataset) != FILES_SCOPE:
        shutil.rmtree(target, ignore_errors=True)


def workspace_of_cache(cache_path: os.PathLike | str) -> Optional[Path]:
    """The workspace a result store belongs to: ``<workspace>/cache`` or
    ``<workspace>/<workflow>/cache``; the one holding an annotations folder."""
    cache = Path(cache_path)
    for candidate in (cache.parent, cache.parent.parent):
        if folder(candidate).is_dir():
            return candidate
    return None


def cache_hook(cache_path: os.PathLike | str, dataset_id: Optional[str]) -> Optional[Path]:
    """``FileManager.cache_dir_hooks`` entry: a dataset's view annotations go
    with its results. Clearing the whole store keeps them (they may belong to
    another workflow's datasets, and file notes live beside them)."""
    if dataset_id is None:
        return None
    workspace = workspace_of_cache(cache_path)
    if workspace is None:
        return None
    target = folder(workspace) / safe_part(dataset_id)
    if safe_part(dataset_id) == FILES_SCOPE or not target.exists():
        return None
    return target


# --- Notes on files and datasets ---------------------------------------------


def file_key(workspace: os.PathLike | str, path: os.PathLike | str) -> str:
    """The key of a file's notes: its path in the workspace (a file outside,
    referenced in place, by its name)."""
    path = Path(path)
    # By its path first: a demo workspace's files are links to the demo
    for here, root in ((os.path.abspath(path), os.path.abspath(workspace)),
                       (path.resolve(), Path(workspace).resolve())):
        try:
            return Path(here).relative_to(root).as_posix()
        except ValueError:
            continue
    return path.name


def dataset_key(dataset: str) -> str:
    """The key of a dataset's notes (a run, a comparison: what a Viewer shows)."""
    return f"datasets/{dataset}"


def _stored(key: str) -> str:
    """The file name the notes under ``key`` are kept in: readable, and with a
    hash of the whole key, so keys that read alike on disk (``a/b`` and
    ``a_b``, long paths cut short) never share one."""
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]
    return f"{safe_part(key)[:80]}-{digest}"


def _notes_lock(workspace):
    """Held around every write of notes: other processes (an assistant's
    server, another Streamlit replica) write the same files."""
    from src.workflow.file_lock import file_lock

    return file_lock(folder(workspace) / ".notes.lock")


def notes(workspace: os.PathLike | str, key: str) -> List[dict]:
    """The notes kept under ``key`` (``file_key`` / ``dataset_key``), oldest first."""
    return store(workspace).load(FILES_SCOPE, _stored(key))["items"]


def add_note(workspace: os.PathLike | str, key: str, text: str, author: str = "user",
             note_id: Optional[str] = None) -> Optional[dict]:
    """Add a note under ``key`` (or replace the note ``note_id``); returns it as kept."""
    text = str(text or "").strip()[:MAX_TEXT]
    if not text:
        return None
    item = {"kind": "view", "text": text}
    if note_id:
        item["id"] = note_id
    with _notes_lock(workspace):
        _remember_path(workspace, key)
        return store(workspace).put(FILES_SCOPE, _stored(key), item, author)


def remove_note(workspace: os.PathLike | str, key: str, note_id: str) -> bool:
    """Remove one note under ``key``; whether there was one."""
    with _notes_lock(workspace):
        return store(workspace).remove(FILES_SCOPE, _stored(key), note_id)


def file_notes(workspace, path) -> List[dict]:
    """The notes on the file ``path``."""
    return notes(workspace, file_key(workspace, path))


def add_file_note(workspace, path, text: str, author: str = "user",
                  note_id: Optional[str] = None) -> Optional[dict]:
    """Add a note to the file ``path``."""
    return add_note(workspace, file_key(workspace, path), text, author, note_id)


_PATHS = "_paths.json"


def _paths_file(workspace) -> Path:
    return folder(workspace) / FILES_SCOPE / _PATHS


def _remember_path(workspace, key: str) -> None:
    """File names are made safe for the disk; this keeps the real path of each."""
    target = _paths_file(workspace)
    with _LOCK:
        try:
            paths = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            paths = {}
        if not isinstance(paths, dict):
            paths = {}
        if paths.get(_stored(key)) == key:
            return
        paths[_stored(key)] = key
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=target.parent, suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(paths, handle, indent=1)
        os.replace(tmp, target)


def all_file_notes(workspace: os.PathLike | str) -> dict:
    """Everything with notes: {key (a file's path, ``datasets/<id>``): [notes]}."""
    try:
        paths = json.loads(_paths_file(workspace).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        paths = {}
    the_store = store(workspace)
    result = {}
    for key in the_store.keys(FILES_SCOPE):
        if key == Path(_PATHS).stem:
            continue
        items = the_store.load(FILES_SCOPE, key)["items"]
        if items:
            result[paths.get(key, key) if isinstance(paths, dict) else key] = items
    return result
