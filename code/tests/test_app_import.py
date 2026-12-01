"""The app must import in a fresh interpreter, the way the tray launcher starts it.

Other test modules pin GI versions before app.py is imported, which hid a startup crash
(Gdk 4.0 loaded instead of 3.0). A subprocess has no such help.
"""

import subprocess
import sys
from pathlib import Path

CODE_DIR = Path(__file__).resolve().parent.parent


def test_app_module_imports_in_fresh_interpreter():
    result = subprocess.run(
        [sys.executable, "-c", "import mk96_app_debian_rocket_tool.app"],
        cwd=CODE_DIR,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
