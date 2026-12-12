import time
import contextlib
import os
import subprocess
import threading
from pathlib import Path
from .Logger import Logger
from .ParameterManager import ParameterManager, bool_param_paths_from_param_xml_ini
from .settings_io import load_settings, detect_cpu_quota, resolve_thread_setting, local_thread_default
from .vendor_files import (
    THERMO_READER,
    thermo_default_reader,
    thermo_reader_available,
    vendor_format,
)
from .progress import RunProgress, read_progress, failure_context, OUTPUT_TAIL
from .processing_report import command_io, report_params
from collections import deque
import sys
import importlib.util
import json
import tempfile
import streamlit as st
from .process_state import pid_markers, prune_exited_marker, register_process_marker, signal_owned_process

class CommandExecutor:
    """
    Manages the execution of external shell commands such as OpenMS TOPP tools within a Streamlit application.

    This class provides a structured approach to executing shell commands, capturing
    their output, and handling errors. It is designed to facilitate running both single
    commands and batches of commands in parallel, leveraging Python's subprocess module
    for execution.
    """
    # Methods for running commands and logging
    def __init__(self, workflow_dir: Path, logger: Logger, parameter_manager: ParameterManager):
        self.pid_dir = Path(workflow_dir, "pids")
        self.logger = logger
        self.parameter_manager = parameter_manager
        # Memoised thread budget, resolved lazily by _get_max_threads().
        self._max_threads = None
        # Per-file progress of run_topp() calls, read by the Run page
        self.progress = RunProgress(Path(workflow_dir))

    def _get_max_threads(self) -> int:
        """
        Get max threads for current deployment mode.

        Settings are read from settings.json on disk, not from
        st.session_state: inside the RQ work horse there is no
        ScriptRunContext, so st.session_state is an empty mock, the online
        branch was unreachable and the hardcoded local default silently won
        instead of max_threads.online.

        In local mode the workspace params.json may override the configured
        value - that is what the "Threads" widget writes, and it is only
        rendered in local mode. Online the worker is shared and sized by its
        pod spec, so user supplied params.json is ignored.

        Online the container's own cgroup CPU quota wins over
        max_threads.online where one exists. The rq-worker runs at
        requests.cpu == limits.cpu, so its pod spec IS its allocation, and the
        memory-tier components size that per deployment - a 4 cpu worker and a
        20 cpu worker cannot both be described by one number in settings.json,
        and the number that was there described neither. max_threads.online
        remains the fallback for every deployment where no quota is readable:
        bare metal, docker-compose without a cpu limit, a dev box.

        ``"auto"`` (the template default for both keys; ``null`` and ``-1``
        mean the same) is every usable CPU but one, see
        settings_io.default_thread_count(). A number pins the budget.

        The trade-off, deliberately taken: an operator can no longer
        under-subscribe a container that declares more CPU than it wants used.
        For a Guaranteed pod that is the right call, because the declaration
        and the allocation are the same thing.

        The result is memoised for the lifetime of this executor: run_topp()
        consults it twice, once for its own thread split and once more inside
        run_multiple_commands(), and the two must agree.

        Returns:
            int: Maximum number of threads to use for parallel processing (minimum 1).
        """
        if self._max_threads is not None:
            return self._max_threads

        settings = load_settings()
        max_threads_config = settings.get("max_threads", {})

        if settings.get("online_deployment", False):
            quota = detect_cpu_quota()
            if quota is not None:
                value = quota
            else:
                value = resolve_thread_setting(max_threads_config.get("online", "auto"))
        else:
            default = local_thread_default(settings)
            params = self.parameter_manager.get_parameters_from_json()
            value = params.get("max_threads", default)

        try:
            value = int(value)
        except (TypeError, ValueError):
            # params.json is user supplied - the parameter import uploader
            # writes it verbatim - so a non numeric thread budget degrades to
            # serial execution instead of taking the whole run down.
            self.logger.log(f"Invalid max_threads value {value!r}, falling back to 1.", 1)
            value = 1

        self._max_threads = max(1, value)
        return self._max_threads

    def run_multiple_commands(
        self, commands: list[str], step: int = None
    ) -> bool:
        """
        Executes multiple shell commands concurrently in separate threads.

        This method leverages threading to run each command in parallel, improving
        efficiency for batch command execution. The number of concurrent commands
        is limited by the max_threads setting, which is distributed between
        parallel command execution and per-tool thread allocation.

        Args:
            commands (list[str]): A list where each element is a list representing
                                        a command and its arguments.
            step (int, optional): The progress step these commands belong to
                (from RunProgress.start_step()); command i is its file i.

        Returns:
            bool: True if all commands succeeded, False if any failed.
        """
        # Get thread settings and calculate distribution
        max_threads = self._get_max_threads()
        num_commands = len(commands)
        parallel_commands = min(num_commands, max_threads)

        # Log the start of command execution
        self.logger.log(f"Running {num_commands} commands (max {parallel_commands} parallel, {max_threads} total threads)...", 1)
        start_time = time.time()

        results = [False] * num_commands
        semaphore = threading.Semaphore(parallel_commands)

        def run_and_track(i, cmd):
            with semaphore:
                try:
                    if step is None:
                        success = self.run_command(cmd)
                    else:
                        success = self.run_command(cmd, task=(step, i))
                except Exception as e:
                    # e.g. the tool is not installed. A thread that dies here
                    # would add no result, and the step would count as passed.
                    self.logger.log(f"ERROR: {cmd[0]}: {e}", 0)
                    success = False
                results[i] = success

        # Initialize a list to keep track of threads
        threads = []

        # Start a new thread for each command
        for i, cmd in enumerate(commands):
            thread = threading.Thread(target=run_and_track, args=(i, cmd))
            thread.start()
            threads.append(thread)

        # Wait for all threads to complete
        for thread in threads:
            thread.join()

        # Calculate and log the total execution time
        end_time = time.time()
        self.logger.log(f"Total time to run {num_commands} commands: {end_time - start_time:.2f} seconds", 1)

        self._last_results = results
        return all(results)

    def run_command(self, command: list[str], task: tuple = None, cwd=None) -> bool:
        """
        Executes a specified shell command and logs its execution details.

        Args:
            command (list[str]): The shell command to execute, provided as a list of strings.
            task (tuple, optional): (step, index) of this command in the run
                progress (see run_topp()). Its start, end and, on failure, exit
                code and output are recorded there, and a failure is logged
                with its context ("While running X on file 2 of 3 (a.mzML)").
            cwd (str | Path, optional): Working directory of the command, for
                programs that read files next to their executable. Defaults to
                the app's working directory.

        Raises:
            Exception: If the command execution results in any errors.
        """
        # Ensure all command parts are strings
        command = [str(c) for c in command]

        # Log the execution start
        if cwd is not None:
            self.logger.log(f"Working directory: {cwd}", 1)
        self.logger.log(f"Running command:\n"+' '.join(command)+"\nWaiting for command to finish...", 1)   
        start_time = time.time()
        if task is not None:
            self.progress.file_started(*task)

        # Create tracking before spawning: failure must not leave an untracked
        # child. Cancellation can still remove this directory after the spawn.
        # Execute the command with real-time output capture
        try:
            self.pid_dir.mkdir(parents=True, exist_ok=True)
            process = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,  # Line buffered
                universal_newlines=True,
                cwd=cwd,
            )
        except OSError as e:
            # e.g. the tool is not installed: record it, then fail as before
            if task is not None:
                self.progress.file_finished(*task, ok=False, returncode=-1, output=[str(e)])
                self._log_failure_context(task, -1)
            raise
        child_pid = process.pid
        
        # Record the PID to keep track of running processes associated with this workspace/workflow
        # User can close the Streamlit app and return to a running workflow later
        pid_file_path = self.pid_dir / str(child_pid)
        # Buffer for stderr - will only be written to minimal log if process fails
        stderr_buffer: list[str] = []
        # Last lines of stdout, kept for the run progress of a failed file
        stdout_tail: deque = deque(maxlen=OUTPUT_TAIL)

        try:
            register_process_marker(pid_file_path, child_pid)
            # Real-time output capture, followed by reaping the child.
            self._stream_output(process, stderr_buffer, stdout_tail)
            process.wait()
        except Exception as error:
            # An I/O/registration failure after Popen must not orphan a native
            # tool or lose the original failure behind a secondary cleanup.
            self._terminate_failed_command(process)
            try:
                pid_file_path.unlink(missing_ok=True)
            except OSError as cleanup_error:
                self.logger.log(f"Could not remove process marker: {cleanup_error}", 1)
            if task is not None:
                self.progress.file_finished(*task, ok=False, returncode=-1, output=[str(error)])
                self._log_failure_context(task, -1)
            raise

        # Status polling (pid_files.reap) removes the marker of a zombie, and
        # a tool is a zombie between its exit and wait(): it may be gone.
        pid_file_path.unlink(missing_ok=True)

        end_time = time.time()
        execution_time = end_time - start_time

        # Log completion
        self.logger.log(f"Process finished:\n"+' '.join(command)+f"\nTotal time to run command: {execution_time:.2f} seconds", 1)

        ok = process.returncode == 0
        if task is not None:
            self.progress.file_finished(
                *task,
                ok=ok,
                returncode=process.returncode,
                output=list(stdout_tail) + stderr_buffer,
            )

        # Check for errors
        if not ok:
            # Write buffered stderr to minimal log only on failure
            for line in stderr_buffer:
                self.logger.log(f"STDERR: {line}", 0)
            self.logger.log(f"ERROR: Command failed with exit code {process.returncode}: {command[0]}", 0)
            if task is not None:
                self._log_failure_context(task, process.returncode)
            return False
        return True

    def _terminate_failed_command(self, process) -> None:
        """Terminate and reap a child when its execution cannot be monitored."""
        try:
            if process.poll() is None:
                process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        except OSError as cleanup_error:
            self.logger.log(f"Could not stop untracked command: {cleanup_error}", 0)
        finally:
            for pipe in (process.stdout, process.stderr):
                if pipe is not None:
                    pipe.close()

    def _log_failure_context(self, task: tuple, returncode: int) -> None:
        """Log which tool failed on which file, e.g. 'While running X on file 2 of 3 (a.mzML)'."""
        if task[0] < 0:  # the step could not be recorded
            return
        state = read_progress(self.progress.workflow_dir)
        try:
            step = state["steps"][task[0]]
        except (TypeError, KeyError, IndexError):
            return
        self.logger.log(f"ERROR: {failure_context(step, task[1])} (exit code {returncode})", 0)

    @staticmethod
    def _command_labels(input_output: dict, n_processes: int) -> list[str]:
        """A name per command for the run progress: its input file, as a rule.

        Taken from the first input-like key ("in", "in_...") whose list holds
        one entry per command, else the first such list; a collected list of
        files becomes "<n> files".
        """
        keys = list(input_output.keys())
        candidates = [k for k in keys if k.lower().startswith("in")] + keys
        key = next(
            (k for k in candidates if len(input_output[k]) == n_processes),
            candidates[0] if candidates else None,
        )
        labels = []
        for i in range(n_processes):
            if key is None:
                labels.append("")
                continue
            values = input_output[key]
            value = values[i] if len(values) > i else values[0]
            if isinstance(value, list):
                labels.append(Path(value[0]).name if len(value) == 1 else f"{len(value)} files")
            else:
                labels.append(Path(str(value)).name)
        return labels

    def _stream_output(
        self,
        process: subprocess.Popen,
        stderr_buffer: list[str],
        stdout_tail: deque = None,
    ) -> None:
        """
        Streams stdout and stderr from a running process in real-time to the logger.
        This method runs in the workflow process, not the GUI thread, so it's safe to block.

        Stderr is buffered and only logged to the detailed log (level 2) during execution.
        The caller is responsible for writing buffered stderr to minimal log if the process fails.

        Args:
            process: The subprocess.Popen object to stream from
            stderr_buffer: A list to accumulate stderr lines for conditional logging
        """
        def read_stdout():
            """Read stdout in real-time"""
            try:
                for line in iter(process.stdout.readline, ''):
                    if line:
                        self.logger.log(line.rstrip(), 2)
                        if stdout_tail is not None:
                            stdout_tail.append(line.rstrip())
            except Exception as e:
                self.logger.log(f"Error reading stdout: {e}", 2)
            finally:
                process.stdout.close()

        def read_stderr():
            """Read stderr in real-time, buffering for conditional minimal log output"""
            try:
                for line in iter(process.stderr.readline, ''):
                    if line:
                        stderr_line = line.rstrip()
                        stderr_buffer.append(stderr_line)
                        # Log to detailed log only during execution
                        self.logger.log(f"STDERR: {stderr_line}", 2)
            except Exception as e:
                self.logger.log(f"Error reading stderr: {e}", 2)
            finally:
                process.stderr.close()

        # Start threads to read stdout and stderr simultaneously
        stdout_thread = threading.Thread(target=read_stdout, daemon=True)
        stderr_thread = threading.Thread(target=read_stderr, daemon=True)

        stdout_thread.start()
        stderr_thread.start()

        # Wait for both threads to complete
        stdout_thread.join()
        stderr_thread.join()

    def run_topp(
        self,
        tool: str,
        input_output: dict,
        custom_params: dict = {},
        tool_instance_name: str = None,
        allow_failed: bool = False,
        retry_singly: bool = False,
        _quiet: bool = False,
    ) -> bool:
        """
        Constructs and executes commands for the specified tool OpenMS TOPP tool based on the given
        input and output configurations. Ensures that all input/output file lists
        are of the same length, or single strings, to maintain consistency in command
        execution.
        In many tools, a single input file is processed to produce a single output file.
        When dealing with lists of input or output files, the convention is that
        files are paired based on their order. For instance, the n-th input file is
        assumed to correspond to the n-th output file, maintaining a structured
        relationship between input and output data.
        Supports executing commands either as single or multiple processes
        based on the input size.

        Args:
            tool (str): The executable name or path of the tool.
            input_output (dict): A dictionary specifying the input/output parameter names (as key) and their corresponding file paths (as value).
            custom_params (dict): A dictionary of custom parameters to pass to the tool.
            tool_instance_name (str, optional): A unique instance name for this tool
                invocation, used for parameter lookup when multiple instances of the
                same tool exist. If not provided, defaults to the tool name.
            allow_failed (bool, optional): Go on without the files the tool
                fails on, instead of failing the run: the call returns True
                while at least one command succeeded, ``self.failed`` lists
                the indices of the failed commands, and ``keep_succeeded()``
                drops their entries from the lists the next step takes. The
                Run page names the files left out and why.
            retry_singly (bool, optional): For a tool that takes several files
                in one command (a search engine that builds its index once):
                a failed command is run again for each of its files on its
                own, so one bad file does not take the others of its command
                with it. Implies ``allow_failed``; ``self.failed`` and
                ``keep_succeeded()`` then count input files (in the order of
                the commands' file lists, flattened), not commands.

        Returns:
            bool: True if all commands succeeded (with ``allow_failed``: any),
            False otherwise.

        Raises:
            ValueError: If the lengths of input/output file lists are inconsistent,
                        except for single string inputs.
        """
        # Use tool_instance_name for parameter lookup, fall back to tool name
        params_key = tool_instance_name if tool_instance_name else tool
        # check input: any input lists must be same length, other items can be a single string
        # e.g. input_mzML : [list of n mzML files], output_featureXML : [list of n featureXML files], input_database : database.tsv
        io_lengths = [len(v) for v in input_output.values() if len(v) > 1]

        if len(set(io_lengths)) > 1:
            raise ValueError(f"ERROR in {tool} input/output.\nFile list lengths must be 1 and/or the same. They are {io_lengths}.")

        if len(io_lengths) == 0:  # all inputs/outputs are length == 1
            n_processes = 1
        else:
            n_processes = max(io_lengths)

        # Calculate threads per command based on max_threads setting
        max_threads = self._get_max_threads()
        parallel_commands = min(n_processes, max_threads)
        threads_per_command = max(1, max_threads // parallel_commands)

        commands = []

        # Load merged parameters (_defaults + user overrides) for this tool instance
        merged_params = self.parameter_manager.get_merged_params(params_key)

        # A stored parameter the installed tool does not have (saved before an
        # upgrade that removed or renamed it) makes the tool refuse the whole
        # run: "Parameters passed to '<tool>' are invalid", exit code 6. Leave
        # it out and say so. Only when the tool's .ini is there to tell.
        known_params = self.parameter_manager.known_topp_params(tool)
        if isinstance(known_params, set):
            unknown = sorted(k for k in merged_params if k not in known_params)
            for k in unknown:
                del merged_params[k]
            if unknown:
                self.logger.log(
                    f"WARNING: {tool} has no parameter {', '.join(unknown)}; "
                    "the stored value is not passed on. Check the parameters "
                    "of this tool on the configuration page.",
                    0,
                )

        # Load flag parameter names: params.json takes priority (survives session restart),
        # session_state is the live fallback during the current session.
        flag_map = self.parameter_manager.get_parameters_from_json().get("_flag_params", {})
        flag_list = flag_map.get(params_key)
        if flag_list is None:
            flag_list = st.session_state.get("_topp_flag_params", {}).get(params_key, [])
        flag_params: set = set(flag_list)

        # Construct commands for each process
        for i in range(n_processes):
            command = [tool]
            # Add input/output files
            for k in input_output.keys():
                # add key as parameter name
                command += [f"-{k}"]
                # get value from input_output dictionary
                value = input_output[k]
                # when multiple input/output files exist (e.g., multiple mzMLs and featureXMLs), but only one additional input file (e.g., one input database file);
                # its own index, so a shared value does not change the file the later keys take
                entry = value[0] if len(value) == 1 else value[i]
                # when the entry is a list of collected files to be passed as one [["sample1", "sample2"]]
                if isinstance(entry, list):
                    command += entry
                # standard case, files was a list of strings, take the file name at index
                else:
                    command += [entry]
            # Add merged TOPP tool parameters (_defaults + user overrides);
            # custom_params name a value of their own, so each appears once.
            for k, v in merged_params.items():
                if k in custom_params:
                    continue
                if k in flag_params:
                    # CLI flag: include "-k" only when truthy, omit when false
                    if isinstance(v, str):
                        is_enabled = v.lower() == "true"
                    else:
                        is_enabled = bool(v)
                    if is_enabled:
                        command += [f"-{k}"]
                    continue
                # Regular parameter: skip empty/None/empty-list, append value otherwise
                if v == "" or v is None or (isinstance(v, list) and not v):
                    continue
                command += [f"-{k}"]
                if isinstance(v, str) and "\n" in v:
                    command += v.split("\n")
                elif isinstance(v, list):
                    command += [str(x) for x in v]
                elif isinstance(v, bool):
                    # OpenMS reads a boolean as "true"/"false", not "True"
                    command += [str(v).lower()]
                else:
                    command += [str(v)]
            # Add custom parameters
            for k, v in custom_params.items():
                if k in flag_params:
                    if isinstance(v, str):
                        is_enabled = v.lower() == "true"
                    else:
                        is_enabled = bool(v)
                    if is_enabled:
                        command += [f"-{k}"]
                    continue
                if v == "" or v is None or (isinstance(v, list) and not v):
                    continue
                command += [f"-{k}"]
                if isinstance(v, list):
                    command += [str(x) for x in v]
                elif isinstance(v, bool):
                    command += [str(v).lower()]
                else:
                    command += [str(v)]
            # Add threads parameter for TOPP tools
            command += ["-threads", str(threads_per_command)]
            commands.append(command)

        if not commands:
            raise Exception("No commands to execute.")

        # Record the call for the Run page: one entry per command (input file),
        # with what the processing report says about it
        step = self.progress.start_step(
            tool if params_key == tool else f"{tool} ({params_key})",
            self._command_labels(input_output, len(commands)),
            threads=threads_per_command,
            parallel=parallel_commands,
            provenance={
                "kind": "topp",
                "program": tool,
                "version": self.parameter_manager.tool_version(tool),
                "params": report_params({**merged_params, **custom_params}),
                "io": command_io(input_output, len(commands)),
            },
            # retry_singly goes on without the files that still fail
            allow_failed=allow_failed or retry_singly,
        )
        self.failed = []
        try:
            if len(commands) == 1:
                results = [self.run_command(commands[0], task=(step, 0))]
            else:
                self._last_results = None
                ok = self.run_multiple_commands(commands, step=step)
                results = self._last_results
                if not isinstance(results, list) or len(results) != len(commands):
                    results = [bool(ok)] * len(commands)
        finally:
            self.progress.end_step(step)
        self.failed = [i for i, ok in enumerate(results) if not ok]
        if retry_singly:
            return self._retry_singly(tool, input_output, custom_params, tool_instance_name, step, len(commands))
        if not allow_failed or not self.failed:
            return not self.failed
        if _quiet:
            return len(self.failed) < len(results)
        labels = self._command_labels(input_output, len(commands))
        if len(self.failed) == len(results):
            self.logger.log(f"ERROR: {tool} failed for every file.", 0)
            return False
        self.logger.log(
            f"WARNING: {tool} failed for {len(self.failed)} of {len(results)} "
            f"files; the run goes on without them: "
            + ", ".join(labels[i] for i in self.failed),
            0,
        )
        return True

    @staticmethod
    def _file_key(input_output: dict, n_commands: int):
        """The key whose entries are the input files of each command: an
        input-like key with one entry per command, one that collects several
        files first, so a shared value (one database) is never taken for it."""
        keys = list(input_output.keys())
        candidates = [k for k in keys if k.lower().startswith("in")] + keys
        candidates = [k for k in candidates if len(input_output[k]) == n_commands]
        collected = [k for k in candidates if any(isinstance(v, list) for v in input_output[k])]
        return next(iter(collected + candidates), None)

    @staticmethod
    def _command_files(input_output: dict, n_commands: int) -> list[int]:
        """How many input files each command takes: the length of its entry
        under ``_file_key``."""
        key = CommandExecutor._file_key(input_output, n_commands)
        if key is None:
            return [1] * n_commands
        return [len(v) if isinstance(v, list) else 1 for v in input_output[key]]

    def _retry_singly(self, tool, input_output, custom_params, tool_instance_name, step, n_commands) -> bool:
        """``run_topp(..., retry_singly=True)`` after its commands ran:
        each failed command of several files runs again once per file;
        ``self.failed`` becomes the input files that failed in the end."""
        sizes = self._command_files(input_output, n_commands)
        offsets = [sum(sizes[:i]) for i in range(n_commands)]
        total = sum(sizes)
        failed_files = []
        retry = []
        for i in self.failed:
            if sizes[i] > 1 and self._splittable(input_output, n_commands, i, sizes[i]):
                retry.append(i)
            else:
                failed_files += range(offsets[i], offsets[i] + sizes[i])
        if retry:
            for i in retry:
                self.progress.file_retried(step, i)
            self.logger.log(
                f"{tool} failed on {len(retry)} command(s) of several files; "
                "running each of their files on its own", 0,
            )
            sub = {}
            for key, values in input_output.items():
                if len(values) != n_commands or (n_commands == 1 and not isinstance(values[0], list)):
                    sub[key] = values  # one value shared by every command
                    continue
                entries = []
                for i in retry:
                    value = values[i]
                    if isinstance(value, list) and len(value) == sizes[i]:
                        entries += [[v] for v in value]
                    else:
                        entries += [value] * sizes[i]
                sub[key] = entries
            single = [f for i in retry for f in range(offsets[i], offsets[i] + sizes[i])]
            self.run_topp(tool, sub, custom_params, tool_instance_name, allow_failed=True, _quiet=True)
            failed_files += [single[j] for j in self.failed]
        self.failed = sorted(failed_files)
        if not self.failed:
            return True
        names = self._file_names(input_output, n_commands, sizes)
        if len(self.failed) == total:
            self.logger.log(f"ERROR: {tool} failed for every file.", 0)
            return False
        self.logger.log(
            f"WARNING: {tool} failed for {len(self.failed)} of {total} "
            f"files; the run goes on without them: "
            + ", ".join(names[i] for i in self.failed),
            0,
        )
        return True

    @staticmethod
    def _splittable(input_output: dict, n_commands: int, i: int, size: int) -> bool:
        """Whether command ``i`` can run once per file: every value of its own
        (not an input shared by every command) names a file per input file.
        A command that writes one output for all its files, or an output
        shared by every command, is not run again, as its runs would all
        write that one file."""
        for key, values in input_output.items():
            output = key.lower().startswith("out")
            shared = len(values) != n_commands or (n_commands == 1 and not isinstance(values[0], list))
            if shared and not output:
                continue  # an input shared by every command (one database)
            if output and len(values) != n_commands:
                return False  # one output written by every command
            value = values[0] if len(values) == 1 else values[i]
            if not (isinstance(value, list) and len(value) == size):
                return False
        return True

    @staticmethod
    def _file_names(input_output: dict, n_commands: int, sizes: list) -> list[str]:
        """The name of every input file, in the order ``_retry_singly`` counts them."""
        key = CommandExecutor._file_key(input_output, n_commands)
        names = []
        for i in range(n_commands):
            value = input_output[key][i] if key else ""
            values = value if isinstance(value, list) else [value]
            names += [Path(str(v)).name for v in values][: sizes[i]] or [""] * sizes[i]
        return names

    def keep_succeeded(self, values: list) -> list:
        """``values`` without the entries of the files the last
        ``run_topp(..., allow_failed=True)`` failed on (``self.failed``).

        Pass the lists the next step takes, in the order of that call's
        inputs, e.g. ``mzmls = executor.keep_succeeded(mzmls)``.
        """
        failed = set(getattr(self, "failed", []) or [])
        return [v for i, v in enumerate(values) if i not in failed]

    def stop(self) -> None:
        """
        Terminates all processes initiated by this executor by killing them based on stored PIDs.
        """
        self.logger.log("Stopping all running processes...")
        incomplete = False
        for marker in pid_markers(self.pid_dir):
            try:
                signal_owned_process(marker, 9)
            except ProcessLookupError:
                pass
            except (OSError, OverflowError) as error:
                # In particular, retain tracking when a live process cannot be
                # signalled. Do not claim it stopped or start another over it.
                self.logger.log(f"Failed to kill process {marker.name}: {error}")
                incomplete = True
                continue
            if prune_exited_marker(marker):
                incomplete = True
        try:
            self.pid_dir.rmdir()
        except OSError:
            # Other processes or housekeeping files may still own this folder.
            pass
        self.logger.log("Some processes are still stopping or could not be stopped." if incomplete else "Workflow stopped.")

    def run_python(self, script_file: str, input_output: dict = {}) -> bool:
        """
        Executes a specified Python script with dynamic input and output parameters,
        optionally logging the execution process. The method identifies and loads
        parameter defaults from the script, updates them with any user-specified
        parameters and file paths, and then executes the script via a subprocess
        call.

        This method facilitates the integration of standalone Python scripts into
        a larger application or workflow, allowing for the execution of these scripts
        with varying inputs and outputs without modifying the scripts themselves.

        Args:
            script_file (str):  The name or path of the Python script to be executed.
                                If the path is omitted, the method looks for the script in 'src/python-tools/'.
                                The '.py' extension is appended if not present.
            input_output (dict, optional): A dictionary specifying the input/output parameter names (as key) and their corresponding file paths (as value). Defaults to {}.

        Returns:
            bool: True if the script ran and exited 0, False otherwise. Same
                contract as run_topp(), so execution() can gate on it. This used
                to discard run_command()'s result and return None, which made
                every `if not self.executor.run_python(...)` guard dead code and
                left a failed Python tool indistinguishable from a successful one.
        """
        # Check if script file exists (can be specified without path and extension)
        # default location: src/python-tools/script_file
        if not script_file.endswith(".py"):
            script_file += ".py"
        path = Path(script_file)
        if not path.exists():
            path = Path("src", "python-tools", script_file)
            if not path.exists():
                # Bail out here: falling through to spec_from_file_location on a
                # path that does not exist raises out of the workflow instead of
                # reporting a failed step.
                self.logger.log(f"ERROR: Script file not found: {script_file}", 0)
                return False

        # load DEFAULTS
        if path.parent not in sys.path:
            sys.path.append(str(path.parent))
        spec = importlib.util.spec_from_file_location(path.stem, path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        defaults = getattr(module, "DEFAULTS", None)
        if defaults is None:
            self.logger.log(f"WARNING: No DEFAULTS found in {path.name}")
            # run command without params
            return self.run_command([sys.executable, str(path)])
        elif isinstance(defaults, list):
            defaults = {entry["key"]: entry["value"] for entry in defaults}
            script_defaults = dict(defaults)
            # load paramters from JSON file
            params = {k: v for k, v in self.parameter_manager.get_parameters_from_json().items() if path.name in k}
            # update defaults
            for k, v in params.items():
                defaults[k.replace(f"{path.name}:", "")] = v
            for k, v in input_output.items():
                defaults[k] = v
            # Each invocation owns its parameters, including concurrent calls
            # to the same script. Close before dispatch for Windows readers.
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", prefix=f"{path.stem}-", suffix=".json",
                dir=self.pid_dir.parent, delete=False,
            ) as temporary:
                tmp_params_file = Path(temporary.name)
            # Record the call like run_topp(), for the Run page and the report
            io = {k: v if isinstance(v, list) else [v] for k, v in input_output.items()}
            io = {k: v for k, v in io.items() if v}
            step = None
            try:
                with tmp_params_file.open("w", encoding="utf-8") as handle:
                    json.dump(defaults, handle, indent=4)
                step = self.progress.start_step(
                    path.name,
                    self._command_labels(io, 1) if io else [""],
                    provenance={
                        "kind": "python",
                        "program": path.name,
                        "version": None,
                        "params": report_params({k: v for k, v in defaults.items()
                                                if k not in input_output and v != script_defaults.get(k)}),
                        "io": command_io({k: [v] for k, v in io.items()}, 1),
                    },
                )
                return self.run_command(
                    [sys.executable, str(path), str(tmp_params_file)], task=(step, 0)
                )
            finally:
                if step is not None:
                    self.progress.end_step(step)
                tmp_params_file.unlink(missing_ok=True)

        # DEFAULTS exists but is not the documented list of parameter dicts, so
        # nothing ran. Reporting that as success would put the workflow's
        # WORKFLOW FINISHED marker on a step which never executed.
        self.logger.log(
            f"ERROR: DEFAULTS in {path.name} is a {type(defaults).__name__}, "
            "expected a list of parameter dicts. Script not run.",
            0,
        )
        return False

    def thermo_reader_args(self) -> dict:
        """
        FileConverter parameters that read Thermo .raw files with OpenMS's
        built-in reader, or {} when the installed FileConverter has none.

        Each platform has its own default reader (ThermoRawFileParser on
        Windows, the built-in one on macOS and Linux) and their mzML differs
        slightly, so the reader is named explicitly: the same .raw file then
        gives the same mzML everywhere. Without the built-in reader the tool's
        default stays, and the log says so.
        """
        if self.parameter_manager.create_ini("FileConverter") and thermo_reader_available(
            Path(self.parameter_manager.ini_dir, "FileConverter.ini")
        ):
            return {"RawToMzML:reader": THERMO_READER}
        self.logger.log(
            "WARNING: FileConverter has no built-in Thermo reader; converting with "
            "its default reader (ThermoRawFileParser), whose mzML differs slightly.",
            1,
        )
        return {}

    def thermo_fallback_args(self) -> dict:
        """
        FileConverter parameters naming the tool's own default Thermo reader
        (ThermoRawFileParser on Windows), for a retry when the built-in reader
        failed; {} when the default is the built-in reader itself, so a retry
        would fail the same way. Named explicitly, so a reader stored in the
        workflow's parameters cannot take its place.
        """
        default = thermo_default_reader(Path(self.parameter_manager.ini_dir, "FileConverter.ini"))
        if not default or default == THERMO_READER:
            return {}
        return {"RawToMzML:reader": default}

    @staticmethod
    def _reader_label(reader: dict) -> str:
        """The Thermo reader of thermo_reader_args() as recorded with a converted file."""
        return reader.get("RawToMzML:reader", "default")

    FALLBACK = "fallback:"

    @classmethod
    def _stamp_matches(cls, stamp, reader: dict) -> bool:
        """Whether a converted file's stamp fits the reader wanted now.

        A file converted with the default reader after the built-in one
        failed (stamp ``fallback:<reader>``) is kept while the built-in reader
        is wanted, so a machine without .NET does not convert it on every run.
        """
        wanted = cls._reader_label(reader)
        if stamp == wanted:
            return True
        return bool(stamp) and stamp.startswith(cls.FALLBACK) and wanted == THERMO_READER

    @staticmethod
    def _read_stamp(stamp: Path):
        try:
            return stamp.read_text(encoding="utf-8").strip()
        except OSError:
            return None

    def convert_to_mzml(self, files: list[str], out_dir: str = None) -> list[str]:
        """
        Returns an mzML path for every input file, converting vendor files first.

        mzML files are returned unchanged. Thermo ``.raw`` files are converted
        with the TOPP tool FileConverter and OpenMS's built-in reader on every
        platform (``-RawToMzML:reader inprocess``, see ``thermo_reader_args``),
        which needs a .NET 8 or newer runtime (the desktop apps and the Docker
        image ship one). An OpenMS without that reader (before 3.6, or built
        with ``WITH_THERMO_RAW=OFF``) uses its default, ThermoRawFileParser.
        Bruker timsTOF ``.d`` folders are converted with
        ``src/python-tools/bruker_to_mzml.py``. A conversion is done once: the
        mzML is kept in ``out_dir`` (default ``<workflow_dir>/converted-mzML``)
        and reused while it is newer than its input.

        Args:
            files (list[str]): Input files, e.g. ``self.params["mzML-files"]``.
            out_dir (str, optional): Where converted mzML files are kept.

        Returns:
            list[str]: mzML paths in input order, or None if a conversion failed
                (the reason is in the workflow log).
        """
        out_dir = Path(out_dir) if out_dir else Path(self.pid_dir.parent, "converted-mzML")
        mzmls = []
        pending = []  # (position in mzmls, input file, cached mzML) of .raw files to convert
        for f in files:
            kind = vendor_format(f)
            if kind is None:
                mzmls.append(str(f))
                continue
            out = Path(out_dir, f"{Path(f).stem}.mzML")
            # A .raw file's mzML depends on the reader, which is recorded next
            # to it: one converted by another reader (an earlier version of the
            # app) is converted again rather than mixed with the others.
            reader = self.thermo_reader_args() if kind == "raw" else {}
            stamp = Path(out_dir, f".{out.name}.reader")
            if (
                out.exists()
                and out.stat().st_mtime >= Path(f).stat().st_mtime
                and (kind != "raw" or self._stamp_matches(self._read_stamp(stamp), reader))
            ):
                self.logger.log(f"Using converted {out.name} for {Path(f).name}.")
                self.progress.record_alias(str(out), str(f), "converted to mzML in an earlier run")
                mzmls.append(str(out))
                continue
            out_dir.mkdir(parents=True, exist_ok=True)
            if kind == "raw":
                # Converted below, several at a time
                pending.append((len(mzmls), f, out))
                mzmls.append(str(out))
                continue
            with tempfile.TemporaryDirectory(prefix=f".{out.stem}-", dir=out_dir) as temporary:
                tmp = Path(temporary, f"{out.stem}.part.mzML")
                self.logger.log(f"Converting {Path(f).name} to mzML...")
                ok = self.run_python("bruker_to_mzml", {"in": str(f), "out": str(tmp)})
                if not ok or not tmp.exists():
                    self.logger.log(f"ERROR: Could not convert {Path(f).name} to mzML.", 0)
                    return None
                os.replace(tmp, out)
                # The report follows the mzML back to the file it came from
                self.progress.record_alias(str(out), str(tmp))
            mzmls.append(str(out))
        if pending:
            reader = self.thermo_reader_args()
            size = max(1, int(self.conversion_parallel))
            for start in range(0, len(pending), size):
                if not self._convert_raw_batch(pending[start:start + size], out_dir, reader):
                    return None
        return mzmls

    #: How many Thermo .raw files convert_to_mzml() converts at the same time.
    #: Each conversion holds its file in memory, so this stays well below the
    #: thread budget; the threads are shared out between the conversions.
    conversion_parallel = 4

    def _convert_raw_batch(self, batch: list, out_dir: Path, reader: dict) -> bool:
        """Converts the .raw files of one batch with one FileConverter call.

        ``batch`` holds (position, input file, cached mzML) entries. Each file is
        written to a private temporary directory, so simultaneous conversions
        cannot remove each other's partial output, and only a complete file
        replaces the cache. Files the built-in reader fails on are converted
        again with FileConverter's default reader when that is another one.
        """
        with contextlib.ExitStack() as stack:
            tmps = []
            for _, f, out in batch:
                temporary = stack.enter_context(
                    tempfile.TemporaryDirectory(prefix=f".{out.stem}-", dir=out_dir)
                )
                tmps.append(Path(temporary, f"{out.stem}.part.mzML"))
                self.logger.log(f"Converting {Path(f).name} to mzML...")
            todo = list(range(len(batch)))
            labels = {}
            attempts = [(reader, self._reader_label(reader))]
            for params, label in attempts:
                io = {"in": [str(batch[i][1]) for i in todo], "out": [str(tmps[i]) for i in todo]}
                self.failed = []
                ok = self.run_topp("FileConverter", io, custom_params=params)
                failed = set(self.failed) if (not ok and self.failed) else (set(range(len(todo))) if not ok else set())
                for j, i in enumerate(todo):
                    if j not in failed and tmps[i].exists():
                        labels[i] = label
                todo = [i for i in todo if i not in labels]
                if not todo:
                    break
                fallback = self.thermo_fallback_args() if reader and len(attempts) == 1 else {}
                if fallback:
                    # The built-in reader needs a .NET 8 or newer runtime,
                    # which a source install on Windows may lack.
                    self.logger.log(
                        "WARNING: The built-in Thermo reader could not convert "
                        + ", ".join(Path(batch[i][1]).name for i in todo)
                        + " (it needs a .NET 8 or newer runtime); trying FileConverter's default "
                        "reader (ThermoRawFileParser), whose mzML differs slightly. The file "
                        "is kept; delete it to convert it again once .NET is installed.",
                        0,
                    )
                    attempts.append((fallback, self.FALLBACK + self._reader_label(fallback)))
            for i in todo:
                self.logger.log(f"ERROR: Could not convert {Path(batch[i][1]).name} to mzML.", 0)
            # Files that converted are kept even when another one failed, so a
            # second start converts only the failed ones.
            for i in sorted(labels):
                _, f, out = batch[i]
                os.replace(tmps[i], out)
                Path(out_dir, f".{out.name}.reader").write_text(labels[i], encoding="utf-8")
                # The report follows the mzML back to the file it came from
                self.progress.record_alias(str(out), str(tmps[i]))
        return not todo
