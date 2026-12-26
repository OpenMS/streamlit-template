"""A workspace as one file: save it, send it, open it elsewhere with everything in it.

``pack`` writes a zip of the workspace (input files, settings, runs and their
results, views, annotations and notes, the processing reports) with a manifest
``openms-workspace.json`` naming the app and its version. ``unpack`` opens such
a file as a new workspace beside the others, after checking it:

* every member stays inside the new folder (no absolute paths, no ``..``, no
  links), and the members add up to at most ``max_bytes`` and ``max_files``;
* the manifest names this app: a workspace of another app holds settings and
  results this app cannot read, so it is refused (``ForeignWorkspace``) unless
  the caller allows it;
* nothing is written to the target until all of that is known, and the folder
  appears only once complete (unpacked beside it, then renamed).

What belongs to the computer and not to the workspace is left out: running
processes (``pids/``), sync links and tokens, an assistant's activity log and
link, downloads in progress. A file referenced in place (``external_files.txt``)
is not copied; the reference travels and works where the same path exists
(an online app opens the file without it, ``keep_external=False``).
Links in the workspace (files of a demo workspace) are saved as the files they
point to. Streamlit-free.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import IO, Iterable, Iterator, Optional, Tuple, Union

MANIFEST = "openms-workspace.json"
FORMAT = "openms-workspace"
SCHEMA = 1
SUFFIX = ".openms-workspace.zip"
MAX_BYTES = 50 * 1024**3
MAX_FILES = 200_000
MAX_MANIFEST_BYTES = 1024**2
EXTERNAL = "external_files.txt"

# Not part of what a workspace holds, but of the computer it is on
_SKIP_DIRS = {"pids", "__pycache__", "link-import", ".sync-uploads", ".sync-tokens"}
_SKIP_FILES = {
    ".sync.json", ".sync-cache.json", ".sync-prefs.json", ".agent-activity.jsonl",
    ".agent-show.json", ".agent-link.json", ".developer-mode", ".job_id", MANIFEST,
}
_SKIP_SUFFIXES = (".part", ".tmp", ".lock", ".sync-part")


class ArchiveError(ValueError):
    """The file is not a workspace that can be opened; the message says why."""


class ForeignWorkspace(ArchiveError):
    """The file holds another app's workspace."""

    def __init__(self, app: str, expected: str):
        super().__init__(
            f"This file holds a workspace of {app or 'an unknown app'}, not of {expected}. "
            f"Open it in {app or 'that app'}."
        )
        self.app = app
        self.expected = expected


def _skipped(relative: PurePosixPath) -> bool:
    if any(part in _SKIP_DIRS for part in relative.parts[:-1]):
        return True
    name = relative.name
    return name in _SKIP_FILES or name.endswith(_SKIP_SUFFIXES)


def members(workspace: Union[str, os.PathLike]) -> Iterator[Tuple[Path, str]]:
    """The files ``pack`` saves: (path on disk, name in the archive)."""
    root = Path(workspace)
    for folder, dirs, files in os.walk(root, followlinks=True):
        relative_dir = PurePosixPath(Path(folder).relative_to(root).as_posix())
        dirs[:] = sorted(d for d in dirs if d not in _SKIP_DIRS)
        for name in sorted(files):
            relative = relative_dir / name if str(relative_dir) != "." else PurePosixPath(name)
            if _skipped(relative):
                continue
            path = Path(folder, name)
            if path.is_file():
                yield path, relative.as_posix()


def manifest(app: str, version: str = "", note: str = "") -> dict:
    return {
        "format": FORMAT,
        "schema": SCHEMA,
        "app": app,
        "version": version,
        "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        **({"note": note} if note else {}),
    }


def pack(workspace: Union[str, os.PathLike], target: Union[str, os.PathLike, IO[bytes]],
         app: str, version: str = "", note: str = "") -> int:
    """Write ``workspace`` as one file to ``target`` (a path or a binary file);
    returns the number of files saved."""
    count = 0
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as archive:
        archive.writestr(MANIFEST, json.dumps(manifest(app, version, note), indent=1))
        for path, name in members(workspace):
            # mzML and parquet compress little and cost a lot of time
            already = path.suffix.lower() in {".parquet", ".gz", ".zip", ".png", ".jpg", ".mp4", ".raw"}
            archive.write(path, name, compress_type=zipfile.ZIP_STORED if already else zipfile.ZIP_DEFLATED)
            count += 1
    return count


def read_manifest(source: Union[str, os.PathLike, IO[bytes]]) -> dict:
    """The manifest of a saved workspace; ``ArchiveError`` when it is none."""
    try:
        with zipfile.ZipFile(source) as archive:
            return _manifest_of(archive)
    except zipfile.BadZipFile as err:
        raise ArchiveError("This is not a saved workspace (not a zip file).") from err


def _manifest_of(archive: zipfile.ZipFile) -> dict:
    try:
        info = archive.getinfo(MANIFEST)
    except KeyError as err:
        raise ArchiveError("This zip file is not a saved workspace (it has no workspace description).") from err
    try:
        # Read no more than a description can hold, whatever the file claims
        with archive.open(info) as handle:
            raw = handle.read(MAX_MANIFEST_BYTES + 1)
        if len(raw) > MAX_MANIFEST_BYTES:
            raise ArchiveError("The workspace description in this file is too large.")
        data = json.loads(raw)
    except ArchiveError:
        raise
    except (ValueError, zipfile.BadZipFile, RuntimeError) as err:
        raise ArchiveError("The workspace description in this file cannot be read.") from err
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        raise ArchiveError("This zip file is not a saved workspace.")
    schema = data.get("schema", 0)
    if isinstance(schema, bool) or not isinstance(schema, int):
        raise ArchiveError("The workspace description in this file cannot be read.")
    if schema > SCHEMA:
        raise ArchiveError("This workspace was saved by a newer version of the app. Update the app to open it.")
    return data


def _safe_name(info: zipfile.ZipInfo) -> Optional[PurePosixPath]:
    """The member's path inside the new workspace, or None for a folder entry."""
    name = info.filename.replace("\\", "/")
    if name.endswith("/"):
        return None
    path = PurePosixPath(name)
    if path.is_absolute() or not path.parts or any(p in ("", ".", "..") for p in path.parts) \
            or ":" in path.parts[0]:
        raise ArchiveError(f"The file holds a path outside the workspace ({info.filename!r}).")
    mode = info.external_attr >> 16
    if mode and stat.S_ISLNK(mode):
        raise ArchiveError(f"The file holds a link ({info.filename!r}), which is not opened.")
    return path


def check(source: Union[str, os.PathLike, IO[bytes]], app: Optional[str] = None,
          allow_foreign: bool = False, max_bytes: int = MAX_BYTES, max_files: int = MAX_FILES) -> dict:
    """What ``unpack`` would open: the manifest with ``files`` and ``bytes``
    added. Raises ``ArchiveError`` (``ForeignWorkspace``) when it would refuse."""
    try:
        with zipfile.ZipFile(source) as archive:
            data = _manifest_of(archive)
            if app and not allow_foreign and data.get("app") != app:
                raise ForeignWorkspace(str(data.get("app") or ""), app)
            files, total = 0, 0
            for info in archive.infolist():
                if info.filename == MANIFEST or _safe_name(info) is None:
                    continue
                files += 1
                total += info.file_size
                if files > max_files:
                    raise ArchiveError(f"The workspace holds more than {max_files} files.")
                if total > max_bytes:
                    raise ArchiveError(
                        f"The workspace is larger than {max_bytes / 1024**3:.0f} GB when opened."
                    )
    except zipfile.BadZipFile as err:
        raise ArchiveError("This is not a saved workspace (not a zip file).") from err
    return {**data, "files": files, "bytes": total}


def unpack(source: Union[str, os.PathLike, IO[bytes]], target: Union[str, os.PathLike],
           app: Optional[str] = None, allow_foreign: bool = False,
           max_bytes: int = MAX_BYTES, max_files: int = MAX_FILES,
           keep_external: bool = True) -> dict:
    """Open a saved workspace as the new folder ``target`` (which must not
    exist). Returns what ``check`` returns.

    ``keep_external=False`` leaves out every ``external_files.txt``: those
    files name paths on the computer the workspace is opened on, which an
    online app must not let an uploaded file point at."""
    target = Path(target)
    if target.exists():
        raise ArchiveError(f"A workspace named {target.name!r} exists already.")
    info = check(source, app, allow_foreign, max_bytes, max_files)
    if hasattr(source, "seek"):
        source.seek(0)
    staging = target.with_name(f".{target.name}.opening-{uuid.uuid4().hex[:8]}")
    staging.mkdir(parents=True)
    try:
        written = 0
        with zipfile.ZipFile(source) as archive:
            for member in archive.infolist():
                path = _safe_name(member)
                if path is None or member.filename == MANIFEST:
                    continue
                if not keep_external and path.name == EXTERNAL:
                    info["external_dropped"] = info.get("external_dropped", 0) + 1
                    continue
                out = staging.joinpath(*path.parts)
                if staging.resolve() not in out.resolve().parents:
                    raise ArchiveError(f"The file holds a path outside the workspace ({member.filename!r}).")
                out.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(member) as src, open(out, "wb") as dst:
                    # Count what is written, not what the file claims
                    while True:
                        chunk = src.read(1024 * 1024)
                        if not chunk:
                            break
                        written += len(chunk)
                        if written > max_bytes:
                            raise ArchiveError("The workspace is larger than it says.")
                        dst.write(chunk)
        os.replace(staging, target)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return info


def free_name(root: Union[str, os.PathLike], wanted: str, safe: Optional[callable] = None) -> str:
    """A workspace name under ``root`` based on ``wanted`` that is not taken."""
    base = "".join(c if c.isalnum() or c in "-_" else "-" for c in wanted).strip("-_") or "workspace"
    base = base[:60]
    name, n = base, 2
    while Path(root, name).exists() or (safe is not None and not safe(name)):
        name = f"{base}-{n}"
        n += 1
    return name


def file_name(app: str, workspace: str) -> str:
    """The name a saved workspace is offered under."""
    stamp = datetime.now().strftime("%Y-%m-%d")
    clean = "".join(c if c.isalnum() or c in "-_" else "-" for c in f"{app}-{workspace}")
    return f"{clean}-{stamp}{SUFFIX}"


def stem(file_name_: str) -> str:
    """The workspace name a saved file suggests."""
    name = Path(file_name_).name
    for suffix in (SUFFIX, ".zip"):
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return Path(name).stem


__all__: Iterable[str] = (
    "ArchiveError", "ForeignWorkspace", "pack", "check", "unpack", "read_manifest",
    "members", "free_name", "file_name", "stem",
)
