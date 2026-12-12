"""The command lines of a run as a shell script, to run it again elsewhere.

Every ``run_topp()`` and ``run_python()`` call records its command lines in the
run's ``progress.json`` (``provenance.commands``; a Python tool also its
parameters file, ``provenance.params_file``, since the file itself is
temporary). ``run_script`` writes them, step by step, as a bash script:

* ``with_paths=False`` (the default) names folders by variables set at the top:
  ``WORKSPACE`` for paths inside the workspace the run wrote into, ``APP`` for
  the app's own files (its Python tools, example data) and ``DATA`` for input
  files kept elsewhere (a referenced folder, mounted data), so the script runs
  on another computer once those three are set;
* ``with_paths=True`` writes every path as an absolute path of the computer
  the run was made on, to run the commands again there.

The app ran the commands of one step side by side; the script runs them one
after the other. Streamlit-free.
"""

from __future__ import annotations

import json
import ntpath
import os
import shlex
import sys
from pathlib import Path
from typing import Iterable, List, Optional

from .processing_report import run_progress

# Stands for the parameters file of a Python tool in its recorded command line
PARAMS_FILE = "{params-file}"

SCRIPT_NAME = "commands.sh"

VARIABLES = (
    ("WORKSPACE", "the workspace folder the run wrote into"),
    ("APP", "the app's folder (its Python tools and example data)"),
    ("DATA", "the folder holding the input files kept outside the workspace"),
)


def _is_path(value: str) -> bool:
    return os.path.isabs(value) or (len(value) > 2 and value[1] == ":" and value[2] in "/\\")


def _within(path: str, folder: Optional[Path]) -> Optional[str]:
    """``path`` relative to ``folder`` (with forward slashes), None when outside it."""
    if folder is None:
        return None
    try:
        rel = os.path.relpath(path, folder)
    except ValueError:  # another drive on Windows
        return None
    if rel == os.curdir:
        return ""
    if rel.startswith(os.pardir) or os.path.isabs(rel):
        return None
    return rel.replace(os.sep, "/")


class _Paths:
    """Writes a path as the script names it."""

    def __init__(self, workspace: Path, app_dir: Optional[Path], with_paths: bool) -> None:
        self.base = Path(app_dir) if app_dir else Path.cwd()
        self.workspace = Path(os.path.normpath(self.base / workspace))
        self.app_dir = Path(os.path.normpath(self.base)) if app_dir else None
        self.with_paths = with_paths
        self.used: set = set()
        # The folder DATA stands for: the deepest one holding every input kept
        # elsewhere (``find_data_root``), so files of the same name in
        # different folders stay apart
        self.data_root: Optional[str] = None

    def outside(self, value) -> Optional[str]:
        """``value`` as an absolute path when it lies outside the workspace and the app."""
        path = self.absolute(value)
        if path is None:
            return None
        if any(_within(path, f) is not None for f in (self.workspace, self.app_dir)):
            return None
        return path

    def find_data_root(self, values: Iterable) -> None:
        outside = [p for p in (self.outside(v) for v in values) if p]
        if not outside or len({ntpath.splitdrive(p)[0].upper() for p in outside}) > 1:
            return  # none, or on several drives: each keeps its whole path (``split``)
        try:
            self.data_root = os.path.commonpath(sorted({os.path.dirname(p) for p in outside})) or None
        except ValueError:
            self.data_root = None

    def absolute(self, value) -> Optional[str]:
        """``value`` as an absolute path when it is one; None when it is not a path.

        The app runs its tools from its own folder and often passes paths
        relative to it (``../workspaces-<app>/...``, ``example-data/...``): a
        relative word with a folder part whose folder exists there counts too."""
        if not isinstance(value, str) or not value or value.startswith("-"):
            return None
        if _is_path(value):
            return value
        if "/" not in value and os.sep not in value:
            return None
        candidate = os.path.normpath(self.base / value)
        if os.path.isdir(os.path.dirname(candidate)) or _within(candidate, self.workspace) is not None:
            return candidate  # (a folder in the workspace may be gone since: a temporary one)
        return None

    def split(self, path: str) -> tuple:
        """(variable, path below it); variable None keeps the path as it is."""
        path = self.absolute(path) or path
        if self.with_paths:
            return None, path
        for variable, folder in (("WORKSPACE", self.workspace), ("APP", self.app_dir)):
            rel = _within(path, folder)
            if rel is not None:
                return variable, rel
        rel = _within(path, Path(self.data_root)) if self.data_root else None
        if rel is None:
            # No folder holds every input (several drives on Windows): the
            # whole path below DATA, its drive as a folder, so no two collide
            drive, rest = ntpath.splitdrive(path)
            rel = "/".join(p for p in [drive.rstrip(":")] + rest.replace("\\", "/").split("/") if p)
        return "DATA", rel

    def shell(self, value: str) -> str:
        """``value`` as one shell word."""
        if self.absolute(value) is None:
            return shlex.quote(value)
        variable, rel = self.split(value)
        if variable is None:
            return shlex.quote(rel)
        self.used.add(variable)
        return f'"${variable}"' + (f"/{shlex.quote(rel)}" if rel else "")


def _program(word: str, kind: str, index: int) -> Optional[str]:
    """The program of a command line: the TOPP tool by its name (found on PATH),
    Python as ``python3``; None keeps the word."""
    if index == 0 and kind == "topp":
        return shlex.quote(Path(word.replace("\\", "/")).name)
    if index == 0 and kind == "python" and Path(word).resolve() == Path(sys.executable).resolve():
        return "python3"
    if index == 0 and kind == "python" and Path(word).name.lower().startswith("python"):
        return "python3"
    return None


def _heredoc_text(value, paths: _Paths) -> str:
    """The JSON of a Python tool's parameters for an unquoted here-document, its
    paths written through ``paths`` (so ``$WORKSPACE`` and the others expand)."""
    marks: List[tuple] = []

    def mark(item):
        if isinstance(item, dict):
            return {k: mark(v) for k, v in item.items()}
        if isinstance(item, list):
            return [mark(v) for v in item]
        if paths.absolute(item) is not None:
            marks.append(paths.split(item))
            return f"@@PATH{len(marks) - 1}@@"
        return item

    def escape(text: str) -> str:
        return text.replace("\\", "\\\\").replace("$", "\\$").replace("`", "\\`")

    text = escape(json.dumps(mark(value), indent=2))
    for i, (variable, rel) in enumerate(marks):
        rel_text = escape(json.dumps(rel)[1:-1])
        if variable is None:
            replacement = rel_text
        else:
            paths.used.add(variable)
            replacement = "${" + variable + "}" + (f"/{rel_text}" if rel_text else "")
        text = text.replace(f"@@PATH{i}@@", replacement)
    return text


def _output_folders(step: dict, paths: _Paths) -> List[str]:
    """``mkdir -p`` arguments for the folders the step writes into."""
    folders = []
    for entry in (step.get("provenance") or {}).get("io") or []:
        for output in entry.get("outputs") or []:
            output = paths.absolute(output)
            if output is None:
                continue
            parent = str(Path(output).parent)
            word = paths.shell(parent)
            if word not in folders:
                folders.append(word)
    return folders


def _values(item) -> Iterable:
    """Every string in a Python tool's parameters."""
    if isinstance(item, dict):
        for v in item.values():
            yield from _values(v)
    elif isinstance(item, list):
        for v in item:
            yield from _values(v)
    elif isinstance(item, str):
        yield item


def _moves(progress: Optional[dict]) -> dict:
    """Files the app renamed after a tool wrote them (``record_alias`` without a
    note: a converted mzML moved from its temporary name), by their first name."""
    return {a["source"]: path for path, a in ((progress or {}).get("aliases") or {}).items()
            if isinstance(a, dict) and a.get("source") and not a.get("note")}


def _went_on(steps: List[dict], number: int, index: int) -> bool:
    """Whether the app's run went on after command ``index`` of step ``number``
    failed: its step leaves failed files out (``allow_failed``), or a later
    step of the same tool tried its input again (a conversion with another
    reader). A failed command the run stopped at stops the script too."""
    step = steps[number]
    files = step.get("files") or []
    if step.get("allow_failed") and any(isinstance(f, dict) and f.get("status") == "done" for f in files):
        return True  # (with every file failed, run_topp() failed and the run stopped)
    io = (step.get("provenance") or {}).get("io") or []
    inputs = set((io[index] if index < len(io) and isinstance(io[index], dict) else {}).get("inputs") or [])
    if not inputs:
        return False
    for later in steps[number + 1:]:
        if later.get("tool") != step.get("tool"):
            continue
        for entry in (later.get("provenance") or {}).get("io") or []:
            if isinstance(entry, dict) and inputs & set(entry.get("inputs") or []):
                return True
    return False


def script_lines(progress: Optional[dict], workspace: Path, app_dir: Optional[Path] = None,
                 with_paths: bool = False, title: str = "") -> List[str]:
    """The lines of the script for the steps in ``progress`` (see the module).

    Empty when the run recorded no command lines (a run made before they were
    kept, or one that ran no tool)."""
    paths = _Paths(workspace, app_dir, with_paths)
    body: List[str] = []
    steps = [s for s in (progress or {}).get("steps") or []
             if (s.get("provenance") or {}).get("commands") and s.get("kind") != "download"]
    paths.find_data_root(
        # (the program, a command's first word, is left out: Python is named python3)
        [str(w) for s in steps for c in s["provenance"]["commands"] if isinstance(c, list) for w in c[1:]]
        + [v for s in steps for v in _values(s["provenance"].get("params_file"))]
    )
    moves = _moves(progress)
    for number, step in enumerate(steps, 1):
        provenance = step["provenance"]
        kind = provenance.get("kind", "")
        commands = [c for c in provenance["commands"] if isinstance(c, list) and c]
        ran = len(commands)
        note = f", {ran} commands the app ran side by side" if ran > 1 and step.get("parallel", 1) > 1 else (
            f", {ran} commands" if ran > 1 else "")
        version = f" {provenance['version']}" if provenance.get("version") else ""
        body += ["", f"# Step {number}: {step.get('tool', provenance.get('program', ''))}{version}{note}"]
        folders = _output_folders(step, paths)
        if folders:
            body.append("mkdir -p " + " ".join(folders))
        files = step.get("files") or []
        io = provenance.get("io") or []
        for index, command in enumerate(commands):
            words = []
            for i, word in enumerate(command):
                word = str(word)
                if word == PARAMS_FILE:
                    params_path = str(Path(paths.workspace, ".commands", f"step{number}-params.json"))
                    params_word = paths.shell(params_path)
                    body += [f"mkdir -p {paths.shell(str(Path(params_path).parent))}",
                             f"cat > {params_word} <<JSON",
                             _heredoc_text(provenance.get("params_file") or {}, paths), "JSON"]
                    words.append(params_word)
                    continue
                words.append(_program(word, kind, i) or paths.shell(word))
            line = " \\\n    ".join(_wrap(words))
            failed = index < len(files) and isinstance(files[index], dict) and files[index].get("status") == "failed"
            if failed and _went_on(steps, number - 1, index):
                # The app's run went on without this file (or tried another
                # way), so the script does too
                line += " \\\n    || echo " + shlex.quote(
                    f"{step.get('tool', '')} failed here in the app's run too; going on") + " >&2"
            body.append(line)
            outputs = (io[index] if index < len(io) and isinstance(io[index], dict) else {}).get("outputs") or []
            for output in outputs:
                if not failed and output in moves:
                    target = moves[output]
                    body.append(f"mkdir -p {paths.shell(str(Path(paths.absolute(target) or target).parent))}"
                                f" && mv -f {paths.shell(output)} {paths.shell(target)}")
    if not body:
        return []
    head = ["#!/usr/bin/env bash", f"# {title}" if title else "# The command lines of a run",
            "# The app ran the commands of a step side by side; this script runs them one after the other."]
    if with_paths:
        head.append("# The paths are those of the computer the run was made on.")
    else:
        head.append("# Set the folders below before running it elsewhere; the TOPP tools must be on PATH.")
    head.append("set -euo pipefail")
    if not with_paths:
        for variable, what in VARIABLES:
            if variable in paths.used:
                head.append(f'{variable}="${{{variable}:-.}}"  # {what}')
    return head + body


def _wrap(words: List[str]) -> Iterable[str]:
    """Group a command's words for line breaks: an option with its values on one line."""
    line: List[str] = []
    for word in words:
        if line and word.startswith("-") and not word[1:2].isdigit():
            yield " ".join(line)
            line = []
        line.append(word)
    if line:
        yield " ".join(line)


def run_script(workflow_dir: Path, run_id: Optional[str] = None, with_paths: bool = False,
               app_dir: Optional[Path] = None, title: str = "") -> str:
    """The script of a run of ``workflow_dir`` (or of its last run); "" when it
    recorded no command lines. ``app_dir`` defaults to the working directory,
    the app's root."""
    progress, _ = run_progress(Path(workflow_dir), run_id)
    lines = script_lines(progress, Path(workflow_dir).parent, app_dir or Path.cwd(),
                         with_paths=with_paths, title=title)
    return "\n".join(lines) + "\n" if lines else ""
