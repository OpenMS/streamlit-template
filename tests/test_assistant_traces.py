"""What an AI assistant leaves behind: the reasons for a run and its settings
in the processing report (src/workflow/reasons.py), and its annotations and
notes (annotate, add_note) in the workspace."""

import json
from pathlib import Path

import pytest

from src.agent_access import describe
from src.agent_access.config import agent_settings
from src.agent_access.tools import ToolError, Tools
from src.workflow import annotations, reasons, start
from src.workflow.processing_report import build_report, to_markdown, to_pdf
from src.workflow.RunManager import RunManager

WF = "topp-workflow"
SETTINGS = {"app-name": "Test App", "version": "1.2.3", "online_deployment": False,
            "agent_access": {"enabled": True, "workflows": {WF: {"class": "src.Workflow:Workflow"}}}}


def test_reasons_follow_the_value_they_were_given_for():
    params = {"mode": "fast", "Tool": {"a": 1}}
    params = reasons.record(params, why="Check noise", settings={"Tool:1:a": "Higher is safer"})
    params = reasons.record(params, settings={"mode": "Quick look first", "empty": ""})
    assert set(params[reasons.REASONS_KEY]["settings"]) == {"Tool:a", "mode"}
    # Pending reasons belong to the next start, not to the report
    assert reasons.for_report(params) == ("", "", [])

    taken = reasons.take(params)
    assert reasons.REASONS_KEY not in params and taken["why"] == "Check noise"
    run_params = {**params, reasons.REASONS_KEY: taken}
    why, by, rows = reasons.for_report(run_params, {"mode": "Mode"})
    assert (why, by) == ("Check noise", "assistant")
    assert sorted(rows) == [["Mode", "fast", "Quick look first"], ["Tool:a", "1", "Higher is safer"]]
    # Changed afterwards by the person: no longer the assistant's reason
    run_params["Tool"] = {"a": 2}
    assert [r[0] for r in reasons.for_report(run_params, {"mode": "Mode"})[2]] == ["Mode"]
    assert reasons.take({reasons.REASONS_KEY: taken}) is None


def _workspace(tmp_path) -> Path:
    ws = Path(tmp_path, "ws")
    wf = Path(ws, WF)
    Path(wf, "input-files", "mzML-files").mkdir(parents=True)
    Path(wf, "input-files", "mzML-files", "a.mzML").write_text("<mzML/>")
    describe.write_params(wf, {"mzML-files": [], "FeatureFinderMetabo": {}})
    return ws


@pytest.mark.parametrize("multi_run", [True, False])
def test_a_start_takes_the_reasons_into_its_run(tmp_path, monkeypatch, multi_run):
    monkeypatch.setattr(start, "launch_local", lambda *a, **k: None)
    ws = _workspace(tmp_path)
    wf = Path(ws, WF)
    params = reasons.record({"mzML-files": ["a.mzML"], "FeatureFinderMetabo": {"noise": 500}},
                            why="Fewer, cleaner features", settings={"FeatureFinderMetabo:noise": "Noisy runs"})
    describe.write_params(wf, params)
    from src.agent_access import runner
    runner.start(Path.cwd(), ws, WF, "src.Workflow:Workflow", describe.read_params(wf),
                 "By the assistant", online=False, multi_run=multi_run)
    stored = json.loads(Path(wf, "params.json").read_text())
    if multi_run:
        assert reasons.REASONS_KEY not in stored
        (run_id,) = [r["id"] for r in RunManager(wf).list_runs()]
        run_params = RunManager(wf).params(run_id)
    else:
        run_params = stored
    assert not run_params[reasons.REASONS_KEY].get("pending")
    why, _, rows = reasons.for_report(run_params)
    assert why == "Fewer, cleaner features"
    assert rows == [["FeatureFinderMetabo:noise", "500", "Noisy runs"]]


def test_the_report_names_the_reasons():
    progress = {"steps": [{
        "tool": "FeatureFinderMetabo", "files": [{"label": "a.mzML", "status": "done"}],
        "provenance": {"kind": "topp", "program": "FeatureFinderMetabo", "version": "3.6.0",
                       "params": {"noise": 500}, "io": [{"inputs": ["a.mzML"], "outputs": ["a.featureXML"]}]}}]}
    params = {"FeatureFinderMetabo": {"noise": 500}, reasons.REASONS_KEY: {
        "why": "Fewer, cleaner features", "by": "assistant",
        "settings": {"FeatureFinderMetabo:noise": {"value": 500, "why": "Noisy runs"}}}}
    report = build_report(progress, params=params)
    md = to_markdown(report)
    assert "Why (the AI assistant) | Fewer, cleaner features" in md
    assert "Settings the AI assistant chose" in md
    assert "FeatureFinderMetabo:noise | 500 | Noisy runs" in md
    assert to_pdf(report)[:4] == b"%PDF"


def test_tools_pass_reasons_on(tmp_path):
    ws = _workspace(tmp_path)
    tools = Tools(Path.cwd(), ws, agent_settings(SETTINGS))
    params = describe.read_params(Path(ws, WF))
    describe.write_params(Path(ws, WF), {**params, "cutoff": 1})
    tools.call("update_settings", {"workflow": WF, "settings": {"cutoff": 2},
                                   "setting_reasons": {"cutoff": "Noisy runs"}})
    stored = describe.read_params(Path(ws, WF))[reasons.REASONS_KEY]
    assert stored["pending"] and stored["settings"]["cutoff"]["why"] == "Noisy runs"
    with pytest.raises(ToolError, match="is an input"):
        tools.call("update_settings", {"workflow": WF, "settings": {"mzML-files": []}})
    with pytest.raises(ToolError):
        tools.call("update_settings", {"workflow": WF, "settings": {}, "setting_reasons": ["x"]})


def test_annotations_and_notes(tmp_path):
    ws = _workspace(tmp_path)
    tools = Tools(Path.cwd(), ws, agent_settings(SETTINGS))
    if annotations.supported():
        done = tools.call("annotate", {"scope": ["run-1", "spectrum"], "key": "all", "add": [
            {"kind": "label", "x": 500.2, "y": 1e5, "text": "Base peak"},
            {"kind": "vline"}]})
        assert len(done["added"]) == 1 and "not kept" in done["note"]
        listed = tools.call("list_annotations", {})
        assert listed["count"] == 1 and listed["annotations"][0]["author"] == "assistant"
        assert listed["annotations"][0]["scope"] == ["run-1", "spectrum"]
        gone = tools.call("annotate", {"scope": ["run-1", "spectrum"], "key": "all",
                                       "remove": [done["added"][0]]})
        assert gone["items"] == []
    else:
        with pytest.raises(ToolError, match="cannot be annotated"):
            tools.call("annotate", {"scope": ["run-1"], "key": "all", "add": [{"kind": "view", "text": "x"}]})

    note = tools.call("add_note", {"file": f"{WF}/input-files/mzML-files/a.mzML", "text": "Blank run"})
    assert note["note"]["text"] == "Blank run"
    assert list(tools.call("list_notes", {})["notes"].values())[0][0]["author"] == "assistant"
    tools.call("add_note", {"file": f"{WF}/input-files/mzML-files/a.mzML", "remove": note["note"]["id"]})
    assert tools.call("list_notes", {})["notes"] == {}
    for bad in ({"file": "../outside.txt", "text": "x"}, {"file": "missing.mzML", "text": "x"},
                {"text": "x"}, {"file": f"{WF}/input-files/mzML-files/a.mzML", "dataset": "d", "text": "x"}):
        with pytest.raises(ToolError):
            tools.call("add_note", bad)
