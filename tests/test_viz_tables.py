"""Tables built only when their cache is missing, and the picked row read from the cache."""
import os

import pandas as pd
import pytest

pl = pytest.importorskip("polars")
pytest.importorskip("openms_insight")

from src.viz import tables


def test_source_key_follows_files_and_settings(tmp_path):
    path = tmp_path / "a.idXML"
    path.write_text("one")
    key = tables.source_key([path], "x")
    assert key == tables.source_key([path], "x")
    assert key != tables.source_key([path], "y")
    path.write_text("one more")
    os.utime(path, ns=(1, 1))
    assert key != tables.source_key([path], "x")
    assert tables.source_key([tmp_path / "missing"]) == tables.source_key([tmp_path / "missing"])


def test_table_frame_makes_safe_fields_and_number_columns():
    df = pd.DataFrame({"a.b": [1.5, 2.5], "name": ["x", None], "row": [7, 8]})
    data, definitions = tables.table_frame(df, {"name": {"visible": False}})
    assert data.columns == ["row", "a_b", "name", "row_"]
    assert data["row"].to_list() == [0, 1]
    by_field = {d["field"]: d for d in definitions}
    assert by_field["a_b"]["title"] == "a.b" and by_field["a_b"]["sorter"] == "number"
    assert by_field["name"]["visible"] is False and "sorter" not in by_field["name"]
    assert by_field["row_"]["title"] == "row"
    # polars in, the same out
    assert tables.table_frame(pl.from_pandas(df))[0].columns == data.columns


def test_cached_table_builds_once_and_replaces_earlier_results(tmp_path):
    calls = []

    def frame():
        calls.append(1)
        return pd.DataFrame({"psm": ["r:1", "r:2"], "score": [0.1, 0.2]})

    first = tables.cached_table("psms", cache_path=tmp_path, source="s1", frame=frame, title="PSMs")
    again = tables.cached_table("psms", cache_path=tmp_path, source="s1", frame=frame, title="PSMs")
    assert len(calls) == 1 and first._cache_id == again._cache_id
    shown = tables.cached_table(
        "psms", cache_path=tmp_path, source="s1", frame=frame, title="PSMs", display={"collapse_columns": False}
    )
    assert len(calls) == 1 and shown._collapse_columns is False
    # A new result (or setting) builds a new cache and removes the old one
    tables.cached_table("psms", cache_path=tmp_path, source="s2", frame=frame, title="PSMs")
    assert len(calls) == 2
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith("psms-")] != [first._cache_id]
    assert not (tmp_path / first._cache_id).exists()
    # Another table's caches stay
    tables.cached_table("psms_other", cache_path=tmp_path, source="s1", frame=frame)
    tables.cached_table("psms", cache_path=tmp_path, source="s3", frame=frame)
    assert any(p.name.startswith("psms_other-") for p in tmp_path.iterdir())


def test_selected_rows_reads_the_cache_or_falls_back(tmp_path):
    frame = lambda: pd.DataFrame({"psm": ["r:1", "r:2"], "score": [0.1, 0.2]})  # noqa: E731
    table = tables.cached_table(
        "psms", cache_path=tmp_path, source="s", frame=frame, interactivity={"psm": "psm"}
    )
    fallback = lambda: frame().query("psm == 'r:2'")  # noqa: E731
    rows = tables.selected_rows(table, {"psm": "r:2"}, "psm", fallback=fallback)
    assert rows["psm"].to_list() == ["r:2"] and rows["score"].to_list() == pytest.approx([0.2])

    class Old:  # an openms-insight without Table.selected_rows
        pass

    assert tables.selected_rows(Old(), {"psm": "r:2"}) is None
    assert tables.selected_rows(Old(), {}, fallback=fallback)["psm"].to_list() == ["r:2"]
