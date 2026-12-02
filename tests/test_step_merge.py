"""
The run summary lists a tool once, however often the workflow called it.

A workflow that converts its .raw files one FileConverter call at a time had
96 'FileConverter: 0:53' entries on the Run page of a 96 file run. Consecutive
calls of one tool now read as one entry with the file count and the time from
the first call's start to the last call's end.
"""
import os
import sys

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.append(PROJECT_ROOT)


def _step(tool, start, end, files=1):
    return {
        "tool": tool,
        "started": start,
        "ended": end,
        "files": [{"name": f"{tool}{start}-{i}", "status": "done", "started": start, "ended": end} for i in range(files)],
    }


def test_consecutive_calls_of_one_tool_read_as_one():
    from src.workflow.StreamlitUI import StreamlitUI

    steps = [_step("FileConverter", 60 * i, 60 * i + 53) for i in range(96)]
    steps += [_step("DecoyDatabase", 6000, 6005), _step("ProSE", 6005, 8357, files=96)]
    merged = StreamlitUI._merged_steps(steps)
    assert [s["tool"] for s in merged] == ["FileConverter", "DecoyDatabase", "ProSE"]
    summary = " · ".join(StreamlitUI._step_summary(s) for s in merged)
    assert summary.startswith("FileConverter: 96 files in 1:35:53 · DecoyDatabase: 0:05 · ProSE: 96 files in")
    # The progress file itself is left as it was
    assert len(steps[0]["files"]) == 1


def test_a_tool_called_again_later_stays_apart():
    from src.workflow.StreamlitUI import StreamlitUI

    steps = [_step("A", 0, 1), _step("B", 1, 2), _step("A", 2, 3)]
    assert [s["tool"] for s in StreamlitUI._merged_steps(steps)] == ["A", "B", "A"]


def test_a_running_call_keeps_the_merged_step_running():
    from src.workflow.StreamlitUI import StreamlitUI

    (merged,) = StreamlitUI._merged_steps([_step("A", 0, 1), _step("A", 1, None)])
    assert merged["ended"] is None and len(merged["files"]) == 2
