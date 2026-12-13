"""Tests for src/common/file_picker.py (tick the files to download)."""

import zipfile
from pathlib import Path

from src.common.file_picker import download_label, file_type, format_size, zip_files


def test_file_type_keeps_compressed_extensions():
    assert file_type(Path("a/b.mzML")) == ".mzML"
    assert file_type(Path("b.mzML.gz")) == ".mzML.gz"
    assert file_type(Path("archive.zip")) == ".zip"
    assert file_type(Path("README")) == "(no extension)"


def test_format_size():
    assert format_size(512) == "512 B"
    assert format_size(2048) == "2.0 KB"


def test_download_label():
    assert download_label(4, 4) == "Download all 4 files"
    assert download_label(2, 4) == "Download 2 of 4 files"
    assert download_label(1, 4) == "Download 1 file"
    assert download_label(3, 4, "Export") == "Export 3 of 4 files"


def test_zip_files_writes_under_prefix(tmp_path):
    a = tmp_path / "a.tsv"
    a.write_text("a")
    target = zip_files([(a, Path("x/a.tsv"))], tmp_path / "out" / "r.zip", prefix="results")
    with zipfile.ZipFile(target) as zf:
        assert zf.namelist() == ["results/x/a.tsv"]
    assert not list((tmp_path / "out").glob(".*.part"))
