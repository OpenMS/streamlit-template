"""The download badge: a small card at the bottom right of every page.

While an import of the workspace is running it shows how far the download
is and offers Cancel, so the user can go on working (pick the files, start a
run, look at other pages) while the files arrive. When the import ends, the
page runs again, so every file list shows the files as downloaded, and the
card says how it ended until it is closed.
"""
from __future__ import annotations

from pathlib import Path

import streamlit as st

# job and pending are imported only once a workspace has an import: they load
# the download code (requests, multiprocessing, tar and zip handling), which
# every page would otherwise pay for on its first load after a restart.

CONTAINER_KEY = "openms-import-badge"
# Imports this session saw running: their outcome is shown once they end.
SEEN_KEY = "_import-badge-seen"
REFRESH_SECONDS = 2
# Where an import keeps its status (pending.JOB_FOLDER), relative to the
# workspace. Checked before the import code is loaded.
STATUS_FILES = "*/link-import/status.json"


def _size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"  # pragma: no cover


def _label(workflow_dir: Path) -> str:
    return workflow_dir.name.replace("-", " ").capitalize()


def summary(status: dict) -> dict:
    """What the card shows of one import: counts, bytes, active file names."""
    total = int(status.get("total_items") or 0)
    done = int(status.get("done_items") or 0)
    return {
        "total": total,
        "done": min(done, total) if total else done,
        "bytes_done": int(status.get("bytes_done") or 0),
        "bytes_total": int(status.get("bytes_total") or 0),
        "active": [str(a) for a in (status.get("active") or {}).values()],
        "imported": len(status.get("imported") or []),
        "errors": len(status.get("errors") or []),
        "retrying": len(status.get("retrying") or {}),
        "state": status.get("state"),
    }


def import_badge(workspace) -> None:
    """Draw the badge for the imports of ``workspace`` (call once per page)."""
    if workspace is None:
        return
    seen = st.session_state.get(SEEN_KEY, {}).get(str(workspace))
    try:
        if not seen and not any(Path(workspace).glob(STATUS_FILES)):
            return  # no import in this workspace: nothing to show
    except OSError:
        return
    from . import pending

    try:
        running = pending.running_imports(workspace)
    except OSError:
        return
    # Kept per workspace, so another workspace never shows this one's imports.
    seen = st.session_state.setdefault(SEEN_KEY, {}).setdefault(str(workspace), [])
    for folder in running:
        if str(folder) not in seen:
            seen.append(str(folder))
    if not seen:
        return
    with st.container(key=CONTAINER_KEY):
        _badge(tuple(seen))


# The imports the badge last showed running, so each one's end reruns the
# page once.
LIVE_KEY = "_import-badge-live"


@st.fragment(run_every=REFRESH_SECONDS)
def _badge(folders: tuple) -> None:
    # One fragment draws both states, so the finished card replaces the
    # running one instead of being drawn below what the fragment left.
    from . import job, pending

    statuses = [(Path(f), job.read_status(pending.job_dir(f))) for f in folders]
    live = [(f, s) for f, s in statuses if job.is_running(s)]
    # Drawn into one slot: its content is replaced as a whole, also while a
    # page's own script is still running (the Run page polls), where elements
    # no longer drawn would otherwise stay until the script ends.
    ended = [f for f, s in statuses if not job.is_running(s)]
    slot = st.empty()
    was_live = set(st.session_state.get(LIVE_KEY) or ())
    now_live = {str(f) for f, _ in live}
    st.session_state[LIVE_KEY] = sorted(now_live)
    if was_live - now_live:
        # An import ended: run the page again, so file lists show its files
        # as there.
        st.rerun(scope="app")
    with slot.container():
        if live:
            _live(live)
        if ended:
            _outcome(ended)


def _live(statuses) -> None:
    from . import job, pending

    several = len(statuses) > 1
    for folder, status in statuses:
        info = summary(status)
        st.markdown(
            f"**⏳ Downloading {info['total']} file(s)**"
            + (f" · {_label(folder)}" if several else "")
        )
        fraction = (
            min(info["bytes_done"] / info["bytes_total"], 1.0) if info["bytes_total"] else 0.0
        )
        text = f"{info['done']} of {info['total']} done"
        if info["bytes_total"]:
            text += f" · {_size(info['bytes_done'])} of {_size(info['bytes_total'])}"
        st.progress(fraction, text=text)
        if info["active"]:
            st.caption("Now: " + ", ".join(info["active"][:2])
                       + (f" and {len(info['active']) - 2} more" if len(info["active"]) > 2 else ""))
        if info["retrying"]:
            st.caption(f"{info['retrying']} file(s) failed and will be tried again "
                       f"after the others (up to {job.MAX_ATTEMPTS} attempts).")
        st.caption("The files can be selected and a run started already; "
                   "the run waits for them as its first step.")
        if st.button("Cancel download", key=f"_import-badge-cancel-{folder.name}",
                     type="tertiary", icon=":material/close:"):
            job.request_cancel(pending.job_dir(folder))
            st.toast("Stopping the download...")


def _outcome(folders) -> None:
    from . import job, pending

    for folder in folders:
        info = summary(job.read_status(pending.job_dir(folder)))
        c1, c2 = st.columns([6, 1], vertical_alignment="top")
        if info["state"] == "cancelled":
            title = "Download cancelled"
        elif info["state"] == "failed" or (info["errors"] and not info["imported"]):
            title = "⚠️ Download failed"
        elif info["state"] == "running":  # stopped sending heartbeats
            title = "⚠️ Download stopped"
        else:
            title = "✓ Download finished"
        detail = f"{info['imported']} file(s) downloaded"
        if info["errors"]:
            detail += f", {info['errors']} failed"
        c1.markdown(f"**{title}**")
        c1.caption(detail + (f" · {_label(folder)}" if len(folders) > 1 else ""))
        if c2.button("", key=f"_import-badge-close-{folder.name}", type="tertiary",
                     icon=":material/close:", help="Close"):
            for seen in st.session_state.get(SEEN_KEY, {}).values():
                if str(folder) in seen:
                    seen.remove(str(folder))
            st.rerun()
