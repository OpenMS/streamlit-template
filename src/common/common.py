import os
import sys
import uuid
import json
import time
import psutil
import shutil
import logging

import pandas as pd
import streamlit as st

from typing import Any
from pathlib import Path, PurePosixPath
from streamlit.components.v1 import html

import subprocess

try:
    import tkinter  # noqa: F401  (the dialogs run in a child process)

    TK_AVAILABLE = True
except ImportError:
    TK_AVAILABLE = False

from src.common.developer import render_developer_toggle
from src.workflow import linked_folders
from src.common.other_apps import render_other_apps_sidebar
from src.common.captcha_ import captcha_control, consent_control
from src.common.download_tracking import tracker_script, tracking_enabled
from src.common.admin import (
    is_admin_configured,
    verify_admin_password,
    demo_exists,
    save_workspace_as_demo,
)

logger = logging.getLogger(__name__)

# Detect system platform
OS_PLATFORM = sys.platform


def native_dialog_available() -> bool:
    """Native pickers require Tk and a desktop display, not just local mode."""
    return TK_AVAILABLE and (OS_PLATFORM != "linux" or bool(os.environ.get("DISPLAY")))


# Demo and example files are symlinked on Linux to save space. An AppImage
# mounts the app under a new path on every launch, so links into it would
# dangle after a restart; it copies them instead.
LINK_EXAMPLE_FILES = OS_PLATFORM == "linux" and "APPIMAGE" not in os.environ

# Default legal/GDPR page links. These point to the centrally maintained
# official OpenMS pages. Forks that self-host should override them via the
# "legal_links" key in settings.json (an Impressum must name the actual
# operator). The defaults live here too — not only in settings.json — so that
# downstream apps built from an older settings.json without a "legal_links"
# key still inherit working legal links by default.
DEFAULT_LEGAL_LINKS = {
    "impressum": "https://openms.de/impressum",
    "privacy": "https://openms.de/privacy",
    "terms": "https://openms.de/terms",
}


def get_legal_links() -> dict[str, str]:
    """
    Return the legal page URLs (Impressum, Privacy Policy, Terms of Use).

    Values from the "legal_links" object in settings.json override the
    built-in OpenMS defaults. Empty override values are ignored so a blank
    entry can't erase a default.

    Returns:
        dict[str, str]: Mapping of "impressum", "privacy" and "terms" to URLs.
    """
    overrides = (
        st.session_state.settings.get("legal_links", {})
        if "settings" in st.session_state
        else {}
    )
    return {**DEFAULT_LEGAL_LINKS, **{k: v for k, v in overrides.items() if v}}


# The OpenMS logo is used for every branding image a settings.json does not set.
DEFAULT_LOGO = "assets/openms_transparent_bg_logo.svg"


def get_branding(theme: str | None = None) -> dict[str, str]:
    """
    Return the images that brand the app for the active light or dark theme.

    The optional "branding" object in settings.json sets them:

      * "page_icon": the browser tab icon (one image; the tab ignores the theme),
      * "logo": the image at the top of the sidebar,
      * "logo_icon": the smaller image shown when the sidebar is collapsed,
      * "app_icon": an icon for the app's own pages to use, e.g. next to a
        title (the template shows it nowhere itself; it is also the default
        "logo_icon"),
      * "logo_size": "small", "medium" (default) or "large"; a wide logo with
        the app name in it reads better at "large".

    Each of "logo", "logo_icon" and "app_icon" is either one path or an object
    {"light": path, "dark": path}. Anything not set, or set to an empty value,
    falls back to the OpenMS logo. A "logo_icon" that is not set follows
    "app_icon", then "logo".

    Args:
        theme (str | None): "light" or "dark". None reads the active theme
            from st.context, which is unknown before the first rerun; the light
            images are used then.

    Returns:
        dict[str, str]: The paths for "page_icon", "logo", "logo_icon" and
            "app_icon", and the "logo_size".
    """
    if theme is None:
        try:
            theme = st.context.theme.type
        except Exception:
            theme = None
    theme = "dark" if theme == "dark" else "light"
    branding = (
        st.session_state.settings.get("branding", {})
        if "settings" in st.session_state
        else {}
    ) or {}

    def pick(key: str) -> str:
        value = branding.get(key)
        if isinstance(value, dict):
            value = value.get(theme) or value.get("light") or value.get("dark")
        return value or ""

    logo = pick("logo") or DEFAULT_LOGO
    app_icon = pick("app_icon") or logo
    return {
        "page_icon": pick("page_icon") or DEFAULT_LOGO,
        "logo": logo,
        "logo_icon": pick("logo_icon") or app_icon,
        "app_icon": app_icon,
        "logo_size": branding.get("logo_size")
        if branding.get("logo_size") in ("small", "medium", "large")
        else "medium",
    }


def is_safe_workspace_name(name: str) -> bool:
    """
    Check if a workspace name is safe (no path traversal characters).

    Args:
        name: The workspace name to validate.

    Returns:
        bool: True if safe, False if contains path separators or parent references.
    """
    if not name:
        return False
    # Reject path separators and parent directory references
    return "/" not in name and "\\" not in name and name not in ("..", ".")


def local_workspaces_dir(settings: dict) -> Path:
    """
    Resolve the directory holding workspaces in local mode.

    ``LOCAL_WORKSPACES_DIR`` wins when set, so a desktop launcher (the
    Electron shell) can keep workspaces in the user profile instead of next
    to a read-only install folder. Otherwise ``workspaces_dir`` from
    settings.json is used, falling back to the parent directory.
    """
    override = os.environ.get("LOCAL_WORKSPACES_DIR")
    if override:
        return Path(override)
    if settings.get("workspaces_dir"):
        return Path(
            settings["workspaces_dir"], "workspaces-" + settings["repository-name"]
        )
    return Path("..")


def get_demo_source_dirs() -> list[Path]:
    """
    Get list of demo workspace source directories from settings.

    Supports both legacy 'source_dir' (string) and new 'source_dirs' (array) formats.
    Non-existent directories are silently skipped.

    Returns:
        list[Path]: List of existing source directory paths.
    """
    settings = st.session_state.get("settings", {})
    demo_config = settings.get("demo_workspaces", {})

    if not demo_config.get("enabled", False):
        return []

    # Support both source_dirs (array) and source_dir (string) for backward compatibility
    if "source_dirs" in demo_config:
        dirs = demo_config["source_dirs"]
        if isinstance(dirs, str):
            dirs = [dirs]
    elif "source_dir" in demo_config:
        dirs = [demo_config["source_dir"]]
    else:
        dirs = ["example-data/workspaces"]

    # Return only existing directories
    return [Path(d) for d in dirs if Path(d).exists()]


def get_available_demo_workspaces() -> list[str]:
    """
    Get a list of available demo workspaces from all configured source directories.

    When the same demo name exists in multiple directories, the first occurrence wins.

    Returns:
        list[str]: List of unique demo workspace names.
    """
    seen = set()
    demos = []

    for source_dir in get_demo_source_dirs():
        for p in source_dir.iterdir():
            if p.is_dir() and p.name not in seen:
                seen.add(p.name)
                demos.append(p.name)

    return demos


def find_demo_workspace_path(demo_name: str) -> Path | None:
    """
    Find the source path for a demo workspace by searching all configured directories.

    Directories are searched in order; the first match is returned.

    Args:
        demo_name: Name of the demo workspace to find.

    Returns:
        Path to the demo workspace, or None if not found or name is unsafe.
    """
    # Validate against path traversal attacks
    if not is_safe_workspace_name(demo_name):
        return None

    for source_dir in get_demo_source_dirs():
        demo_path = source_dir / demo_name
        if demo_path.exists() and demo_path.is_dir():
            return demo_path
    return None


# Demo files at least this large are linked, smaller ones copied: the small
# ones are the settings, indexes and lists an app writes in place (params.json,
# a SQLite cache index, external_files.txt), which a link would write back into
# the demo every visitor shares. The large ones are the data (mzML, parquet,
# FASTA) that make copying a workspace slow.
LINK_MIN_BYTES = 1024 * 1024


def _seed_file(item: Path, target_item: Path) -> None:
    """Copy a small file or a settings file, link everything else."""
    if (
        item.name == "params.json"
        or item.suffix == ".ini"
        or item.stat().st_size < LINK_MIN_BYTES
    ):
        # Copy config files so they can be modified independently. copy2
        # keeps the modification time, which result caches key on.
        shutil.copy2(item, target_item)
    else:
        target_item.symlink_to(item.resolve())


def _symlink_tree(source: Path, target: Path, link_folders=()) -> None:
    """
    Recursively create directory structure and symlink files from source to target.

    Creates real directories but symlinks individual files, allowing users to
    add new files to workspace directories without affecting the original.
    params.json, .ini files and every file smaller than ``LINK_MIN_BYTES`` are
    copied instead of symlinked so they can be modified independently.

    A folder whose path relative to ``source`` matches one of the glob
    patterns in ``link_folders`` (``demo_workspaces.link_folders`` in
    settings.json, such as ``cache/files/*``) is linked whole: one link
    however many files it holds. Code that writes into such a folder must
    call ``src.workflow.linked_folders.own_folder`` first.

    Args:
        source: Source directory path.
        target: Target directory path.
        link_folders: Glob patterns of the folders linked whole.
    """
    source = Path(source)
    target = Path(target)

    def fail(error: OSError) -> None:
        # A folder that cannot be listed must not yield a workspace without it
        raise error

    # followlinks: a linked folder in the demo becomes a real folder too, so
    # its small files are copies a workspace can change
    for root, dirs, files in os.walk(source, onerror=fail, followlinks=True):
        rel = Path(root).relative_to(source)
        Path(target, rel).mkdir(parents=True, exist_ok=True)
        for name in list(dirs):
            if linked_folders.matches(PurePosixPath(rel.as_posix(), name), link_folders):
                dirs.remove(name)
                Path(target, rel, name).symlink_to(
                    Path(root, name).resolve(), target_is_directory=True
                )
        for name in files:
            _seed_file(Path(root, name), Path(target, rel, name))


def demo_link_folders() -> list:
    """The folders of a demo a new workspace links whole (``demo_workspaces.link_folders``)."""
    settings = st.session_state.get("settings", {})
    return list(settings.get("demo_workspaces", {}).get("link_folders", []))


def copy_demo_workspace(demo_name: str, target_path: Path) -> bool:
    """
    Copy a demo workspace to the target path.

    On Linux, creates symlinks to demo files instead of copying them.
    On other platforms, copies files normally.

    Searches all configured source directories for the demo (first match wins).
    The workspace is built in a folder beside the target and renamed to it
    when complete, so a workspace that was being built when a server stopped
    is never taken for a finished one (``page_setup`` seeds only a workspace
    that does not exist yet). A workspace that exists with content when the
    new one is complete is kept, never replaced.

    Args:
        demo_name: Name of the demo workspace to copy.
        target_path: Destination path for the workspace.

    Returns:
        bool: True if copy was successful, False otherwise.
    """
    demo_path = find_demo_workspace_path(demo_name)

    if demo_path is None:
        return False

    target_path = Path(target_path)
    staging = target_path.with_name(f"{target_path.name}.seeding-{uuid.uuid4().hex[:8]}")
    started = time.monotonic()
    try:
        # Use symlinks on Linux for efficiency (not in an AppImage)
        if LINK_EXAMPLE_FILES:
            _symlink_tree(demo_path, staging, demo_link_folders())
        else:
            shutil.copytree(demo_path, staging)
        try:
            # Fails when the target exists with content: another session set
            # it up meanwhile, and that workspace (and what its user added
            # since) is kept. An empty folder is replaced.
            os.rename(staging, target_path)
        except OSError:
            if not target_path.is_dir():
                raise
            if not any(target_path.iterdir()):
                # Windows refuses to rename onto an empty folder too
                target_path.rmdir()
                os.rename(staging, target_path)
            else:
                shutil.rmtree(staging, ignore_errors=True)
                return True
    except Exception:
        logger.exception("Could not set up workspace %s from demo %s",
                         target_path.name, demo_name)
        shutil.rmtree(staging, ignore_errors=True)
        return False
    logger.info("Workspace %s set up from demo %s in %.1f s",
                target_path.name, demo_name, time.monotonic() - started)
    return True


def new_workspace_demo() -> str | None:
    """
    The demo workspace a new workspace starts from, or None.

    Set by ``demo_workspaces.new_workspace`` in settings.json (for example
    ``"default"``). Without it, or when that demo does not exist, a new
    workspace starts empty.
    """
    settings = st.session_state.get("settings", {})
    name = settings.get("demo_workspaces", {}).get("new_workspace")
    if not name or find_demo_workspace_path(name) is None:
        return None
    return name


def seed_new_workspace(workspace: Path, location: str) -> None:
    """
    Fill a workspace that does not exist yet from ``new_workspace_demo()``.

    Online, every new workspace gets the demo's content. Locally, the
    ``default`` workspace does, and every other demo missing beside it is
    added under its own name. Large files are linked rather than copied
    (``copy_demo_workspace``), so a new visitor does not wait while hundreds
    of megabytes of example data are copied.

    Args:
        workspace: The workspace directory, which does not exist yet.
        location: ``"online"`` or ``"local"``.
    """
    demo = new_workspace_demo()
    if demo is None:
        return
    if location == "online":
        copy_demo_workspace(demo, workspace)
    elif workspace.name == "default":
        copy_demo_workspace(demo, workspace)
        for other in get_available_demo_workspaces():
            target = Path(workspace.parent, other)
            if other != demo and not target.exists():
                copy_demo_workspace(other, target)


def monitor_hardware():
    """
    Display CPU and RAM of the machine running this Streamlit process.

    Gated by the caller on where the workflows actually run, not on
    `online_deployment`: in Kubernetes psutil here reports a Streamlit pod that
    does no work, and an idle 2Gi container shown while a 64Gi worker saturates
    is worse than showing nothing. In the single-container images - the full
    one under docker-compose, and `Dockerfile_simple`, which has no queue at
    all - this process and the workflows share a machine and these are the only
    numbers that expander has. See `health.queue_workers_are_remote()`.
    """
    cpu_progress = psutil.cpu_percent(interval=None) / 100
    ram_progress = 1 - psutil.virtual_memory().available / psutil.virtual_memory().total

    st.text(f"Ram ({ram_progress * 100:.2f}%)")
    st.progress(ram_progress)

    st.text(f"CPU ({cpu_progress * 100:.2f}%)")
    st.progress(cpu_progress)

    st.caption(f"Last fetched at: {time.strftime('%H:%M:%S')}")


def monitor_queue():
    """Display queue metrics in sidebar (online mode only)"""
    try:
        from src.workflow.health import get_queue_metrics

        metrics = get_queue_metrics()
        if not metrics.get("available", False):
            return

        st.markdown("---")
        st.markdown("**Queue Status**")

        total_workers = metrics.get("total_workers", 0)
        busy_workers = metrics.get("busy_workers", 0)
        queued_jobs = metrics.get("queued_jobs", 0)

        col1, col2 = st.columns(2)
        col1.metric(
            "Workers",
            f"{busy_workers}/{total_workers}",
            help="Busy workers / Total workers"
        )
        col2.metric(
            "Queued",
            queued_jobs,
            help="Jobs waiting in queue"
        )

        # Utilization progress bar
        if total_workers > 0:
            utilization = busy_workers / total_workers
            st.progress(utilization, text=f"{int(utilization * 100)}% utilized")

        # Warning if queue is backing up
        if queued_jobs > total_workers * 2 and total_workers > 0:
            st.warning(f"High queue depth: {queued_jobs} jobs waiting")

        st.caption(f"Last fetched at: {time.strftime('%H:%M:%S')}")

    except Exception:
        pass  # Silently fail if queue not available


def monitor_storage():
    """
    Display shared storage status in sidebar.

    Reads Redis and nothing else. The workspace volume is a shared NFS mount
    online, and its failure mode is a hang rather than an error: a `stat` on a
    `hard` mount that has wedged blocks in uninterruptible sleep and cannot be
    killed, so a panel re-reading it on every rerun would accumulate unkillable
    threads - this indicator would become the very hang it exists to report.
    The mount is touched by the rq-worker readiness probe instead, which
    publishes a per node heartbeat whose Redis TTL is the liveness mechanism.

    Renders nothing where no node publishes a heartbeat at all - local mode,
    docker-compose, apptainer - because a red tick for a mechanism that is not
    deployed is a false alarm pointing at the wrong layer.
    """
    try:
        from src.workflow.health import get_storage_status

        status = get_storage_status()
        if not status:
            return

        state = status.get("state", "unknown")
        nodes = status.get("nodes") or []
        stale = status.get("stale_nodes") or []
        departed = status.get("departed_nodes") or []

        st.markdown("---")
        st.markdown("**Storage Status**")

        if state == "connected":
            st.markdown(":green[Connected]")
            st.caption(
                f"{len(nodes)} node{'' if len(nodes) == 1 else 's'} reporting a "
                "healthy shared volume."
            )
            if departed:
                # A worker that moved or stopped, not a mount fault: it stops
                # being listed once its registration expires.
                st.caption(
                    f"{', '.join(departed)} stopped reporting: its worker moved "
                    "or stopped."
                )
        elif state == "degraded":
            # The case per node heartbeats exist for. Collapsing them would
            # show green here, because a healthy node is still reporting.
            st.markdown(":orange[Degraded]")
            st.caption(
                f"{', '.join(stale)} stopped confirming the shared volume. "
                "Workflows running there may be stalled; other nodes are fine."
            )
        elif state == "unreachable":
            st.markdown(":red[Unreachable]")
            st.caption(
                "No node has confirmed the shared volume recently. Running "
                "workflows may be stalled and new results may not appear."
            )
        else:
            # Redis is down, which says nothing about the mount. Showing this as
            # unreachable storage would send an operator to the wrong layer.
            st.markdown(":gray[Unknown]")
            st.caption("Cannot reach the queue, so storage status is unknown.")

        st.caption(f"Last fetched at: {time.strftime('%H:%M:%S')}")

    except Exception:
        # Never break the sidebar over an indicator, but never swallow it in
        # silence either: a broken indicator that renders nothing is
        # indistinguishable from a deployment that has no shared storage.
        logger.exception("Could not render the shared storage indicator")


def render_resource_utilization():
    """
    Render the sidebar's "Resource Utilization" expander.

    Extracted from `render_sidebar()` so the choice of panels is reachable
    without standing up a whole session (tests/test_sidebar_monitors.py).

    Which panels apply is a question about the deployment, and the three
    answers do not line up with `online_deployment`:

    - Kubernetes: the queue and the shared volume are what a user's job waits
      on, and psutil here would describe a Streamlit pod that runs nothing.
    - Full image under docker/docker-compose: one container runs Redis, the RQ
      workers and Streamlit, so all three panels describe the same machine.
    - `Dockerfile_simple`: `online_deployment` is baked true but there is no
      Redis and no queue, so the psutil panel is the only content there is.
      Gating it on `online_deployment` left the expander empty.
    """
    with st.expander("**Resource Utilization**", icon=":material/monitoring:"):
        _resource_panels()


@st.fragment
def _resource_panels():
    """
    The panels of the "Resource Utilization" expander, refreshed by a button.

    They update on every rerun of the page and when the button reruns just this
    fragment. They used to rerun themselves with `run_every=5`, which crashed
    online pages with "Bad 'setIn' index": a timer that fired as the user
    switched pages sent its rerun tagged with the page being left, the server
    ran it after the new page, and the browser took it for a page change,
    cleared the page and then received the panel's elements for a sidebar it
    no longer had. The window is one network round trip, so it showed online
    and not locally.
    """
    from src.workflow.health import get_queue_metrics, queue_workers_are_remote

    st.button(
        "Refresh", icon=":material/refresh:", key="resource-utilization-refresh",
        type="tertiary", help="Fetch the current numbers",
    )
    # `{}` means "no queue in this deployment" - the same distinction
    # get_queue_metrics() already draws for the metrics themselves.
    metrics = get_queue_metrics()
    if metrics:
        monitor_queue()
        monitor_storage()
    # Short-circuited on `available`: an unreachable queue is not evidence
    # that the workers are elsewhere, and this saves the second round trip
    # in exactly the case where Redis is slow to answer.
    if not (metrics.get("available") and queue_workers_are_remote()):
        monitor_hardware()


def load_params(default: bool = False) -> dict[str, Any]:
    """
    Load parameters from a JSON file and return a dictionary containing them.

    If a 'params.json' file exists in the workspace, load the parameters from there.
    Otherwise, load the default parameters from 'default-parameters.json'.

    Additionally, check if any parameters have been modified by the user during the current session
    and update the values in the parameter dictionary accordingly. Also make sure that all items from
    the parameters dictionary are accessible from the session state as well.

    Args:
        default (bool): Load default parameters. Defaults to True.

    Returns:
        dict[str, Any]: A dictionary containing the parameters.
    """

    # Check if workspace is enabled. If not, load default parameters.
    if not st.session_state.settings["enable_workspaces"]:
        default = True

    # Construct the path to the parameter file
    path = Path(st.session_state.workspace, "params.json")

    # Load the parameters from the file, or from the default file if the parameter file does not exist
    if path.exists() and not default:
        with open(path, "r", encoding="utf-8") as f:
            params = json.load(f)
    else:
        with open("default-parameters.json", "r", encoding="utf-8") as f:
            params = json.load(f)

    # Return the parameter dictionary
    return params


def save_params(params: dict[str, Any]) -> None:
    """
    Save the given dictionary of parameters to a JSON file.

    If a 'params.json' file already exists in the workspace, overwrite it with the new parameters.
    Otherwise, create a new 'params.json' file in the workspace directory and save the parameters there.

    Additionally, check if any parameters have been modified by the user during the current session
    and update the values in the parameter dictionary accordingly.

    This function should be run at the end of each page, if the parameters dictionary has been modified directly.
    Note that session states with the same keys will override any direct changes!

    Args:
        params (dict[str, Any]): A dictionary containing the parameters to be saved.

    Returns:
        dict[str, Any]: Updated parameters.
    """

    # Check if the workspace is enabled and if a 'params.json' file exists in the workspace directory
    if not st.session_state.settings["enable_workspaces"]:
        return

    # Update the parameter dictionary with any modified parameters from the current session
    for key, value in st.session_state.items():
        if key in params.keys():
            params[key] = value

    # Save the parameter dictionary to a JSON file in the workspace directory
    path = Path(st.session_state.workspace, "params.json")
    with open(path, "w", encoding="utf-8") as outfile:
        json.dump(params, outfile, indent=4)

    return params


THEME_CSS = Path(__file__).with_name("theme.css")
_DARK_MEDIA = "@media (prefers-color-scheme: dark)"


def theme_css(css: str, dark: bool) -> str:
    """Resolve the dark-scheme blocks of a style sheet for the active theme.

    The style sheet writes its dark variants as
    ``@media (prefers-color-scheme: dark) { ... }``. That media query follows
    the operating system, but users can pick the other theme in the app menu,
    so page_setup() resolves the blocks for the theme Streamlit reports: kept
    (unwrapped) for the dark theme, removed for the light one.
    """
    out, i = [], 0
    while True:
        start = css.find(_DARK_MEDIA, i)
        if start < 0:
            out.append(css[i:])
            return "".join(out)
        out.append(css[i:start])
        open_brace = css.index("{", start)
        depth, j = 1, open_brace + 1
        while depth:
            depth += {"{": 1, "}": -1}.get(css[j], 0)
            j += 1
        if dark:
            out.append(css[open_brace + 1 : j - 1])
        i = j


THEME_STYLE_ID = "openms-theme-css"


def apply_theme_css() -> None:
    """Add the layout part of the OpenMS theme (src/common/theme.css) to the page.

    The style sheet goes into the page twice. Inline, so the first render is
    styled. And as a ``<style>`` in the document head, which outlives the page:
    when the user opens another page in the menu, Streamlit removes the old
    page's elements before the new page has drawn its own, and without the copy
    in the head the page would show Streamlit's own look for that moment.
    """
    try:
        dark = st.context.theme.type == "dark"
    except Exception:
        dark = False
    try:
        css = theme_css(THEME_CSS.read_text(encoding="utf-8"), dark)
    except OSError:
        return
    # "</" would end the script element early.
    css_js = json.dumps(css).replace("</", "<\\/")
    style_id = json.dumps(THEME_STYLE_ID)
    st.html(
        f"<style>{css}</style><script>(function(){{"
        f"var d=document,s=d.getElementById({style_id});"
        f"if(!s){{s=d.createElement('style');s.id={style_id};d.head.appendChild(s);}}"
        f"s.textContent={css_js};}})();</script>",
        unsafe_allow_javascript=True,
    )


def page_setup(page: str = "", captcha: bool = True) -> dict[str, Any]:
    """
    Set up the Streamlit page configuration and determine the workspace for the current session.

    This function should be run at the start of every page for setup and to get the parameters dictionary.

    Args:
        page (str, optional): The name of the current page, by default "".
        captcha (bool, optional): Online, ask for the captcha before the
            page is drawn, once per session. Pages that only explain the app
            (Quick Start, Documentation) pass False, so they open without it;
            the workflow pages keep it. The tracking consent does not depend
            on it: online, every page asks for it until the visitor answered.

    Returns:
        dict[str, Any]: A dictionary containing the parameters loaded from the parameter file.
    """
    if "settings" not in st.session_state:
        with open("settings.json", "r") as f:
            st.session_state.settings = json.load(f)

    # Set Streamlit page configurations
    st.set_page_config(
        page_title=st.session_state.settings["app-name"],
        page_icon=get_branding()["page_icon"],
        layout="wide",
        initial_sidebar_state=300,  # the width before Streamlit 1.68
        menu_items=None,
    )

    # Expand sidebar navigation
    st.markdown(
        """
        <style>
            .stMultiSelect [data-baseweb=select] span{
                max-width: 500px;
                font-size: 1rem;
            }
            div[data-testid='stSidebarNav'] ul {max-height:none}
        </style>
        """,
        unsafe_allow_html=True,
    )

    apply_theme_css()

    branding = get_branding()
    st.logo(
        branding["logo"],
        size=branding["logo_size"],
        icon_image=branding["logo_icon"],
    )

    # Create google analytics if consent was given
    if (
        ("tracking_consent" not in st.session_state)
        or (st.session_state.tracking_consent is None)
        or (not st.session_state.settings["online_deployment"])
    ):
        st.session_state.tracking_consent = None
    else:
        consent = dict(st.session_state.tracking_consent)
        if (st.session_state.settings["analytics"]["google-analytics"]["enabled"]) and (
            consent.get("google-analytics") == True
        ):
            html(
                """
                <!DOCTYPE html>
                <html lang="en">
                    <head></head>
                    <body><script>
                    window.parent.gtag('consent', 'update', {
                    'analytics_storage': 'granted'
                    });
                    </script></body>
                </html>
                """,
                width=1,
                height=1,
            )
        if (st.session_state.settings["analytics"]["piwik-pro"]["enabled"]) and (
            consent.get("piwik-pro") == True
        ):
            html(
                """
                <!DOCTYPE html>
                <html lang="en">
                    <head></head>
                    <body><script>
                    var consentSettings = {
                        analytics: { status: 1 } // Set Analytics consent to 'on' (1 for on, 0 for off)
                    };
                    window.parent.ppms.cm.api('setComplianceSettings', { consents: consentSettings }, function() {
                        console.log("PiwikPro Analytics consent set to on.");
                    }, function(error) {
                        console.error("Failed to set PiwikPro analytics consent:", error);
                    });
                    </script></body>
                </html>
                """,
                width=1,
                height=1,
            )
        if (st.session_state.settings["analytics"]["matomo"]["enabled"]) and (
            consent.get("matomo") == True
        ):
            html(
                """
                <!DOCTYPE html>
                <html lang="en">
                    <head></head>
                    <body><script>
                    window.parent._mtm = window.parent._mtm || [];
                    window.parent._mtm.push(['MTMSetConsentGiven']);
                    </script></body>
                </html>
                """,
                width=1,
                height=1,
            )
            if tracking_enabled(st.session_state.settings):
                html(
                    tracker_script(st.session_state.settings.get("app-name", "")),
                    width=1,
                    height=1,
                )

    # Determine the workspace for the current session
    if ("workspace" not in st.session_state) or (
        ("workspace" in st.query_params)
        and (st.query_params.workspace != st.session_state.workspace.name)
    ):
        # Clear any previous caches
        st.cache_data.clear()
        st.cache_resource.clear()
        # Check location
        if not st.session_state.settings["online_deployment"]:
            st.session_state.location = "local"
            st.session_state["previous_dir"] = os.getcwd()
            st.session_state["local_dir"] = ""
        else:
            st.session_state.location = "online"
        # if we run the packaged windows version, we start within the Python directory -> need to change working directory to ..\streamlit-template
        if "windows" in sys.argv:
            os.chdir("../streamlit-template")
        # Define the directory where all workspaces will be stored
        if st.session_state.location == "local":
            workspaces_dir = local_workspaces_dir(st.session_state.settings)
        elif st.session_state.location == "online":
            workspaces_dir = Path(
                os.environ.get("WORKSPACES_DIR", "/workspaces-streamlit-template")
            )
        else:
            workspaces_dir = ".."

        # Check if workspace logic is enabled
        if st.session_state.settings["enable_workspaces"]:
            # Get available demo workspaces using helper function
            available_demos = get_available_demo_workspaces()

            if "workspace" in st.query_params:
                requested_workspace = st.query_params.workspace

                # Validate workspace name against path traversal
                if not is_safe_workspace_name(requested_workspace):
                    # Invalid workspace name - fall back to new UUID workspace
                    workspace_id = str(uuid.uuid1())
                    st.session_state.workspace = Path(workspaces_dir, workspace_id)
                    st.query_params.workspace = workspace_id
                # Check if the requested workspace is a demo workspace (online mode)
                elif st.session_state.location == "online" and requested_workspace in available_demos:
                    # Create a new UUID workspace and copy demo contents
                    workspace_id = str(uuid.uuid1())
                    st.session_state.workspace = Path(workspaces_dir, workspace_id)
                    st.query_params.workspace = workspace_id
                    # Copy demo workspace contents using helper function
                    copy_demo_workspace(requested_workspace, st.session_state.workspace)
                else:
                    st.session_state.workspace = Path(
                        workspaces_dir, requested_workspace
                    )
            elif st.session_state.location == "online":
                workspace_id = str(uuid.uuid1())
                st.session_state.workspace = Path(workspaces_dir, workspace_id)
                st.query_params.workspace = workspace_id
            else:
                st.session_state.workspace = Path(workspaces_dir, "default")
                st.query_params.workspace = "default"

        else:
            # Use default workspace when workspace feature is disabled
            st.session_state.workspace = Path(workspaces_dir, "default")

            # For local mode with workspaces disabled, copy demo workspaces if they don't exist
            for demo_name in get_available_demo_workspaces():
                target = Path(workspaces_dir, demo_name)
                if not target.exists():
                    copy_demo_workspace(demo_name, target)

        if st.session_state.location != "online":
            # not any captcha so, controllo should be true
            st.session_state["controllo"] = True

    # If no workspace is specified and workspace feature is enabled, set default workspace and query param
    if (
        "workspace" not in st.query_params
        and st.session_state.settings["enable_workspaces"]
    ):
        st.query_params.workspace = st.session_state.workspace.name

    # Make sure the necessary directories exist
    if not st.session_state.workspace.is_dir():
        # A blank page while the demo is set up looks like a server that hangs
        with st.spinner("Preparing your workspace with the example data..."):
            seed_new_workspace(st.session_state.workspace, st.session_state.location)
    st.session_state.workspace.mkdir(parents=True, exist_ok=True)
    Path(st.session_state.workspace, "mzML-files").mkdir(parents=True, exist_ok=True)

    # Render the sidebar
    params = render_sidebar(page)

    # The download badge of a running import (src/data_import/badge.py):
    # files keep downloading while the user works on any page.
    try:
        from src.data_import.badge import import_badge
        import_badge(st.session_state.get("workspace"))
    except Exception:  # never let the badge break a page
        pass

    # Image downloads of OpenMS-Insight components follow the sidebar's
    # "image export format", like show_fig() does for plain Plotly figures
    try:
        from openms_insight import set_image_format
    except ImportError:  # not installed, or a release without the setting
        pass
    else:
        set_image_format(st.session_state.get("image-format", "svg"))

    # Online, ask for the tracking consent on whichever page the visitor
    # opens first, captcha or not, so every visit can be counted once the
    # visitor agrees.
    # A page with the captcha waits for the answer; a page that only explains
    # the app is drawn below the banner, so it opens even when the banner
    # cannot load.
    consent_control(privacy_policy_url=get_legal_links()["privacy"], block=captcha)

    # Online, ask for the captcha once per session (it sets "controllo"),
    # unless the page only explains the app.
    # captcha_control() itself returns at once when "controllo" is set.
    if captcha:
        captcha_control(privacy_policy_url=get_legal_links()["privacy"])

    # Open what an AI assistant shows the person (src/agent_access); after
    # the captcha, which stops a page that has not passed it.
    if st.session_state.settings.get("agent_access", {}).get("enabled"):
        from src.agent_access.ui import follow as follow_agent
        follow_agent()

    return params


def render_sidebar(page: str = "") -> None:
    """
    Renders the sidebar on the Streamlit app, which includes the workspace switcher,
    the mzML file selector, the logo, and settings.

    Args:
        params (dict): A dictionary containing the initial parameters of the app.
            Used in the sidebar to display the following settings:
            - selected-mzML-files : str
                A string containing the selected mzML files.
            - image-format : str
                A string containing the image export format.
        page (str): A string indicating the current page of the Streamlit app.

    Returns:
        None
    """
    params = load_params()
    with st.sidebar:
        # The main page has workspace switcher
        # Display workspace switcher if workspace is enabled in local mode
        if st.session_state.settings["enable_workspaces"]:
            # Workspaces directory specified in the settings.json
            if st.session_state.location == "local":
                workspaces_dir = local_workspaces_dir(st.session_state.settings)
            else:
                workspaces_dir = ".."
            # Online: show current workspace name in info text and option to change to other existing workspace
            if st.session_state.location == "local":
                with st.expander("**Workspaces**", icon=":material/folder_open:"):
                    # Define callback function to change workspace
                    def change_workspace():
                        # A page switch while a page is still loading can replay
                        # this widget's value before its key is mapped again, so
                        # the callback fires with no readable value. The user did
                        # not pick another workspace then: leave everything as is.
                        chosen = st.session_state.get("chosen-workspace")
                        if chosen is None or chosen == st.session_state.workspace.name:
                            return
                        for key in params.keys():
                            if key in st.session_state.keys():
                                del st.session_state[key]
                        st.query_params.workspace = chosen

                    # Get all available workspaces as options
                    options = [
                        file.name for file in workspaces_dir.iterdir() if file.is_dir()
                    ]
                    # Let user chose an already existing workspace
                    st.selectbox(
                        "choose existing workspace",
                        options,
                        index=options.index(st.session_state.workspace.name),
                        on_change=change_workspace,
                        key="chosen-workspace",
                    )
                    # Create or Remove workspaces
                    create_remove = st.text_input("create/remove workspace", "").strip()
                    path = Path(workspaces_dir, create_remove)
                    # Create new workspace
                    if st.button("**Create Workspace**"):
                        if create_remove:
                            path.mkdir(parents=True, exist_ok=True)
                            st.session_state.workspace = path
                            st.query_params.workspace = create_remove
                            # Temporary as the query update takes a short amount of time
                            time.sleep(1)
                            st.rerun()
                        else:
                            st.warning("Please enter a valid workspace name.")
                    # Remove existing workspace and fall back to default
                    if st.button("⚠️ Delete Workspace"):
                        if path.exists():
                            shutil.rmtree(path)
                            st.session_state.workspace = Path(workspaces_dir, "default")
                            st.query_params.workspace = "default"
                            st.rerun()

            # Save this workspace as one file, or open a saved one
            if st.session_state.settings.get("workspace_file", {}).get("enabled", True):
                from src.common.workspace_file_ui import render_workspace_file_sidebar
                render_workspace_file_sidebar()

            # Imported only when enabled: most apps never use workspace sync.
            if st.session_state.settings.get("workspace_sync", {}).get("enabled"):
                from src.common.workspace_sync import render_sync_sidebar
                render_sync_sidebar()

            # Connect an AI assistant to this workspace (src/agent_access)
            if st.session_state.settings.get("agent_access", {}).get("enabled"):
                from src.agent_access.ui import render_sidebar as render_agent_sidebar
                render_agent_sidebar()

            # Demo workspace loader for online mode
            if st.session_state.location == "online":
                available_demos = get_available_demo_workspaces()
                if available_demos:
                    with st.expander("**Demo Data**", icon=":material/science:"):
                        st.caption("Load example data to explore the app")
                        selected_demo = st.selectbox(
                            "Select demo dataset",
                            available_demos,
                            key="selected-demo-workspace"
                        )
                        if st.button("Load Demo Data"):
                            demo_path = find_demo_workspace_path(selected_demo)
                            if demo_path:
                                # Link or copy demo files to current workspace
                                for item in demo_path.iterdir():
                                    target = st.session_state.workspace / item.name
                                    if item.is_dir():
                                        if target.exists():
                                            shutil.rmtree(target)
                                        # Use symlinks on Linux for efficiency (not in an AppImage)
                                        if LINK_EXAMPLE_FILES:
                                            _symlink_tree(item, target)
                                        else:
                                            shutil.copytree(item, target)
                                    else:
                                        if target.exists():
                                            target.unlink()
                                        # Copy config files so they can be modified independently
                                        if LINK_EXAMPLE_FILES and item.name != "params.json" and item.suffix != ".ini":
                                            target.symlink_to(item.resolve())
                                        else:
                                            shutil.copy2(item, target)
                                st.success(f"Demo data '{selected_demo}' loaded!")
                                time.sleep(1)
                                st.rerun()

                # Save as Demo section (online mode only; hidden when admin
                # password is not configured — the feature is then disabled).
                if is_admin_configured():
                    with st.expander("**Save as Demo**", icon=":material/save:"):
                        st.caption("Save current workspace as a demo for others to use")

                        demo_name_input = st.text_input(
                            "Demo name",
                            key="save-demo-name",
                            placeholder="e.g., workshop-2024",
                            help="Name for the demo workspace (no spaces or special characters)"
                        )

                        # Check if demo already exists
                        demo_name_clean = demo_name_input.strip() if demo_name_input else ""
                        existing_demo = demo_exists(demo_name_clean) if demo_name_clean else False

                        if existing_demo:
                            st.warning(f"Demo '{demo_name_clean}' already exists and will be overwritten.")
                            confirm_overwrite = st.checkbox(
                                "Confirm overwrite",
                                key="confirm-demo-overwrite"
                            )
                        else:
                            confirm_overwrite = True  # No confirmation needed for new demos

                        if st.button("Save as Demo", key="save-demo-btn", disabled=not demo_name_clean):
                            if existing_demo and not confirm_overwrite:
                                st.error("Please confirm overwrite to continue.")
                            else:
                                # Show password dialog
                                st.session_state["show_admin_password_dialog"] = True

                        # Password dialog (shown after clicking Save as Demo)
                        if st.session_state.get("show_admin_password_dialog", False):
                            admin_password = st.text_input(
                                "Admin password",
                                type="password",
                                key="admin-password-input",
                                help="Enter the admin password to save this workspace as a demo"
                            )

                            col1, col2 = st.columns(2)
                            with col1:
                                if st.button("Confirm", key="confirm-save-demo"):
                                    if verify_admin_password(admin_password):
                                        success, message = save_workspace_as_demo(
                                            st.session_state.workspace,
                                            demo_name_clean
                                        )
                                        if success:
                                            st.success(message)
                                            st.session_state["show_admin_password_dialog"] = False
                                            time.sleep(1)
                                            st.rerun()
                                        else:
                                            st.error(message)
                                    else:
                                        st.error("Invalid admin password.")

                            with col2:
                                if st.button("Cancel", key="cancel-save-demo"):
                                    st.session_state["show_admin_password_dialog"] = False
                                    st.rerun()

        # All pages have settings, workflow indicator and logo
        with st.expander("**Settings**", icon=":material/tune:"):
            # The formats OpenMS-Insight can export, so the list never offers
            # one its components cannot produce
            try:
                from openms_insight import IMAGE_FORMATS
            except ImportError:  # not installed, or a release without the list
                IMAGE_FORMATS = ("svg", "png", "jpeg", "webp")
            img_formats = list(IMAGE_FORMATS)
            if st.session_state.get("image-format") not in img_formats:
                st.session_state.pop("image-format", None)
            saved = params.get("image-format", "svg")
            st.selectbox(
                "image export format",
                img_formats,
                img_formats.index(saved) if saved in img_formats else 0,
                key="image-format",
            )
            st.markdown("## Spectrum Plotting")
            st.selectbox("Bin Peaks", ["auto", True, False], key="spectrum_bin_peaks")
            if st.session_state["spectrum_bin_peaks"] == True:
                st.number_input(
                    "Number of Bins (m/z)", 1, 10000, 50, key="spectrum_num_bins"
                )
            else:
                st.session_state["spectrum_num_bins"] = 50
            render_developer_toggle()

        render_other_apps_sidebar(st.session_state.settings)

        render_resource_utilization()

        # Display OpenMS WebApp Template Version from settings.json
        with st.container():
            st.markdown(
                """
                <style>
                .version-box {
                    border: 1px solid #a4a5ad; 
                    padding: 10px;
                    border-radius: 0.5rem;
                    text-align: center;
                    display: flex;
                    justify-content: center;
                    align-items: center; 
                }
                </style>
                """,
                unsafe_allow_html=True,
            )
            version_info = st.session_state.settings["version"]
            app_name = st.session_state.settings["app-name"]
            st.markdown(
                f'<div class="version-box">{app_name}<br>Version: {version_info}</div>',
                unsafe_allow_html=True,
            )
            from src.common.about import render_about_button

            render_about_button()

        # Legal links (Impressum, Privacy Policy, Terms of Use), shown on every
        # page. URLs are configurable via "legal_links" in settings.json.
        links = get_legal_links()
        st.markdown(
            '<div style="text-align:center; font-size:0.8rem; '
            'margin-top:0.5rem; color:#a4a5ad;">'
            f'<a href="{links["impressum"]}" target="_blank" rel="noopener" style="white-space:nowrap">Impressum</a> &middot; '
            f'<a href="{links["privacy"]}" target="_blank" rel="noopener" style="white-space:nowrap">Privacy Policy</a> &middot; '
            f'<a href="{links["terms"]}" target="_blank" rel="noopener" style="white-space:nowrap">Terms of Use</a>'
            "</div>",
            unsafe_allow_html=True,
        )
    return params


def v_space(n: int, col=None) -> None:
    """
    Prints empty strings to create vertical space in the Streamlit app.

    Args:
        n (int): An integer representing the number of empty lines to print.
        col: A streamlit column can be passed to add vertical space there.

    Returns:
        None
    """
    for _ in range(n):
        if col:
            col.write("#")
        else:
            st.write("#")


def display_large_dataframe(
    df, chunk_sizes: list[int] = [10, 100, 1_000, 10_000], **kwargs
):
    """
    Displays a large DataFrame in chunks with pagination controls and row selection.

    Args:
        df: The DataFrame to display.
        chunk_sizes: A list of chunk sizes to choose from.
        ...: Additional keyword arguments to pass to the `st.dataframe` function. See: https://docs.streamlit.io/develop/api-reference/data/st.dataframe

    Returns:
        Index of selected row.
    """

    # Dropdown for selecting chunk size
    chunk_size = st.selectbox("Select Number of Rows to Display", chunk_sizes)

    # Calculate total number of chunks
    total_chunks = (len(df) + chunk_size - 1) // chunk_size

    if total_chunks > 1:
        page = int(st.number_input("Select Page", 1, total_chunks, 1, step=1))
    else:
        page = 1

    # Function to get the current chunk of the DataFrame
    def get_current_chunk(df, chunk_size, chunk_index):
        start = chunk_index * chunk_size
        end = min(
            start + chunk_size, len(df)
        )  # Ensure end does not exceed dataframe length
        return df.iloc[start:end], start, end

    # Display the current chunk
    current_chunk_df, start_row, end_row = get_current_chunk(df, chunk_size, page - 1)

    event = st.dataframe(current_chunk_df, **kwargs)

    st.write(
        f"Showing rows {start_row + 1} to {end_row} of {len(df)} ({get_dataframe_mem_useage(current_chunk_df):.2f} MB)"
    )

    rows = event["selection"]["rows"]

    if st.session_state.settings["test"]:  # is a test App, return first row as selected
        return 1
    elif not rows:
        return None
    else:
        # Calculate the index based on the current page and chunk size
        base_index = (page - 1) * chunk_size
        print(base_index)
        return base_index + rows[0]


def show_table(df: pd.DataFrame, download_name: str = "") -> None:
    """
    Displays a pandas dataframe using Streamlit's `dataframe` function and
    provides a download button for the same table.

    Args:
        df (pd.DataFrame): The pandas dataframe to display.
        download_name (str): The name to give to the downloaded file. Defaults to empty string.

    Returns:
        df (pd.DataFrame): The possibly edited dataframe.
    """
    # Show dataframe using container width
    st.dataframe(df, use_container_width=True)
    # Show download button with the given download name for the table if name is given
    if download_name:
        st.download_button(
            "Download Table",
            df.to_csv(sep="\t").encode("utf-8"),
            download_name.replace(" ", "-") + ".tsv",
        )
    return df


def follow_app_theme(fig):
    """
    Removes fixed light-mode styling from a Plotly figure.

    Figures from pyopenms-viz, or built with templates such as "plotly_white",
    carry a white background, black axes and black annotation text, which
    disappear on the dark theme. Without them, st.plotly_chart applies the
    Streamlit theme, so the figure matches the active light or dark app theme.
    Trace colors are kept.

    Args:
        fig (plotly.graph_objs._figure.Figure): The Plotly figure to adjust.

    Returns:
        plotly.graph_objs._figure.Figure: The same figure, for chaining.
    """
    black = {"black", "#000", "#000000", "rgb(0,0,0)", "rgb(0, 0, 0)"}
    # Transparent, so the figure sits on the plot panel of theme.css like the
    # openms-insight components instead of on a grey box of its own
    fig.update_layout(template="streamlit", paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)")
    for axis in list(fig.select_xaxes()) + list(fig.select_yaxes()):
        if str(axis.linecolor).lower() in black:
            axis.linecolor = None
        if str(axis.tickcolor).lower() in black:
            axis.tickcolor = None
    for annotation in fig.layout.annotations:
        if str(annotation.font.color).lower() in black:
            annotation.font.color = None
    return fig


def show_fig(
    fig,
    download_name: str,
    container_width: bool = True,
    selection_session_state_key: str = "",
) -> None:
    """
    Displays a Plotly chart and adds a download button to the plot.

    Args:
        fig (plotly.graph_objs._figure.Figure): The Plotly figure to display.
        download_name (str): The name for the downloaded file.
        container_width (bool, optional): If True, the figure will use the container width. Defaults to True.
        selection_session_state_key (str, optional): If set, save the rectangular selection to session state with this key.

    Returns:
        None
    """
    follow_app_theme(fig)
    if not selection_session_state_key:
        st.plotly_chart(
            fig,
            use_container_width=container_width,
            config={
                "displaylogo": False,
                "modeBarButtonsToRemove": [
                    "zoom",
                    "pan",
                    "select",
                    "lasso",
                    "zoomin",
                    "autoscale",
                    "zoomout",
                    "resetscale",
                ],
                "toImageButtonOptions": {
                    "filename": download_name,
                    "format": st.session_state["image-format"],
                },
            },
        )
    else:
        st.plotly_chart(
            fig,
            key=selection_session_state_key,
            selection_mode=["points", "box"],
            on_select="rerun",
            config={
                "displaylogo": False,
                "modeBarButtonsToRemove": [
                    "zoom",
                    "pan",
                    "lasso",
                    "zoomin",
                    "autoscale",
                    "zoomout",
                    "resetscale",
                    "select",
                ],
                "toImageButtonOptions": {
                    "filename": download_name,
                    "format": st.session_state["image-format"],
                },
            },
            use_container_width=True,
        )


def reset_directory(path: Path) -> None:
    """
    Remove the given directory and re-create it.

    Args:
        path (Path): Path to the directory to be reset.

    Returns:
        None
    """
    path = Path(path)
    if path.exists():
        shutil.rmtree(path)
    path.mkdir(parents=True, exist_ok=True)


def get_dataframe_mem_useage(df):
    """
    Get the memory usage of a pandas DataFrame in megabytes.

    Args:
        df (pd.DataFrame): The DataFrame to calculate the memory usage for.

    Returns:
        float: The memory usage of the DataFrame in megabytes.
    """
    # Calculate the memory usage of the DataFrame in bytes
    memory_usage_bytes = df.memory_usage(deep=True).sum()
    # Convert bytes to megabytes
    memory_usage_mb = memory_usage_bytes / (1024**2)
    return memory_usage_mb


# Runs a Tk dialog in its own Python process. Tk must own the main thread of
# its process: Streamlit runs page scripts in worker threads, where Tk crashes
# on macOS and can take the whole server down on Linux. A child process keeps
# a dialog failure away from the server.
_TK_DIALOG_SCRIPT = r"""
import json, sys
from tkinter import Tk, filedialog

args = json.loads(sys.argv[1])
root = Tk()
root.attributes("-topmost", True)
root.withdraw()
if args["kind"] == "directory":
    result = filedialog.askdirectory(title=args["title"], initialdir=args["initialdir"])
else:
    result = filedialog.askopenfilename(
        title=args["title"],
        filetypes=[tuple(t) for t in args["filetypes"]],
        initialdir=args["initialdir"],
        multiple=args["multiple"],
    )
root.destroy()
if isinstance(result, str):
    result = [result] if result and args["multiple"] else result
print(json.dumps(list(result) if isinstance(result, tuple) else result))
"""


def _run_tk_dialog(**args):
    """Show a Tk dialog in a child process and return its result (None on failure)."""
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(
            [sys.executable, "-c", _TK_DIALOG_SCRIPT, json.dumps(args)],
            capture_output=True,
            text=True,
            creationflags=flags,
        )
    except OSError as e:
        st.error(f"Could not open the file dialog: {e}")
        return None
    if proc.returncode != 0:
        st.error("The file dialog failed. Enter the folder path instead.")
        logging.getLogger(__name__).warning("Tk dialog failed: %s", proc.stderr.strip())
        return None
    lines = proc.stdout.strip().splitlines()
    return json.loads(lines[-1]) if lines else None


def tk_directory_dialog(title: str = "Select Directory", parent_dir: str = os.getcwd()):
    """
    Creates a Tkinter directory dialog for selecting a directory.

    Args:
        title (str): The title of the directory dialog.
        parent_dir (str): The path to the parent directory of the directory dialog.

    Returns:
        str: The path to the selected directory, "" if cancelled.

    Warning:
        This function is not avaliable in a streamlit cloud context.
    """
    return _run_tk_dialog(
        kind="directory", title=title, initialdir=str(parent_dir)
    ) or ""


def tk_file_dialog(
    title: str = "Select File",
    file_types: list[tuple] = [],
    parent_dir: str = os.getcwd(),
    multiple: bool = True,
):
    """
    Creates a Tkinter file dialog for selecting a file.

    Args:
        title (str): The title of the file dialog.
        file_types (list(tuple)): The file types to filter the file dialog.
        parent_dir (str): The path to the parent directory of the file dialog.
        multiple (bool): If True, multiple files can be selected.

    Returns:
        list[str]: The selected files (empty if cancelled).

    Warning:
        This function is not avaliable in a streamlit cloud context.
    """
    result = _run_tk_dialog(
        kind="files",
        title=title,
        filetypes=[list(t) for t in file_types] + [["All files", "*.*"]],
        initialdir=str(parent_dir),
        multiple=True,
    )
    return result or []


def export_folder_input(key: str) -> Path:
    """
    Show the folder that local exports are written to, with a browse button.

    The folder is kept in ``st.session_state["export_dir"]``, so every export
    page starts from the last folder chosen. It defaults to
    ``~/Documents/<app-name>`` and is created on the first export.

    Args:
        key (str): Prefix for the widget keys, unique on the page.

    Returns:
        Path: The chosen folder (not checked for existence).
    """
    if "export_dir" not in st.session_state:
        st.session_state["export_dir"] = str(
            Path.home() / "Documents" / st.session_state.settings["app-name"]
        )
    widget_key = f"{key}-export-dir"
    if widget_key not in st.session_state:
        st.session_state[widget_key] = st.session_state["export_dir"]
    c1, c2 = st.columns([0.05, 0.95], gap="small")
    with c1:
        st.write("\n")
        st.write("\n")
        if st.button(
            "📁",
            key=f"{key}-export-browse",
            help="Choose the export folder.",
            disabled=not native_dialog_available(),
        ):
            chosen = tk_directory_dialog(
                "Select the export folder", st.session_state["export_dir"]
            )
            if chosen:
                st.session_state[widget_key] = chosen
    with c2:
        folder = st.text_input("Export folder", key=widget_key)
    st.session_state["export_dir"] = folder
    return Path(folder).expanduser()


def export_files(files: list[tuple[Path, Path]], target: Path) -> bool:
    """
    Copy files into an export folder, keeping their relative paths.

    Args:
        files (list[tuple[Path, Path]]): Pairs of (source file, path relative to ``target``).
        target (Path): Folder to write into; created if missing.

    Returns:
        bool: True if every file was copied, otherwise False (with an error shown).
    """
    try:
        with st.spinner(f"Exporting {len(files)} files..."):
            for source, rel in files:
                dest = Path(target, rel)
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, dest)
    except OSError as e:
        st.error(f"Export failed: {e}")
        return False
    st.success(f"Exported {len(files)} files to **{target}**.")
    return True


# General warning/error messages
WARNINGS = {
    "missing-mzML": "Upload or select some mzML files first!",
}

ERRORS = {
    "general": "Something went wrong.",
    "workflow": "Something went wrong during workflow execution.",
    "visualization": "Something went wrong during visualization of results.",
}
