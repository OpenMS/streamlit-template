"""Tests for StreamlitUI.results_download_section (the workflow Download page)."""

import zipfile
from pathlib import Path

import pytest

from streamlit.testing.v1 import AppTest


def _script(workflow_dir: str, exclude: list, location: str = "online"):
    from pathlib import Path

    import streamlit as st

    from src.workflow.StreamlitUI import StreamlitUI

    st.session_state.location = location
    st.session_state.settings = {"app-name": "TestApp"}

    ui = StreamlitUI.__new__(StreamlitUI)
    ui.workflow_dir = Path(workflow_dir)
    ui.results_download_section(exclude=exclude)


def _run(workflow_dir: Path, exclude=None, location="online") -> AppTest:
    at = AppTest.from_function(
        _script, args=(str(workflow_dir), exclude or [], location)
    )
    return at.run(timeout=30)


def _populate(workflow_dir: Path) -> None:
    for rel in [
        "quant/proteins.csv",
        "quant/nested/peptides.csv",
        "ids/run1.idXML",
        "insight_cache/table/data.parquet",
        "summary.txt",
    ]:
        path = Path(workflow_dir, "results", rel)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(rel)


def test_no_results_shows_info(tmp_path):
    at = _run(tmp_path)
    assert not at.exception
    assert "No results yet" in at.info[0].value


@pytest.fixture(autouse=True)
def _editor_table(monkeypatch):
    """The template has no openms-insight: test the editable table it falls back to."""
    from src.common import file_picker

    monkeypatch.setattr(file_picker, "_insight_table", lambda: None)


def test_lists_files_and_honours_exclude(tmp_path):
    _populate(tmp_path)
    at = _run(tmp_path, exclude=["insight_cache"])
    assert not at.exception

    listed = at.dataframe[0].value
    assert sorted(zip(listed["Folder"], listed["File"])) == [
        (".", "summary.txt"),
        ("ids", "run1.idXML"),
        ("quant", "proteins.csv"),
        ("quant/nested", "peptides.csv"),
    ]
    assert "insight_cache" not in set(listed["Folder"])
    # Every file is ticked at first.
    assert listed["Download"].all()
    assert any("4 of 4 files ticked" in c.value for c in at.caption)


def _click(at, label):
    next(b for b in at.button if b.label == label).click().run()
    assert not at.exception
    return at


def test_type_button_ticks_only_that_type_and_zips_it(tmp_path):
    _populate(tmp_path)
    at = _run(tmp_path, exclude=["insight_cache"])
    _click(at, "Only .csv (2)")
    listed = at.dataframe[0].value
    assert sorted(listed[listed["Download"]]["File"]) == ["peptides.csv", "proteins.csv"]
    _click(at, "📦 Prepare ZIP of 2 files")

    with zipfile.ZipFile(tmp_path / "downloads" / "results.zip") as zf:
        assert sorted(zf.namelist()) == [
            "results/quant/nested/peptides.csv",
            "results/quant/proteins.csv",
        ]
    assert any("Download 2 of 4 files" in b.label for b in at.get("download_button"))


def test_none_disables_download_and_one_file_downloads_directly(tmp_path):
    _populate(tmp_path)
    at = _run(tmp_path, exclude=["insight_cache"])
    _click(at, "None")
    assert any("0 of 4 files ticked" in c.value for c in at.caption)
    assert next(b for b in at.button if b.label == "⬇️ Download").disabled
    _click(at, "Only .idXML (1)")
    labels = [b.label for b in at.get("download_button")]
    assert labels == ["⬇️ Download run1.idXML"]


def test_local_exports_every_listed_file_to_the_chosen_folder(tmp_path):
    workflow_dir = tmp_path / "my-workflow"
    _populate(workflow_dir)
    export_dir = tmp_path / "Documents" / "TestApp"
    at = _run(workflow_dir, exclude=["insight_cache"], location="local")
    assert not at.exception
    # One folder field and one Export button replace the download widgets.
    assert not at.get("download_button")
    at.text_input[0].set_value(str(export_dir)).run()
    next(b for b in at.button if "Export all 4 files" in b.label).click().run()
    assert not at.exception

    exported = export_dir / "my-workflow-results"
    assert sorted(
        p.relative_to(exported).as_posix() for p in exported.rglob("*") if p.is_file()
    ) == ["ids/run1.idXML", "quant/nested/peptides.csv", "quant/proteins.csv", "summary.txt"]
    assert "Exported 4 files" in at.success[0].value


def test_local_export_folder_defaults_to_documents_app_name(tmp_path):
    _populate(tmp_path)
    at = _run(tmp_path, location="local")
    assert at.text_input[0].value == str(Path.home() / "Documents" / "TestApp")
