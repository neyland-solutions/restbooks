"""Exercise the shared browser form with Node's built-in test runner, when available."""
import shutil
import subprocess
from pathlib import Path

import pytest


def test_form_drawer(tmp_path):
    node = shutil.which("node")
    if not node or int(subprocess.check_output([node, "-p", "process.versions.node.split('.')[0]"])) < 18:
        pytest.skip("Form drawer tests need Node 18 or later")

    # Resolve the browser's absolute module path locally. No web server or JS packages needed.
    tests = Path(__file__).resolve().parent
    static = tests.parent / "ledger" / "web" / "static"
    ui = (static / "ui.js").read_text(encoding="utf-8")
    (tmp_path / "ui.mjs").write_text(ui.replace("/static/api.js", "./api.mjs"), encoding="utf-8")
    shutil.copyfile(static / "api.js", tmp_path / "api.mjs")
    shutil.copyfile(tests / "form_drawer.mjs", tmp_path / "form_drawer.mjs")
    subprocess.run([node, "--test", "form_drawer.mjs"], cwd=tmp_path, check=True, timeout=30)
