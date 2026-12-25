"""The Workspace Sync page (see ``src/sync``).

Online, it issues sync tokens for the current workspace. Offline (the
Electron app), it links the local workspace with such a token and lists
every input and every result with its state on both sides; the user pushes
or pulls the items they select.

A transfer of several GB outlasts any script run, so it runs in a background
thread registered per workspace, and a fragment polls it while it runs. The
thread survives page switches; leaving the page and coming back shows the
running transfer again.

Inputs (the files a user uploads) and results are grouped per workflow,
and the user chooses per workflow whether its inputs go up and its results
come down. "Keep in sync" runs a background loop that transfers whatever is
new in those directions. Each workflow the server allows can also be run
online from here ("Run on cloud": upload its inputs, then queue it with this
workspace's parameters), followed live and stopped.

A linked workspace's Run page also offers to run the workflow online
(``render_run_choice``), with the size of the upload that run needs.

The sidebar of every page shows the link's state in short (pending items,
a running transfer) and offers a one-click Sync in the chosen directions.
It never waits on the network; states older than a minute are refreshed in
a background thread.
"""

import json
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import pandas as pd
import streamlit as st

from src.common.developer import is_developer
from src.sync import client, tokens
from src.sync import settings as sync_config
from src.sync import runs as sync_runs


@dataclass
class _Job:
    action: str
    keys: list[str]
    cancel: threading.Event = field(default_factory=threading.Event)
    done: int = 0
    total: int = 0
    current: str = ""
    notice: str = ""
    report: client.SyncReport | None = None
    error: str = ""
    finished: bool = False
    ended: float = 0.0
    auto: bool = False             # started by Keep in sync
    workflow: str = ""             # "run": the workflow queued online
    run_name: str = ""             # "run": the name of a multi-run workflow's run


_JOBS: dict[str, _Job] = {}
_JOBS_LOCK = threading.Lock()
_VERBS = {"push": ("Pushing", "Pushed"), "pull": ("Pulling", "Pulled"),
          "sync": ("Syncing", "Synced"), "run": ("Uploading inputs for", "Started")}

_RUN_ACTIVE = ("queued", "started", "deferred")

# Item states per workspace, shared by the page and the sidebar of every
# session; the threads that refresh them have no session state.
_STATUS: dict[str, dict] = {}
_REFRESHING: set[str] = set()
_STATUS_LOCK = threading.Lock()
_STATUS_MAX_AGE = 60

_PUSH_PENDING = {client.NOT_ON_SERVER, client.CHANGED_LOCALLY}
_PULL_PENDING = {client.NOT_DOWNLOADED, client.CHANGED_ON_SERVER}

# Keep in sync: one loop per workspace, ended by clearing the box or unlinking.
_WATCHERS: dict[str, threading.Thread] = {}
_WATCH_INTERVAL = 30


def sync_enabled() -> bool:
    """Whether this session shows workspace sync (``developer_only``: after unlocking)."""
    settings = st.session_state.settings
    cfg = sync_config.sync_settings(settings)
    if not (cfg["enabled"] and settings.get("enable_workspaces")):
        return False
    return not cfg["developer_only"] or is_developer()


def _settings() -> dict:
    return sync_config.sync_settings(st.session_state.settings)


def _size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def _client(link: dict, **kw) -> client.SyncClient:
    return client.SyncClient(link["url"], link["token"],
                             chunk_size=int(_settings()["chunk_mb"] * 1024 * 1024), **kw)


def _compute_status(workspace: Path, c: client.SyncClient) -> dict:
    started = time.time()
    try:
        status = {"inputs": c.input_items(workspace), "results": c.result_items(workspace),
                  "error": ""}
    except client.SyncError as exc:
        status = {"inputs": [], "results": [], "error": str(exc)}
    try:
        status["runs"] = c.runs() if not status["error"] else {}
    except client.SyncError:
        status["runs"] = {}         # a server without run control
    status.update(workspace=str(workspace), at=time.time())
    job = _JOBS.get(str(workspace))
    with _STATUS_LOCK:
        # States compared while a transfer ran are stale by the time it ends.
        if job is None or (job.finished and job.ended < started):
            _STATUS[str(workspace)] = status
    return status


def _invalidate(workspace: Path) -> None:
    st.session_state.pop("sync-status", None)
    with _STATUS_LOCK:
        _STATUS.pop(str(workspace), None)


def _refresh_in_background(workspace: Path, link: dict) -> None:
    """Refresh the states without blocking the page that asked."""
    c = _client(link, give_up_after=10, timeout=30)
    with _STATUS_LOCK:
        if str(workspace) in _REFRESHING:
            return
        _REFRESHING.add(str(workspace))

    def run():
        try:
            _compute_status(workspace, c)
        finally:
            with _STATUS_LOCK:
                _REFRESHING.discard(str(workspace))

    threading.Thread(target=run, daemon=True, name="workspace-sync-status").start()


def _pending(items: list[client.Item], states: set[str]) -> list[client.Item]:
    return [i for i in items if i.state in states or i.state.startswith("Paused")]


def _chosen(status: dict, prefs: dict, pending_only: bool = False
            ) -> tuple[list[client.Item], list[client.Item]]:
    """The inputs and results in the directions chosen for their workflow."""
    up = [i for i in status["inputs"] if client.direction_on(prefs, i.workflow, "push")]
    down = [i for i in status["results"] if client.direction_on(prefs, i.workflow, "pull")]
    if pending_only:
        up, down = _pending(up, _PUSH_PENDING), _pending(down, _PULL_PENDING)
    return up, down


def _start(workspace: Path, action: str, keys: list[str] | None, link: dict) -> None:
    # Built here: the thread below has no session state to read settings from.
    _launch(workspace, action, keys, _client(link))


def _launch(workspace: Path, action: str, keys: list[str] | None, c: client.SyncClient,
            auto: bool = False, workflow: str = "", run_name: str = "") -> bool:
    """Run a transfer in a background thread; False if one is running already.

    ``sync`` pushes, then pulls; its keys hold input and result keys together
    (push and pull each ignore the other's). ``run`` pushes the keys, then
    queues ``workflow`` online.
    """
    job = _Job(action, keys or [], auto=auto, workflow=workflow, run_name=run_name)
    with _JOBS_LOCK:
        running = _JOBS.get(str(workspace))
        if running and not running.finished:
            return False
        _JOBS[str(workspace)] = job

    def progress(done, total, rel):
        job.done, job.total, job.current = done, total, rel

    def notice(msg):
        job.notice = msg

    def run():
        try:
            c.notice = notice
            if action == "sync":
                # Inputs first: a result pulled now may come from them later.
                up = c.push(workspace, keys, progress=progress, cancel=job.cancel)
                down = c.pull(workspace, keys, progress=progress, cancel=job.cancel)
                job.report = client.SyncReport(up.transferred + down.transferred,
                                               up.unchanged + down.unchanged,
                                               up.bytes + down.bytes)
            elif action == "run":
                job.report = c.push(workspace, keys, progress=progress, cancel=job.cancel)
                c.start_run(workspace, workflow, run_name)
            else:
                fn = c.push if action == "push" else c.pull
                job.report = fn(workspace, keys, progress=progress, cancel=job.cancel)
        except client.Cancelled:
            job.error = "Cancelled. Pushing or pulling the same items again continues where it stopped."
        except Exception as exc:  # shown on the page, never lost in a thread
            if action == "run" and job.report is not None:
                job.error = f"The cloud run of {workflow} was not started: {exc}"
            else:
                job.error = f"{exc}. Pushing or pulling again continues where it stopped."
        finally:
            job.ended = time.time()
            job.finished = True
            with _STATUS_LOCK:
                _STATUS.pop(str(workspace), None)

    threading.Thread(target=run, daemon=True, name=f"workspace-sync-{action}").start()
    return True


def _watch(workspace: Path, chunk_size: int) -> None:
    """Keep in sync: every half minute, transfer what is new in the chosen
    directions. Ends when the box is cleared or the workspace unlinked."""
    while True:
        prefs, link = client.read_prefs(workspace), client.read_link(workspace)
        if not (prefs["keep_in_sync"] and link):
            return
        job = _JOBS.get(str(workspace))
        if job is None or job.finished:
            check = client.SyncClient(link["url"], link["token"], chunk_size=chunk_size,
                                      give_up_after=10, timeout=30)
            status = _compute_status(workspace, check)
            if not status["error"]:
                up, down = _chosen(status, prefs, pending_only=True)
                if up or down:
                    c = client.SyncClient(link["url"], link["token"], chunk_size=chunk_size)
                    _launch(workspace, "sync", [i.key for i in up + down], c, auto=True)
        time.sleep(_WATCH_INTERVAL)


def _ensure_watcher(workspace: Path) -> None:
    if not client.read_prefs(workspace)["keep_in_sync"]:
        return
    chunk_size = int(_settings()["chunk_mb"] * 1024 * 1024)
    with _JOBS_LOCK:
        running = _WATCHERS.get(str(workspace))
        if running is not None and running.is_alive():
            return
        thread = threading.Thread(target=_watch, args=(workspace, chunk_size), daemon=True,
                                  name="workspace-sync-keep")
        _WATCHERS[str(workspace)] = thread
    thread.start()


@st.fragment(run_every=1.0)
def _job_progress(workspace: Path) -> None:
    """Poll a running transfer; rerun the whole page once it has finished."""
    job = _JOBS.get(str(workspace))
    if job is None or job.finished:
        st.session_state.pop("sync-status", None)
        st.rerun()
        return
    verb = _VERBS[job.action][0]
    what = {"sync": "workspace", "run": job.workflow}.get(job.action, f"{len(job.keys)} item(s)")
    if job.total:
        st.progress(min(job.done / job.total, 1.0),
                    text=f"{verb} {what}: {_size(job.done)} of {_size(job.total)}")
    else:
        st.progress(0.0, text=f"{verb} {what}: comparing files…")
    if job.current:
        st.caption(job.current)
    if job.notice:
        st.warning(job.notice, icon="📡")
    if st.button("Cancel transfer", key="sync-cancel"):
        job.cancel.set()


def _job_result(job: _Job) -> None:
    if job.error:
        st.error(job.error)
    elif job.action == "run" and job.report is not None:
        st.success(f"Started a cloud run of {job.workflow}"
                   + (f" after uploading {len(job.report.transferred)} file(s), "
                      f"{_size(job.report.bytes)}." if job.report.transferred else "."))
    elif job.report is not None:
        r = job.report
        if r.transferred:
            st.success(f"{_VERBS[job.action][1]} {len(r.transferred)} file(s), {_size(r.bytes)}"
                       + (f"; {r.unchanged} already up to date." if r.unchanged else "."))
        elif job.action == "sync":
            st.info("Everything chosen was already up to date.")
        else:
            st.info("Everything selected was already up to date.")


def _load_status(workspace: Path, link: dict) -> dict:
    status = st.session_state.get("sync-status")
    if status and status["workspace"] == str(workspace):
        return status
    c = _client(link, give_up_after=10, timeout=30)
    with st.spinner("Comparing this workspace with the online workspace…"):
        status = _compute_status(workspace, c)
    # The page keeps its own copy: a refresh from the sidebar must not
    # reorder the rows under a selection.
    st.session_state["sync-status"] = status
    return status


def _item_table(items: list[client.Item], key: str) -> list[client.Item]:
    """Show items with a selection column; return the selected ones."""
    df = pd.DataFrame({
        "Name": [i.name for i in items],
        "Location": [str(Path(i.key).parent) if i.kind != "parameters" else "params.json"
                     for i in items],
        "Files": [len(i.files) for i in items],
        "Size": [_size(i.size) for i in items],
        "State": [i.state for i in items],
    })
    event = st.dataframe(df, hide_index=True, width="stretch", key=key,
                         on_select="rerun", selection_mode="multi-row")
    return [items[r] for r in event.selection.rows]


def _transfer_buttons(workspace, link, items, selected, action, busy, pending_states, suffix):
    verb = "Push" if action == "push" else "Pull"
    pending = _pending(items, pending_states)
    col1, col2, _ = st.columns([1, 1, 2])
    if col1.button(f"{verb} selected ({len(selected)})", disabled=busy or not selected,
                   key=f"sync-{action}-selected-{suffix}", width="stretch"):
        _start(workspace, action, [i.key for i in selected], link)
        st.rerun()
    label = "new and changed" if action == "push" else "new and updated"
    if col2.button(f"{verb} all {label} ({len(pending)})", disabled=busy or not pending,
                   key=f"sync-{action}-pending-{suffix}", width="stretch"):
        _start(workspace, action, [i.key for i in pending], link)
        st.rerun()


def _link_form(workspace: Path) -> None:
    st.markdown(
        "Link this workspace to an online workspace to send it input files "
        "too large for the browser (raw files, Bruker `.d` folders) and to "
        "fetch the results back. In the online app, open **Workspace Sync** "
        "and create a sync token."
    )
    with st.form("sync-link"):
        url = st.text_input("Server URL", value=_settings()["public_url"],
                            placeholder="https://example.org/sync")
        token = st.text_input("Sync token", type="password")
        if st.form_submit_button("Link workspace", type="primary"):
            url, token = url.strip(), token.strip()
            if not (url and token):
                st.error("Enter both the server URL and the sync token.")
                return
            try:
                name = client.SyncClient(url, token, give_up_after=0, timeout=20).check()
            except client.SyncError as exc:
                st.error(str(exc))
                return
            client.write_link(workspace, {"url": url, "token": token,
                                          "workspace": name, "uploads": {}})
            _invalidate(workspace)
            st.rerun()


def _set_pref(workspace: Path, workflow: str | None, field_: str, key: str) -> None:
    """Widget callback: store a checkbox in the workspace's sync choices."""
    prefs = client.read_prefs(workspace)
    if workflow is None:
        prefs[field_] = bool(st.session_state[key])
    else:
        prefs["workflows"].setdefault(workflow, {})[field_] = bool(st.session_state[key])
    client.write_prefs(workspace, prefs)
    if prefs["keep_in_sync"]:
        _ensure_watcher(workspace)


def _summary(items: list[client.Item], pending_states: set[str], verb: str) -> str:
    if not items:
        return "none yet"
    waiting = len(_pending(items, pending_states))
    return (f"{len(items)} item(s), {_size(sum(i.size for i in items))}"
            + (f", {waiting} to {verb}" if waiting else ", all in sync"))


def _run_label(run: dict) -> str:
    state = run["status"]
    if state == "queued":
        pos = run.get("queue_position")
        return f"⏳ Queued{f' (position {pos})' if pos else ''}"
    if state == "started":
        step = f": {run['current_step']}" if run.get("current_step") else ""
        return f"⚙️ Running{step}"
    return {"idle": "Not run yet", "finished": "✅ Finished", "canceled": "⏹️ Cancelled",
            "failed": "❌ Failed" + (f": {run['error']}" if run.get("error") else "")
            }.get(state, state)


def _run_upload(workspace: Path, workflow: str, inputs) -> tuple[list, list]:
    """The input items a run of ``workflow`` uses, and those not online yet."""
    needed = client.run_inputs(client.portable_params(workspace, workflow))
    used = [i for i in inputs if i.key in needed]
    return used, _pending(used, _PUSH_PENDING)


def _upload_note(used, missing) -> str:
    if not used:
        return "No input files selected for this run."
    if not missing:
        return f"Nothing to upload: the {len(used)} input item(s) of this run are already online."
    online = len(used) - len(missing)
    return (f"Expected upload: **{_size(sum(i.size for i in missing))}** "
            f"({len(missing)} of {len(used)} input item(s))"
            + (f"; {online} already online." if online else "."))


def _selection_problem(workspace: Path, workflow: str) -> str:
    """Why this workflow's file selections cannot run online, or "" (names that clash)."""
    try:
        params = json.loads(Path(workspace, workflow, "params.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    return sync_runs.selection_problem(Path(workspace, workflow), params)


def _run_view(workspace: Path, link: dict, workflow: str, run: dict, inputs, busy) -> None:
    """One workflow's run in the online workspace, with Run and Stop."""
    active = run["status"] in _RUN_ACTIVE
    col1, col2, col3 = st.columns([3, 1, 1])
    name = f" “{run['run_name']}”" if run.get("run_name") else ""
    col1.markdown(f"☁️ **Cloud run{name}:** {_run_label(run)}")
    if not active:
        col1.caption(_upload_note(*_run_upload(workspace, workflow, inputs)))
    if run["status"] == "started" and run.get("progress"):
        col1.progress(min(float(run["progress"]), 1.0))
    suffix = f"{workspace.name}-{workflow}"
    clash = "" if active else _selection_problem(workspace, workflow)
    if clash:
        col1.error(clash, icon="⚠️")
    if col2.button("▶️ Run on cloud", key=f"sync-run-{suffix}", width="stretch",
                   disabled=active or busy or bool(clash),
                   help="Upload this workflow's inputs, then run it in the online workspace "
                        "with the parameters set here."):
        _start_run(workspace, link, workflow, inputs)
        st.rerun()
    if col3.button("⏹️ Stop", key=f"sync-stop-{suffix}", width="stretch", disabled=not active):
        try:
            _client(link, give_up_after=10, timeout=30).stop_run(workflow)
        except client.SyncError as exc:
            st.error(str(exc))     # kept on screen: no rerun
        else:
            _invalidate(workspace)
            st.rerun(scope="app")
    if run.get("log"):
        with st.expander("Cloud log"):
            st.code("\n".join(run["log"]), language=None)


def _start_run(workspace: Path, link: dict, workflow: str, inputs, name: str = "") -> bool:
    """Upload what the run uses, then queue it; False while a transfer runs."""
    used, _ = _run_upload(workspace, workflow, inputs)
    return _launch(workspace, "run", [i.key for i in used], _client(link), workflow=workflow,
                   run_name=name)


@st.fragment(run_every=3.0)
def _run_live(workspace: Path, link: dict, workflow: str, inputs, busy) -> None:
    """Follow an active run; rerun the page once it has ended."""
    try:
        run = _client(link, give_up_after=5, timeout=15).runs()[workflow]
    except (client.SyncError, KeyError):
        st.caption("☁️ Cloud run: state unknown, retrying…")
        return
    if run["status"] not in _RUN_ACTIVE:
        _invalidate(workspace)
        st.rerun(scope="app")
        return
    _run_view(workspace, link, workflow, run, inputs, busy)


def _workflow_box(workspace, link, prefs, workflow, inputs, results, busy, run=None) -> None:
    label = f"`{workflow}`" if workflow else "Workspace files (outside any workflow)"
    suffix = f"{workspace.name}-{workflow or '_'}"
    with st.container(border=True):
        st.markdown(f"**{label}**")
        col1, col2 = st.columns(2)
        key = f"sync-push-{suffix}"
        col1.checkbox(f"⬆️ Upload inputs ({_summary(inputs, _PUSH_PENDING, 'push')})",
                      value=client.direction_on(prefs, workflow, "push"), key=key,
                      on_change=_set_pref, args=(workspace, workflow, "push", key))
        if workflow:
            key = f"sync-pull-{suffix}"
            col2.checkbox(f"⬇️ Download results ({_summary(results, _PULL_PENDING, 'pull')})",
                          value=client.direction_on(prefs, workflow, "pull"), key=key,
                          on_change=_set_pref, args=(workspace, workflow, "pull", key))
        if run is not None:
            if run["status"] in _RUN_ACTIVE:
                _run_live(workspace, link, workflow, inputs, busy)
            else:
                _run_view(workspace, link, workflow, run, inputs, busy)
        with st.expander("Individual files"):
            if inputs:
                st.markdown("Inputs")
                selected = _item_table(inputs, f"sync-inputs-{suffix}")
                _transfer_buttons(workspace, link, inputs, selected, "push", busy,
                                  _PUSH_PENDING, suffix)
            if results:
                st.markdown("Results")
                selected = _item_table(results, f"sync-results-{suffix}")
                _transfer_buttons(workspace, link, results, selected, "pull", busy,
                                  _PULL_PENDING, suffix)
            if not (inputs or results):
                st.caption("No files yet.")


def _offline_page(workspace: Path) -> None:
    link = client.read_link(workspace)
    if not link:
        _link_form(workspace)
        return

    job = _JOBS.get(str(workspace))
    busy = job is not None and not job.finished
    head, refresh, unlink = st.columns([4, 1, 1])
    head.markdown(f"This workspace is linked to online workspace `{link.get('workspace', '?')}` "
                  f"at {link['url']}.")
    if refresh.button("🔄 Refresh", disabled=busy, width="stretch"):
        _invalidate(workspace)
        st.rerun()
    if unlink.button("Unlink", disabled=busy, width="stretch"):
        client.unlink_workspace(workspace)
        _invalidate(workspace)
        st.rerun()

    prefs = client.read_prefs(workspace)
    _ensure_watcher(workspace)
    if busy:
        _job_progress(workspace)
    elif job is not None:
        _job_result(job)

    status = _load_status(workspace, link)
    if status["error"]:
        st.error(f"The online workspace cannot be reached: {status['error']}")
        return

    up, down = _chosen(status, prefs, pending_only=True)
    col1, col2, _ = st.columns([1, 2, 1])
    if col1.button(f"🔄 Sync now ({len(up) + len(down)})", type="primary", width="stretch",
                   disabled=busy or not (up or down), key="sync-now"):
        _start(workspace, "sync", [i.key for i in up + down], link)
        st.rerun()
    key = f"sync-keep-{workspace.name}"
    col2.checkbox("Keep in sync", value=prefs["keep_in_sync"], key=key,
                  on_change=_set_pref, args=(workspace, None, "keep_in_sync", key),
                  help=f"Every {_WATCH_INTERVAL} s while the app is open, push new or changed "
                       "inputs and pull new or updated results, in the directions ticked below.")
    st.caption(f"States as of {datetime.fromtimestamp(status['at']).strftime('%H:%M:%S')}. "
               "Large files go up in verified chunks; an interrupted transfer continues "
               "where it stopped, also after closing the app.")

    runs = status.get("runs", {})
    workflows = sorted({i.workflow for i in status["inputs"] + status["results"]} | set(runs))
    if not workflows:
        st.info("Nothing to sync yet. Add input files on a workflow's upload page, "
                "or run a workflow online, then refresh.")
    for workflow in workflows:
        _workflow_box(workspace, link, prefs, workflow,
                      [i for i in status["inputs"] if i.workflow == workflow],
                      [i for i in status["results"] if i.workflow == workflow], busy,
                      runs.get(workflow))


def _public_url(cfg: dict) -> str:
    if cfg["public_url"]:
        return cfg["public_url"].rstrip("/")
    try:
        app_url = st.context.url
    except Exception:
        app_url = ""
    origin = "/".join(app_url.split("/")[:3]) if app_url else ""
    return f"{origin}/sync"


def _online_page(workspace: Path) -> None:
    cfg = _settings()
    root = workspace.parent
    st.markdown(
        "Use the desktop app to send large input files (raw files, Bruker `.d` "
        "folders) straight into this workspace and fetch results back. Create "
        "a sync token here, then paste the server URL and the token on the "
        "desktop app's **Workspace Sync** page."
    )
    issued = st.session_state.get("sync-issued")
    if issued and issued["workspace"] == workspace.name:
        col1, col2 = st.columns(2)
        with col1:
            st.text("Server URL")
            st.code(issued["url"], language=None)
        with col2:
            st.text("Sync token")
            st.code(issued["token"], language=None)
        st.caption(
            f"Valid until {datetime.fromtimestamp(issued['expires']).strftime('%Y-%m-%d %H:%M')}. "
            "Anyone with this token can add files to this workspace and download its results."
        )
    col1, col2, _ = st.columns([1, 1, 2])
    if col1.button("Create sync token", type="primary", width="stretch"):
        token, expires = tokens.issue(root, workspace.name, cfg["token_ttl_hours"])
        st.session_state["sync-issued"] = {
            "workspace": workspace.name, "token": token,
            "expires": expires, "url": _public_url(cfg),
        }
        st.rerun()
    active = tokens.active_count(root, workspace.name)
    if col2.button(f"Revoke all tokens ({active})", disabled=not active, width="stretch"):
        tokens.revoke(root, workspace.name)
        st.session_state.pop("sync-issued", None)
        st.rerun()


def render_sync_page() -> None:
    st.title("🔄 Workspace Sync")
    if not sync_enabled():
        st.info("Workspace sync is not enabled for this app.")
        return
    workspace = Path(st.session_state.workspace)
    if st.session_state.location == "online":
        _online_page(workspace)
    else:
        _offline_page(workspace)


_PAGE = "content/workspace_sync.py"


# The sidebar panels are fragments that redraw themselves every few seconds
# from in-memory state. They never rerun the whole app: a page that keeps a
# result only for the run in which its button was pressed would lose it.


def _sidebar_transfer(job: _Job) -> None:
    verb = _VERBS[job.action][0]
    if job.total:
        st.progress(min(job.done / job.total, 1.0),
                    text=f"{verb}: {_size(job.done)} of {_size(job.total)}")
    else:
        st.progress(0.0, text=f"{verb}: comparing files…")
    if job.notice:
        st.caption(f"📡 {job.notice}")
    elif job.current:
        st.caption(Path(job.current).name)
    if st.button("Cancel", key="sync-sidebar-cancel", width="stretch"):
        job.cancel.set()


def _sidebar_summary(workspace: Path, link: dict, status: dict | None, prefs: dict) -> None:
    job = _JOBS.get(str(workspace))
    if status is None:
        st.caption("Checking the online workspace…")
    elif status["error"]:
        st.caption("⚠️ The online workspace cannot be reached.")
    else:
        up, down = (len(x) for x in _chosen(status, prefs, pending_only=True))
        if up or down:
            st.markdown(f"⬆️ {up} to push · ⬇️ {down} to pull")
        else:
            st.markdown("✅ Up to date")
        for workflow, run in status.get("runs", {}).items():
            if run["status"] in _RUN_ACTIVE:
                st.caption(f"☁️ `{workflow}`: {_run_label(run)}")
        st.caption(f"Checked {datetime.fromtimestamp(status['at']).strftime('%H:%M')}")
    if job is not None and job.error:
        st.caption(f"⚠️ Last transfer stopped: {job.error.split('. ')[0]}.")
    elif job is not None and job.report is not None and job.report.transferred:
        verb = "uploaded" if job.action == "run" else _VERBS[job.action][1].lower()
        st.caption(f"Last: {verb} {len(job.report.transferred)} "
                   f"file(s), {_size(job.report.bytes)}"
                   + (" (kept in sync)" if job.auto else "")
                   + (f" for an online run of `{job.workflow}`" if job.action == "run" else ""))
    if prefs["keep_in_sync"]:
        st.caption(f"🔁 Keeping in sync every {_WATCH_INTERVAL} s")
    ready = status is not None and not status["error"]
    if st.button("🔄 Sync", key="sync-sidebar-sync", type="primary", width="stretch",
                 help="Push new or changed inputs and pull new or updated results, "
                      "for the workflows and directions chosen on the sync page.",
                 disabled=not ready):
        up, down = _chosen(status, prefs)
        _start(workspace, "sync", [i.key for i in up + down], link)
        st.rerun(scope="fragment")


@st.fragment(run_every=3.0)
def _sidebar_panel(workspace: Path, link: dict) -> None:
    """Offline: link state, pending items, cloud runs and transfers."""
    prefs = client.read_prefs(workspace)
    _ensure_watcher(workspace)
    job = _JOBS.get(str(workspace))
    if job is not None and not job.finished:
        _sidebar_transfer(job)
        return
    with _STATUS_LOCK:
        status = _STATUS.get(str(workspace))
    # Follow a cloud run more closely than the files.
    running = status is not None and any(
        r["status"] in _RUN_ACTIVE for r in status.get("runs", {}).values())
    max_age = 10 if running else _STATUS_MAX_AGE
    if status is None or time.time() - status["at"] > max_age:
        _refresh_in_background(workspace, link)
    _sidebar_summary(workspace, link, status, prefs)


@st.fragment(run_every=5.0)
def _online_panel(workspace: Path) -> None:
    """Online: whether a desktop app is linked, and the uploads arriving."""
    uploads = sync_config.incoming(workspace.parent, workspace.name)
    linked = tokens.active_count(workspace.parent, workspace.name)
    active = [u for u in uploads if u["active"]]
    if active:
        done = sum(u["offset"] for u in active)
        total = sum(u["length"] for u in active)
        st.progress(min(done / total, 1.0) if total else 0.0,
                    text=f"Receiving: {_size(done)} of {_size(total)}")
        st.caption(", ".join(Path(u["path"]).name for u in active))
    elif linked:
        st.caption(f"🔗 Desktop app linked ({linked} token{'s' if linked > 1 else ''})")
    else:
        st.caption("Send large files from the desktop app and fetch the results there.")
    paused = len(uploads) - len(active)
    if paused:
        st.caption(f"⏸️ {paused} upload(s) paused until the desktop app continues them.")


def render_sync_sidebar() -> None:
    """The sidebar's sync status and its entry to the Workspace Sync page."""
    if not sync_enabled():
        return
    workspace = Path(st.session_state.workspace)
    if st.session_state.location == "online":
        linked = tokens.active_count(workspace.parent, workspace.name)
        with st.expander("**Workspace Sync**", icon=":material/sync:", expanded=bool(linked)):
            _online_panel(workspace)
            st.page_link(_PAGE, label="Open sync" if linked else "Link desktop app",
                         icon="🔄" if linked else "🔗")
        return
    link = client.read_link(workspace)
    with st.expander("**Workspace Sync**", icon=":material/sync:", expanded=True):
        if not link:
            st.caption("Not linked to an online workspace.")
            st.page_link(_PAGE, label="Link workspace", icon="🔗")
            return
        # Online workspace names are UUIDs; the start tells them apart.
        st.caption(f"🔗 Linked to `{link.get('workspace', '?')[:8]}`")
        _sidebar_panel(workspace, link)
        st.page_link(_PAGE, label="Open sync", icon="📋")


# -- Run page -----------------------------------------------------------------

_HERE, _ONLINE = "This computer", "Online workspace"


def render_run_choice(workflow_dir: Path, name_key: str = "", save_parameters=None) -> bool:
    """On a workflow's Run page, offer to run it in the linked online workspace.

    Shown offline only, for a linked workspace and a workflow listed in
    ``workspace_sync.workflows``. Returns True when the user chose the online
    workspace, so the caller leaves out its own Start button. ``name_key`` is
    the session key of the run name typed on the page (multi-run workflows).
    ``save_parameters`` writes the page's parameters to params.json, which the
    online run is started with; it is called when the user starts it.
    """
    if st.session_state.get("location") != "local" or not sync_enabled():
        return False
    workflow_dir = Path(workflow_dir)
    workspace, workflow = workflow_dir.parent, workflow_dir.name
    if workflow not in _settings()["workflows"]:
        return False
    link = client.read_link(workspace)
    if not link:
        return False
    where = st.radio(
        "Run on", [_HERE, _ONLINE], horizontal=True, key=f"sync-run-where-{workflow}",
        help=f"{_ONLINE}: upload the input files this run uses to the linked workspace "
             f"`{link.get('workspace', '?')[:8]}` and run it there. Its results come back "
             "with the next sync.")
    if where != _ONLINE:
        return False
    _ensure_watcher(workspace)
    _run_panel(workspace, link, workflow, name_key, save_parameters)
    return True


def _run_transfer(job: _Job, workflow: str) -> None:
    what = "Uploading the inputs of this run" if (job.action, job.workflow) == ("run", workflow) \
        else "Waiting for a sync to finish"
    if job.total:
        st.progress(min(job.done / job.total, 1.0),
                    text=f"{what}: {_size(job.done)} of {_size(job.total)}")
    else:
        st.progress(0.0, text=f"{what}: comparing files…")
    if job.notice:
        st.warning(job.notice, icon="📡")
    elif job.current:
        st.caption(job.current)
    if st.button("Cancel upload", key="sync-run-cancel"):
        job.cancel.set()


@st.fragment(run_every=3.0)
def _run_panel(workspace: Path, link: dict, workflow: str, name_key: str,
               save_parameters=None) -> None:
    """The online counterpart of the Run page's controls."""
    job = _JOBS.get(str(workspace))
    if job is not None and not job.finished:
        _run_transfer(job, workflow)
        return
    if job is not None and job.error and (job.action, job.workflow) == ("run", workflow):
        st.error(job.error)
    with _STATUS_LOCK:
        status = _STATUS.get(str(workspace))
    if status is None or time.time() - status["at"] > 10:
        _refresh_in_background(workspace, link)
    if status is None:
        st.caption("Checking the online workspace…")
        return
    if status["error"]:
        st.error(f"The online workspace cannot be reached: {status['error']}")
        return
    run = status.get("runs", {}).get(workflow)
    if run is None:
        st.warning("The online workspace does not offer this workflow.")
        return

    active = run["status"] in _RUN_ACTIVE
    if not active:
        used, missing = _run_upload(workspace, workflow, status["inputs"])
        st.info(_upload_note(used, missing), icon="⬆️")
        if missing:
            st.caption("The upload goes in verified chunks and continues where it stopped "
                       "if the connection drops, also after closing the app.")
        clash = _selection_problem(workspace, workflow)
        if clash:
            st.error(clash, icon="⚠️")
        if st.button("Start Workflow online", type="primary", width="stretch",
                     key=f"sync-run-start-{workflow}", disabled=bool(clash)):
            # The online run takes its parameters from params.json: a failed
            # save (already reported) would start it with the stored ones.
            if save_parameters is None or save_parameters() is not False:
                name = st.session_state.pop(name_key, "") if name_key else ""
                _start_run(workspace, link, workflow, status["inputs"], name)
                st.rerun(scope="fragment")
    elif st.button("Stop Workflow", type="primary", width="stretch",
                   key=f"sync-run-stop-{workflow}"):
        try:
            _client(link, give_up_after=10, timeout=30).stop_run(workflow)
        except client.SyncError as exc:
            st.error(str(exc))     # kept on screen: no rerun
        else:
            with _STATUS_LOCK:
                _STATUS.pop(str(workspace), None)
            st.rerun(scope="fragment")

    if run["status"] != "idle":
        name = f" “{run['run_name']}”" if run.get("run_name") else ""
        st.markdown(f"☁️ **Online run{name}:** {_run_label(run)}")
        if run["status"] == "started" and run.get("progress"):
            st.progress(min(float(run["progress"]), 1.0))
    if run["status"] == "finished":
        results = _pending([i for i in status["results"] if i.workflow == workflow],
                           _PULL_PENDING)
        if results:
            prefs = client.read_prefs(workspace)
            how = ("Keep in sync downloads them shortly" if prefs["keep_in_sync"]
                   and client.direction_on(prefs, workflow, "pull") else "not downloaded yet")
            col1, col2 = st.columns([3, 1])
            col1.caption(f"{len(results)} result file(s) online, "
                         f"{_size(sum(i.size for i in results))}: {how}.")
            if col2.button("⬇️ Download", key=f"sync-run-pull-{workflow}", width="stretch"):
                _launch(workspace, "pull", [i.key for i in results], _client(link))
                st.rerun(scope="fragment")
        else:
            st.caption("The results are on this computer.")
    if run["status"] != "idle" and run.get("log"):
        st.code("\n".join(run["log"]), language=None)
