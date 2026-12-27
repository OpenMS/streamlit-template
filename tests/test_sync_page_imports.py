"""The pages must not import tornado for the Workspace Sync sidebar.

Every page draws the sync panel, which reads the service's settings and the
uploads arriving in the workspace. Those live in the tornado-free
``src.sync.settings``; only the sync service itself (``src.sync.server``)
needs tornado. Streamlit does not load tornado on its own, so importing it
for the sidebar cost every first page run about 0.2 s.
"""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_workspace_sync_page_module_leaves_tornado_out():
    code = (
        "import sys\n"
        "import streamlit\n"
        "loaded_by_streamlit = 'tornado.web' in sys.modules\n"
        "import src.common.workspace_sync as ui\n"
        "assert ui.sync_config.sync_settings({})['enabled'] is False\n"
        "print(loaded_by_streamlit, 'tornado.web' in sys.modules, 'src.sync.server' in sys.modules)\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.split()
    loaded_by_streamlit, tornado_loaded, server_loaded = out
    assert server_loaded == "False"
    if loaded_by_streamlit == "False":
        assert tornado_loaded == "False"


def test_server_still_offers_the_settings():
    from src.sync import server, settings

    assert server.sync_settings is settings.sync_settings
    assert server.incoming is settings.incoming
    assert server.UPLOAD_DIR == settings.UPLOAD_DIR
