"""Saving a workspace as one file and opening it again."""
import io
import json
import os
import stat
import zipfile
from pathlib import Path

import pytest

from src.workflow import workspace_archive as wa


def _workspace(tmp_path):
    ws = tmp_path / "ws"
    (ws / "wf" / "runs" / "r1" / "results").mkdir(parents=True)
    (ws / "wf" / "params.json").write_text('{"a": 1}')
    (ws / "wf" / "runs" / "r1" / "results" / "out.tsv").write_text("x\ty\n")
    (ws / "annotations" / "d1").mkdir(parents=True)
    (ws / "annotations" / "d1" / "LinePlot.json").write_text('{"items": []}')
    (ws / "wf" / "pids").mkdir()
    (ws / "wf" / "pids" / "123").write_text("")
    (ws / ".sync.json").write_text("{}")
    (ws / "big.part").write_text("partial")
    return ws


def test_round_trip_keeps_what_the_user_made(tmp_path):
    ws = _workspace(tmp_path)
    target = tmp_path / "saved.zip"
    count = wa.pack(ws, target, "App", "1.0")
    assert count == 3
    opened = tmp_path / "root" / "copy"
    info = wa.unpack(target, opened, app="App")
    assert info["files"] == 3 and info["app"] == "App"
    assert (opened / "wf" / "params.json").read_text() == '{"a": 1}'
    assert (opened / "annotations" / "d1" / "LinePlot.json").exists()
    assert not (opened / "wf" / "pids").exists()
    assert not (opened / ".sync.json").exists()
    assert not (opened / "big.part").exists()
    assert not list((tmp_path / "root").glob(".copy.opening-*"))


def test_linked_demo_files_are_saved_as_content(tmp_path):
    demo = tmp_path / "demo.mzML"
    demo.write_text("spectra")
    ws = tmp_path / "ws"
    ws.mkdir()
    os.symlink(demo, ws / "demo.mzML")
    buf = io.BytesIO()
    wa.pack(ws, buf, "App")
    buf.seek(0)
    wa.unpack(buf, tmp_path / "out", app="App")
    out = tmp_path / "out" / "demo.mzML"
    assert out.read_text() == "spectra" and not out.is_symlink()


def test_other_apps_file_is_refused_unless_allowed(tmp_path):
    ws = _workspace(tmp_path)
    target = tmp_path / "saved.zip"
    wa.pack(ws, target, "Other")
    with pytest.raises(wa.ForeignWorkspace):
        wa.unpack(target, tmp_path / "a", app="App")
    assert not (tmp_path / "a").exists()
    wa.unpack(target, tmp_path / "b", app="App", allow_foreign=True)
    assert (tmp_path / "b" / "wf" / "params.json").exists()


def _zip(tmp_path, entries, manifest=True):
    path = tmp_path / "evil.zip"
    with zipfile.ZipFile(path, "w") as z:
        if manifest:
            z.writestr(wa.MANIFEST, json.dumps(wa.manifest("App")))
        for name, data in entries:
            if isinstance(name, zipfile.ZipInfo):
                z.writestr(name, data)
            else:
                z.writestr(name, data)
    return path


@pytest.mark.parametrize("name", ["../escape.txt", "/abs.txt", "a/../../x", "C:/x.txt"])
def test_paths_outside_the_workspace_are_refused(tmp_path, name):
    path = _zip(tmp_path, [(name, "x")])
    with pytest.raises(wa.ArchiveError):
        wa.unpack(path, tmp_path / "out", app="App")
    assert not (tmp_path / "out").exists()
    assert not (tmp_path / "escape.txt").exists()


def test_links_are_refused(tmp_path):
    info = zipfile.ZipInfo("link")
    info.external_attr = (stat.S_IFLNK | 0o777) << 16
    path = _zip(tmp_path, [(info, "/etc/passwd")])
    with pytest.raises(wa.ArchiveError):
        wa.unpack(path, tmp_path / "out", app="App")


def test_plain_zip_and_limits(tmp_path):
    with pytest.raises(wa.ArchiveError):
        wa.check(_zip(tmp_path, [("a", "x")], manifest=False))
    with pytest.raises(wa.ArchiveError):
        wa.check(io.BytesIO(b"not a zip"))
    path = _zip(tmp_path, [("a", "x" * 100), ("b", "y")])
    with pytest.raises(wa.ArchiveError):
        wa.unpack(path, tmp_path / "o1", app="App", max_bytes=50)
    with pytest.raises(wa.ArchiveError):
        wa.unpack(path, tmp_path / "o2", app="App", max_files=1)


def test_newer_schema_and_existing_target(tmp_path):
    path = tmp_path / "new.zip"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(wa.MANIFEST, json.dumps({**wa.manifest("App"), "schema": wa.SCHEMA + 1}))
    with pytest.raises(wa.ArchiveError, match="newer"):
        wa.check(path)
    ws = _workspace(tmp_path)
    saved = tmp_path / "s.zip"
    wa.pack(ws, saved, "App")
    with pytest.raises(wa.ArchiveError):
        wa.unpack(saved, ws, app="App")


def test_names(tmp_path):
    (tmp_path / "my-run").mkdir()
    assert wa.free_name(tmp_path, "my run") == "my-run-2"
    assert wa.free_name(tmp_path, "../../x") == "x"
    name = wa.file_name("FLASHApp", "default")
    assert name.endswith(wa.SUFFIX) and name.startswith("FLASHApp-default-")
    assert wa.stem(name).startswith("FLASHApp-default")


def test_external_file_lists_can_be_left_out(tmp_path):
    ws = tmp_path / "ws"
    (ws / "wf" / "input-files" / "mzML").mkdir(parents=True)
    (ws / "wf" / "input-files" / "mzML" / "external_files.txt").write_text("/etc/hostname\n")
    (ws / "wf" / "params.json").write_text("{}")
    saved = tmp_path / "s.zip"
    wa.pack(ws, saved, "App")
    info = wa.unpack(saved, tmp_path / "online", app="App", keep_external=False)
    assert info["external_dropped"] == 1
    assert not (tmp_path / "online" / "wf" / "input-files" / "mzML" / "external_files.txt").exists()
    wa.unpack(saved, tmp_path / "local", app="App")
    assert (tmp_path / "local" / "wf" / "input-files" / "mzML" / "external_files.txt").exists()


@pytest.mark.parametrize("manifest", [
    "x" * (wa.MAX_MANIFEST_BYTES + 10),
    json.dumps({"app": "App", "schema": "1"}),
    json.dumps({"app": "App", "schema": True}),
])
def test_bad_manifests_are_refused(tmp_path, manifest):
    path = tmp_path / "bad.zip"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(wa.MANIFEST, manifest)
    with pytest.raises(wa.ArchiveError):
        wa.check(path)
