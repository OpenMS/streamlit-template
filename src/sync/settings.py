"""What the app needs of the sync service without importing tornado.

The sidebar of every page reads the service's settings and the uploads
arriving in a workspace. Since Streamlit stopped loading tornado itself,
importing ``server`` for that cost every first page run tornado's import
(about 0.2 s), so both live here and ``server`` re-exports them.
"""

import json
import time
from pathlib import Path

UPLOAD_DIR = ".sync-uploads"

DEFAULTS = {
    "enabled": False,
    # Shown in the app only to sessions that unlocked developer mode
    # (src/common/developer.py); the service itself runs either way.
    "developer_only": False,
    "public_url": "",
    "token_ttl_hours": 24,
    "max_file_gb": 50,
    "max_workspace_gb": 200,
    "chunk_mb": 32,
    # Workflows the desktop app may run here: directory name -> "module:Class".
    "workflows": {},
}


def sync_settings(settings: dict) -> dict:
    """``workspace_sync`` from settings.json with defaults filled in."""
    return {**DEFAULTS, **(settings.get("workspace_sync") or {})}


def incoming(root: Path, workspace: str, active_within: float = 120) -> list[dict]:
    """The unfinished uploads into one workspace, for the online app to show.

    ``active`` marks an upload that received data within ``active_within``
    seconds; the others are paused until the desktop app continues them.
    """
    found = []
    now = time.time()
    for state_file in Path(root, UPLOAD_DIR).glob("*.json"):
        try:
            state = json.loads(state_file.read_text())
            part = state_file.with_suffix(".part").stat()
        except (OSError, ValueError):
            continue
        if state.get("workspace") != workspace or state.get("completed"):
            continue
        found.append({"path": state.get("path", ""), "length": state.get("length", 0),
                      "offset": part.st_size, "active": now - part.st_mtime < active_within})
    return sorted(found, key=lambda u: u["path"])
