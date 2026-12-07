"""A run's command lines as a shell script (``src/workflow/command_lines.py``).

run_topp() and run_python() record the commands they run; the script writes
them step by step, with the run's folders as variables (WORKSPACE, APP, DATA),
so the analysis runs again on another computer. The end-to-end test runs a
script made from a real run (a fake TOPP tool on PATH and a Python tool) in a
second workspace and checks it writes the same outputs.
"""
import json
import os
import shutil
import stat
import subprocess
import zipfile
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.append(PROJECT_ROOT)

mock_streamlit = MagicMock()
mock_streamlit.session_state = {}

_original_streamlit = sys.modules.get("streamlit")
_original_pyopenms = sys.modules.get("pyopenms")
sys.modules["streamlit"] = mock_streamlit
if _original_pyopenms is None:
    sys.modules["pyopenms"] = MagicMock()

from src.workflow.ParameterManager import ParameterManager
from src.workflow.CommandExecutor import CommandExecutor
from src.workflow.Logger import Logger
from src.workflow.command_lines import PARAMS_FILE, SCRIPT_NAME, run_script, script_lines
from src.workflow.progress import progress_path, read_progress
from src.workflow.RunManager import FINISHED, RunManager

if _original_streamlit is not None:
    sys.modules["streamlit"] = _original_streamlit
else:
    sys.modules.pop("streamlit", None)
if _original_pyopenms is None:
    sys.modules.pop("pyopenms", None)

for _key in list(sys.modules.keys()):
    if _key.startswith("src.workflow"):
        sys.modules.pop(_key, None)

# Copies -in to -out with a prefix taken from -prefix
FAKE_TOOL = """#!{python}
import sys
args = sys.argv[1:]
if "-write_ini" in args:
    sys.exit(0)
src, dst = args[args.index("-in") + 1], args[args.index("-out") + 1]
prefix = args[args.index("-prefix") + 1] if "-prefix" in args else ""
open(dst, "w").write(prefix + open(src).read())
"""

PY_TOOL = '''import json, sys
DEFAULTS = [
    {"key": "in", "value": [], "hide": True},
    {"key": "out", "value": [], "hide": True},
    {"key": "suffix", "value": "!"},
]
if __name__ == "__main__":
    params = json.load(open(sys.argv[1]))
    text = open(params["in"][0]).read()
    open(params["out"][0], "w").write(text.upper() + params["suffix"])
'''


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    """A workspace with one workflow, a fake TOPP tool on PATH and a Python tool in the app."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    tool = bin_dir / "FakeCopy"
    tool.write_text(FAKE_TOOL.format(python=sys.executable))
    tool.chmod(tool.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    app = tmp_path / "app"
    (app / "src" / "python-tools").mkdir(parents=True)
    (app / "src" / "python-tools" / "shout.py").write_text(PY_TOOL)
    (app / "settings.json").write_text(
        json.dumps({"online_deployment": False, "max_threads": {"local": 2, "online": 1}})
    )
    monkeypatch.chdir(app)
    ws = tmp_path / "workspace one"
    wf_dir = ws / "my-workflow"
    (wf_dir / "pids").mkdir(parents=True)
    pm = ParameterManager(wf_dir)
    pm.params_file.write_text(json.dumps({"max_threads": 2}))
    return tmp_path, app, ws, wf_dir, CommandExecutor(wf_dir, Logger(wf_dir), pm)


def _run(executor, ws, data):
    """Two files through FakeCopy (one in the workspace, one kept outside it), then the Python tool."""
    inputs = [ws / "my-workflow" / "input-files" / "mzML" / "a file.txt", data / "b.txt"]
    inputs[0].parent.mkdir(parents=True)
    inputs[0].write_text("alpha")
    inputs[1].write_text("beta's")
    out = ws / "my-workflow" / "results" / "copied"
    out.mkdir(parents=True)
    outs = [out / "a file.out", out / "b.out"]
    assert executor.run_topp("FakeCopy", {"in": [str(p) for p in inputs], "out": [str(p) for p in outs]},
                             custom_params={"prefix": "$x "})
    final = ws / "my-workflow" / "results" / "final.txt"
    assert executor.run_python("shout", {"in": [str(outs[0])], "out": [str(final)]})
    return outs + [final]


def test_run_topp_and_run_python_record_their_command_lines(workspace):
    _, _, ws, wf_dir, executor = workspace
    data = ws.parent / "data"
    data.mkdir()
    _run(executor, ws, data)
    steps = read_progress(wf_dir)["steps"]
    topp, python = steps[0]["provenance"], steps[1]["provenance"]
    assert len(topp["commands"]) == 2
    assert topp["commands"][0][0] == "FakeCopy"
    assert "-prefix" in topp["commands"][0]
    assert python["commands"][0][2] == PARAMS_FILE
    assert python["params_file"]["suffix"] == "!"
    assert python["params_file"]["in"] == [str(ws / "my-workflow" / "results" / "copied" / "a file.out")]


def test_the_script_names_the_folders_by_variables(workspace):
    _, app, ws, wf_dir, executor = workspace
    data = ws.parent / "data"
    data.mkdir()
    _run(executor, ws, data)
    script = run_script(wf_dir, title="A test run")
    assert script.startswith("#!/usr/bin/env bash\n# A test run\n")
    assert 'WORKSPACE="${WORKSPACE:-.}"' in script
    assert 'APP="${APP:-.}"' in script and 'DATA="${DATA:-.}"' in script
    # No path of this computer is left in it
    assert str(ws) not in script and str(app) not in script and str(data) not in script
    assert "\"$DATA\"/b.txt" in script
    assert "\"$WORKSPACE\"/'my-workflow/input-files/mzML/a file.txt'" in script
    assert "python3 \"$APP\"/src/python-tools/shout.py" in script
    assert "# Step 1: FakeCopy" in script and "# Step 2: shout.py" in script

    local = run_script(wf_dir, with_paths=True)
    assert "WORKSPACE=" not in local
    assert str(data / "b.txt") in local


def test_the_script_runs_the_analysis_again_elsewhere(workspace):
    """Run in a second workspace, the script writes what the run wrote."""
    tmp_path, app, ws, wf_dir, executor = workspace
    data = ws.parent / "data"
    data.mkdir()
    outputs = _run(executor, ws, data)
    expected = [p.read_text() for p in outputs]
    assert expected == ["$x alpha", "$x beta's", "$X ALPHA!"]
    script = Path(tmp_path, SCRIPT_NAME)
    script.write_text(run_script(wf_dir))

    other = tmp_path / "workspace two"
    shutil.copytree(ws / "my-workflow" / "input-files", other / "my-workflow" / "input-files")
    env = dict(os.environ, WORKSPACE=str(other), APP=str(app), DATA=str(data),
               PATH=f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}")
    done = subprocess.run(["bash", str(script)], env=env, capture_output=True, text=True, cwd=tmp_path)
    assert done.returncode == 0, done.stderr
    assert [Path(str(p).replace(str(ws), str(other))).read_text() for p in outputs] == expected


def test_a_run_without_command_lines_has_no_script(tmp_path):
    progress = {"steps": [{"tool": "Old", "provenance": {"kind": "topp", "program": "Old", "io": []}}]}
    assert script_lines(progress, tmp_path) == []
    assert run_script(tmp_path) == ""


def test_a_run_zip_holds_its_script(workspace):
    _, _, ws, wf_dir, executor = workspace
    data = ws.parent / "data"
    data.mkdir()
    _run(executor, ws, data)
    runs = RunManager(wf_dir)
    run_id = runs.new_run("First")
    target = progress_path(runs.run_dir(run_id))
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(progress_path(wf_dir), target)
    runs.finish(run_id, FINISHED)
    with zipfile.ZipFile(runs.zip(run_id)) as zf:
        assert SCRIPT_NAME in zf.namelist()
        assert '# Run "First" of my-workflow' in zf.read(SCRIPT_NAME).decode()


def test_paths_relative_to_the_app_become_variables(tmp_path):
    """The app passes paths relative to its own folder; they are named by the variables too."""
    app = tmp_path / "app"
    (app / "example-data").mkdir(parents=True)
    run = tmp_path / "workspaces-app" / "ws" / "wf" / "results"
    run.mkdir(parents=True)
    progress = {"steps": [{"tool": "FakeCopy", "provenance": {
        "kind": "topp", "program": "FakeCopy",
        "commands": [["FakeCopy", "-in", "example-data/a.fasta",
                      "-out", "../workspaces-app/ws/wf/results/b.fasta", "-enzyme", "Trypsin/P"]],
        "io": [{"inputs": ["example-data/a.fasta"], "outputs": ["../workspaces-app/ws/wf/results/b.fasta"]}],
    }}]}
    lines = "\n".join(script_lines(progress, Path("../workspaces-app/ws"), app))
    assert '"$APP"/example-data/a.fasta' in lines
    assert '"$WORKSPACE"/wf/results/b.fasta' in lines
    assert 'mkdir -p "$WORKSPACE"/wf/results' in lines
    assert "Trypsin/P" in lines and "../" not in lines
    local = "\n".join(script_lines(progress, Path("../workspaces-app/ws"), app, with_paths=True))
    assert str(run / "b.fasta") in local


def test_a_relative_workspace_keeps_the_parameters_file_in_it(tmp_path):
    """The parameters file of a Python step is named by $WORKSPACE, also when the
    app passed the workspace relative to its folder."""
    app = tmp_path / "app"
    app.mkdir()
    (tmp_path / "workspaces-app" / "ws").mkdir(parents=True)
    progress = {"steps": [{"tool": "tool.py", "provenance": {
        "kind": "python", "program": "tool.py",
        "commands": [["python3", "src/python-tools/tool.py", PARAMS_FILE]],
        "params_file": {"in": ["../workspaces-app/ws/wf/a.mzML"]},
    }}]}
    lines = "\n".join(script_lines(progress, Path("../workspaces-app/ws"), app))
    assert 'cat > "$WORKSPACE"/.commands/step1-params.json <<JSON' in lines
    assert '"${WORKSPACE}/wf/a.mzML"' in lines
    assert "../" not in lines


def test_inputs_of_the_same_name_in_different_folders_stay_apart(tmp_path):
    progress = {"steps": [{"tool": "FakeCopy", "provenance": {
        "kind": "topp", "program": "FakeCopy",
        "commands": [["FakeCopy", "-in", "/data/A/s.mzML", "-out", str(tmp_path / "ws" / "a.mzML")],
                     ["FakeCopy", "-in", "/data/B/s.mzML", "-out", str(tmp_path / "ws" / "b.mzML")]],
    }}]}
    lines = "\n".join(script_lines(progress, tmp_path / "ws", tmp_path / "app"))
    assert '"$DATA"/A/s.mzML' in lines and '"$DATA"/B/s.mzML' in lines


def test_the_script_goes_on_where_the_run_did_and_renames_converted_files(tmp_path):
    """A command that failed in the app's run (allow_failed, or a conversion tried
    again another way) does not stop the script, and a converted file is moved
    from its temporary name as the app moved it."""
    ws = tmp_path / "ws"
    part = str(ws / "wf" / "converted-mzML" / ".a-x" / "a.part.mzML")
    done = str(ws / "wf" / "converted-mzML" / "a.mzML")
    progress = {
        "steps": [{"tool": "FileConverter", "files": [{"status": "failed"}, {"status": "done"}],
                   "provenance": {
                       "kind": "topp", "program": "FileConverter",
                       "commands": [["FileConverter", "-in", "/data/b.raw", "-out", part + "x"],
                                    ["FileConverter", "-in", "/data/a.raw", "-out", part]],
                       "io": [{"inputs": ["/data/b.raw"], "outputs": [part + "x"]},
                              {"inputs": ["/data/a.raw"], "outputs": [part]}]}},
                  # the conversion tried again with the default reader
                  {"tool": "FileConverter", "files": [{"status": "done"}],
                   "provenance": {
                       "kind": "topp", "program": "FileConverter",
                       "commands": [["FileConverter", "-in", "/data/b.raw", "-out", part + "y"]],
                       "io": [{"inputs": ["/data/b.raw"], "outputs": [part + "y"]}]}}],
        "aliases": {done: {"source": part, "note": ""},
                    str(ws / "c.mzML"): {"source": "/data/c.mzML", "note": "converted to mzML in an earlier run"}},
    }
    lines = script_lines(progress, ws, tmp_path / "app")
    text = "\n".join(lines)
    assert "failed here in the app" in text and "going on" in text
    assert text.count("|| echo") == 1
    assert ('mv -f "$WORKSPACE"/wf/converted-mzML/.a-x/a.part.mzML "$WORKSPACE"/wf/converted-mzML/a.mzML'
            in text)
    assert "c.mzML" not in text


def _picker_step(statuses, allow_failed=False):
    names = "ab"[:len(statuses)]
    step = {"tool": "PeakPickerHiRes", "files": [{"status": st} for st in statuses],
            "provenance": {"kind": "topp", "program": "PeakPickerHiRes",
                           "commands": [["PeakPickerHiRes", "-in", f"/data/{n}.mzML", "-out", f"/data/out/{n}.mzML"]
                                        for n in names],
                           "io": [{"inputs": [f"/data/{n}.mzML"], "outputs": [f"/data/out/{n}.mzML"]}
                                  for n in names]}}
    if allow_failed:
        step["allow_failed"] = True
    return step


@pytest.mark.parametrize("statuses, allow_failed, goes_on", [
    (["failed"], False, False),               # a required command: the run stopped
    (["failed", "done"], True, True),         # left out, the run went on
    (["failed", "failed"], True, False),      # every file failed: run_topp() failed
])
def test_a_command_the_run_stopped_at_stops_the_script(tmp_path, statuses, allow_failed, goes_on):
    """Only a failure the run went on after is let through; the script ends as
    the run did when the same commands fail again."""
    progress = {"steps": [_picker_step(statuses, allow_failed)]}
    text = "\n".join(script_lines(progress, tmp_path / "ws", tmp_path / "app"))
    assert ("|| echo" in text) == goes_on
    if shutil.which("bash") is None:
        return
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    tool = bin_dir / "PeakPickerHiRes"
    # fails on a.mzML, as in the run; succeeds on the others
    tool.write_text('#!/bin/sh\ncase "$2" in */a.mzML) exit 1;; esac\n'
                    'case "$2" in */b.mzML) [ "$(cat "$0.fail_b" 2>/dev/null)" = 1 ] && exit 1;; esac\nexit 0\n')
    tool.chmod(tool.stat().st_mode | stat.S_IEXEC)
    if statuses.count("failed") == 2:
        Path(str(tool) + ".fail_b").write_text("1")
    (tmp_path / "data").mkdir()
    script = tmp_path / "commands.sh"
    script.write_text(text + "\n")
    env = dict(os.environ, PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}", DATA=str(tmp_path / "data"))
    result = subprocess.run(["bash", str(script)], env=env, capture_output=True, text=True, check=False)
    assert (result.returncode == 0) == goes_on, result.stderr


def test_inputs_on_several_drives_keep_their_whole_paths():
    """Without a folder holding every input (two Windows drives), each input keeps
    its whole path below DATA, so files of the same name stay apart, in command
    lines and in a Python tool's parameters."""
    from src.workflow.command_lines import _Paths
    paths = _Paths(Path("/ws"), Path("/app"), False)
    paths.find_data_root(["C:\\data\\A\\s.mzML", "D:\\data\\B\\s.mzML"])
    assert paths.data_root is None
    assert paths.shell("C:\\data\\A\\s.mzML") == '"$DATA"/C/data/A/s.mzML'
    assert paths.shell("D:\\data\\B\\s.mzML") == '"$DATA"/D/data/B/s.mzML'
    progress = {"steps": [{"tool": "tool", "files": [{"status": "done"}], "provenance": {
        "kind": "python", "program": "tool",
        "commands": [["python", "tool.py", "{params-file}", "C:\\data\\A\\s.mzML"]],
        "params_file": {"in": ["C:\\data\\A\\s.mzML", "D:\\data\\B\\s.mzML"]}}}]}
    text = "\n".join(script_lines(progress, Path("/ws"), Path("/app")))
    assert '"$DATA"/C/data/A/s.mzML' in text
    assert "${DATA}/C/data/A/s.mzML" in text and "${DATA}/D/data/B/s.mzML" in text
