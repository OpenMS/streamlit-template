"""Notes on a file or a dataset, in a popover (📝) beside what they are about.

The notes are kept by ``src/workflow/annotations.py`` in the workspace, so a
shared or saved workspace carries them. An assistant writes the same notes
(``src/agent_access``), marked with its name.
"""

from __future__ import annotations

import hashlib
from datetime import datetime
from pathlib import Path
from typing import Optional

import streamlit as st

from src.workflow import annotations


def _when(stamp: str) -> str:
    try:
        return datetime.fromisoformat(stamp).astimezone().strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError):
        return ""


def notes_button(key: str, label: str, widget_key: str, workspace: Optional[Path] = None,
                 help_text: str = "Notes") -> None:
    """A 📝 popover with the notes kept under ``key`` (``annotations.file_key``
    or ``annotations.dataset_key``), a field to add one and a button per note to
    remove it. ``label`` names what the notes are about. The widgets' keys
    carry ``key`` too, so a draft stays with what it was written about when the
    popover shows another file or dataset."""
    workspace = workspace or st.session_state.get("workspace")
    if workspace is None:
        return
    kept = annotations.notes(workspace, key)
    widget_key = f"{widget_key}_{hashlib.sha256(key.encode('utf-8')).hexdigest()[:10]}"
    icon = ":material/sticky_note_2:" if kept else ":material/note_add:"
    title = f"{len(kept)}" if kept else ""
    with st.popover(title, icon=icon, help=f"{help_text}: {label}"):
        st.markdown(f"**Notes on {label}**")
        if not kept:
            st.caption("No notes yet. A note is kept with the workspace, so whoever opens it sees it too.")
        for note in kept:
            with st.container(border=True):
                who = note.get("author") or "user"
                st.caption(f"{who} · {_when(note.get('updated') or note.get('created'))}")
                st.markdown(note.get("text", ""))
                st.button("Remove", key=f"{widget_key}_rm_{note['id']}", icon=":material/delete:",
                          type="tertiary", on_click=annotations.remove_note,
                          args=(workspace, key, note["id"]))
        field = f"{widget_key}_new"

        def _add() -> None:
            text = st.session_state.get(field, "")
            if annotations.add_note(workspace, key, text):
                st.session_state[field] = ""

        st.text_area("New note", key=field, max_chars=annotations.MAX_TEXT, height=90,
                     placeholder="What is worth knowing about it?")
        st.button("Add note", key=f"{widget_key}_add", icon=":material/add:", on_click=_add)


def dataset_notes_button(dataset: str, label: str, widget_key: str) -> None:
    """``notes_button`` for a dataset a Viewer shows."""
    notes_button(annotations.dataset_key(dataset), label, widget_key, help_text="Notes on this dataset")


def file_notes_button(path: Path, widget_key: str) -> None:
    """``notes_button`` for a file in the workspace."""
    workspace = st.session_state.get("workspace")
    if workspace is None:
        return
    notes_button(annotations.file_key(workspace, path), Path(path).name, widget_key,
                 help_text="Notes on this file")
