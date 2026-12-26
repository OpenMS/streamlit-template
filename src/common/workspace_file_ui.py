"""Save a workspace as one file and open such a file as a new workspace.

The sidebar's **Workspace file** box. Saving packs everything a person made in
the workspace (input files, settings, runs and their processing reports,
views, annotations and notes) with ``src.workflow.workspace_archive``; opening
the file in the same app, on another computer or online, gives the same
setup, as a new workspace beside the others.
"""

import shutil
import tempfile
import uuid
from pathlib import Path

import streamlit as st

from src.workflow import workspace_archive as archive

_PACKED = "_workspace_file_packed"


def _app() -> tuple:
    settings = st.session_state.settings
    return settings.get("app-name", "app"), str(settings.get("version", ""))


def _discard_packed() -> None:
    """Remove the file saved earlier in this session (one at a time is kept)."""
    packed = st.session_state.pop(_PACKED, None)
    if packed and packed.get("path"):
        shutil.rmtree(Path(packed["path"]).parent, ignore_errors=True)


def _pack() -> None:
    _discard_packed()
    app, version = _app()
    workspace = Path(st.session_state.workspace)
    folder = Path(tempfile.mkdtemp(prefix="workspace-file-"))
    target = folder / archive.file_name(app, workspace.name)
    try:
        count = archive.pack(workspace, target, app, version)
    except OSError as err:
        shutil.rmtree(folder, ignore_errors=True)
        st.session_state[_PACKED] = {"error": str(err), "workspace": str(workspace)}
        return
    st.session_state[_PACKED] = {"path": str(target), "files": count, "workspace": str(workspace)}


def _forget_settings() -> None:
    """What switching workspaces in the sidebar does: the widgets of this
    workspace's settings must not carry their values into the opened one."""
    from src.common.common import load_params

    for key in load_params().keys():
        st.session_state.pop(key, None)


def _open(upload, allow_foreign: bool) -> None:
    from src.common.common import is_safe_workspace_name

    app, _ = _app()
    root = Path(st.session_state.workspace).parent
    if st.session_state.location == "online":
        name = str(uuid.uuid4())
    else:
        name = archive.free_name(root, archive.stem(upload.name), is_safe_workspace_name)
    try:
        info = archive.unpack(
            upload, root / name, app=app, allow_foreign=allow_foreign,
            # Online, a saved file must not point the app at paths of the server
            keep_external=st.session_state.location != "online",
        )
    except archive.ForeignWorkspace as err:
        st.session_state["_workspace_file_foreign"] = str(err)
        return
    except archive.ArchiveError as err:
        st.session_state["_workspace_file_error"] = str(err)
        return
    except OSError as err:
        st.session_state["_workspace_file_error"] = f"The workspace could not be opened: {err}"
        return
    _forget_settings()
    _discard_packed()
    st.session_state.workspace = root / name
    st.session_state["_workspace_file_opened"] = info.get("files", 0)
    st.query_params.workspace = name


def render_workspace_file_sidebar() -> None:
    """The sidebar box: save this workspace, or open a saved one."""
    with st.expander("**Workspace file**", icon=":material/save:"):
        st.caption(
            "Save everything in this workspace, with its runs, views, annotations "
            "and notes, as one file. Opening the file shows the same setup to anyone."
        )
        packed = st.session_state.get(_PACKED)
        if packed and packed.get("workspace") != str(st.session_state.workspace):
            packed = None
        if packed and packed.get("path") and Path(packed["path"]).exists():
            path = Path(packed["path"])
            with open(path, "rb") as handle:
                st.download_button(
                    f"Download ({path.stat().st_size / 1024**2:.1f} MB)",
                    handle, file_name=path.name, mime="application/zip",
                    icon=":material/download:", use_container_width=True,
                    key="workspace-file-download",
                )
            st.button(
                "Save again", icon=":material/refresh:", on_click=_pack,
                use_container_width=True, key="workspace-file-save-again",
                help="Saves the workspace as it is now, with what changed since.",
            )
        else:
            if packed and packed.get("error"):
                st.error(f"The workspace could not be saved: {packed['error']}")
            st.button(
                "Save workspace as file", icon=":material/save:",
                on_click=_pack, use_container_width=True, key="workspace-file-save",
            )

        upload = st.file_uploader(
            "Open a saved workspace", type=["zip"], key="workspace-file-upload",
            help="Opens as a new workspace; the one you are in stays as it is.",
        )
        opened = st.session_state.pop("_workspace_file_opened", None)
        if opened is not None:
            st.success(f"Opened the saved workspace ({opened} files).")
        error = st.session_state.pop("_workspace_file_error", None)
        if error:
            st.error(error)
        foreign = st.session_state.get("_workspace_file_foreign")
        if upload is not None:
            if foreign:
                st.warning(foreign)
                if st.button("Open it anyway", key="workspace-file-foreign"):
                    st.session_state.pop("_workspace_file_foreign", None)
                    _open(upload, allow_foreign=True)
                    st.rerun()
            elif st.button("Open as new workspace", icon=":material/folder_open:",
                           key="workspace-file-open", type="primary"):
                _open(upload, allow_foreign=False)
                st.rerun()
        elif foreign:
            st.session_state.pop("_workspace_file_foreign", None)
