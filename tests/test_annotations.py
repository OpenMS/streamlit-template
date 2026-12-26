"""Annotations and notes kept in the workspace."""
import json

import pytest

from src.workflow import annotations as an


@pytest.fixture(params=["insight", "plain"])
def ws(request, tmp_path, monkeypatch):
    if request.param == "plain":
        monkeypatch.setattr(an, "_insight", lambda: None)
    elif not an.supported():
        pytest.skip("openms-insight without annotations")
    return tmp_path / "ws"


def test_store_round_trip(ws):
    store = an.store(ws)
    store.put(["d1", "LinePlot"], "default", {"kind": "label", "id": "a", "x": 1.0, "y": 2.0, "text": "peak"})
    doc = store.load(["d1", "LinePlot"], "default")
    assert [i["text"] for i in doc["items"]] == ["peak"]
    listed = an.view_annotations(ws, "d1")
    assert listed and listed[0]["text"] == "peak"
    assert an.view_annotations(ws, "other") == []
    assert store.remove(["d1", "LinePlot"], "default", "a")
    assert store.load(["d1", "LinePlot"], "default")["items"] == []


def test_file_and_dataset_notes(ws):
    raw = ws / "wf" / "input-files" / "mzML-files" / "a b.mzML"
    raw.parent.mkdir(parents=True)
    raw.write_text("x")
    an.add_file_note(ws, raw, "contaminated, rerun", author="Tom")
    an.add_file_note(ws, raw, "second")
    notes = an.file_notes(ws, raw)
    assert [n["text"] for n in notes] == ["contaminated, rerun", "second"]
    assert notes[0]["author"] == "Tom"
    assert an.all_file_notes(ws) == {an.file_key(ws, raw): notes}
    assert an.file_key(ws, raw) == "wf/input-files/mzML-files/a b.mzML"
    assert an.remove_note(ws, an.file_key(ws, raw), notes[1]["id"])
    assert len(an.file_notes(ws, raw)) == 1

    an.add_note(ws, an.dataset_key("run 1"), "best run")
    assert an.notes(ws, an.dataset_key("run 1"))[0]["text"] == "best run"
    # Notes on files are not annotations of a view
    assert an.view_annotations(ws) == []


def test_long_notes_are_cut(ws):
    an.add_note(ws, "datasets/x", "a" * (an.MAX_TEXT + 50))
    assert len(an.notes(ws, "datasets/x")[0]["text"]) <= an.MAX_TEXT


def test_cache_hook_removes_a_datasets_annotations(ws):
    cache = ws / "wf" / "cache"
    cache.mkdir(parents=True)
    an.store(ws).put(["d1", "Table"], "k", {"kind": "label", "id": "n", "text": "t", "x": 0, "y": 1})
    folder = an.cache_hook(cache, "d1")
    assert folder == an.folder(ws) / an.safe_part("d1")
    assert an.cache_hook(cache, None) is None
    assert an.cache_hook(cache, "unknown") is None
    an.remove_dataset(ws, "d1")
    assert not folder.exists()


def test_annotating_is_a_no_op_without_insight(tmp_path, monkeypatch):
    monkeypatch.setattr(an, "_insight", lambda: None)
    with an.annotating(tmp_path, ["d1"]):
        with an.annotating(None, "LinePlot"):
            pass
    assert not (tmp_path / "annotations").exists()


def test_file_manager_drops_annotations_with_results(tmp_path):
    from src.workflow.FileManager import FileManager
    wf = tmp_path / "ws" / "wf"
    wf.mkdir(parents=True)
    fm = FileManager(wf, cache_path=wf / "cache")
    fm.store_data("d1", "table", {"a": 1})
    an.store(tmp_path / "ws").put(["d1", "Table"], "k", {"kind": "label", "id": "n", "text": "t", "x": 0, "y": 1})
    fm.remove_results("d1")
    assert not (an.folder(tmp_path / "ws") / "d1").exists()
