"""Check the root launcher serves the real UI on every page connection."""
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request


def test_root_launcher_renders_dashboard_for_multiple_connections(tmp_path):
    project = Path(__file__).resolve().parents[1]
    with socket.socket() as socket_handle:
        socket_handle.bind(("127.0.0.1", 0))
        port = socket_handle.getsockname()[1]

    # Use the actual server, but an isolated port and no automatic browser tab.
    bootstrap = """
import runpy
import sys
import webbrowser
from pathlib import Path
from nicegui import ui

launcher, port = sys.argv[1], int(sys.argv[2])
sys.path.insert(0, str(Path(launcher).parent))
sys.argv = [launcher]
webbrowser.open = lambda *args, **kwargs: False
original_run = ui.run
def run_on_test_port(*args, **kwargs):
    kwargs['port'] = port
    return original_run(*args, **kwargs)
ui.run = run_on_test_port
runpy.run_path(launcher, run_name='__main__')
"""
    environment = os.environ.copy()
    environment.pop("PYTEST_CURRENT_TEST", None)
    environment.pop("ANTHROPIC_API_KEY", None)
    environment.pop("OPENAI_API_KEY", None)
    environment["WORLD_API_KEYS"] = str(tmp_path / "api_keys.json")
    environment["WORLD_REGISTRY"] = str(tmp_path / "worlds.json")
    with (tmp_path / "dashboard.log").open("w+", encoding="utf-8") as log:
        process = subprocess.Popen(
            [sys.executable, "-c", bootstrap, str(project / "main.py"), str(port)],
            cwd=tmp_path, env=environment, stdout=log, stderr=subprocess.STDOUT,
        )
        try:
            deadline = time.monotonic() + 30
            while True:
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=2) as response:
                        html = response.read().decode("utf-8")
                    break
                except urllib.error.URLError:
                    if process.poll() is not None or time.monotonic() >= deadline:
                        log.seek(0)
                        raise AssertionError(f"Dashboard did not start:\n{log.read()}")
                    time.sleep(0.2)

            for _ in range(2):
                # The title alone also appears on the broken, empty page.
                assert "Active World" in html
                assert "Create world" in html
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5) as response:
                    html = response.read().decode("utf-8")
        finally:
            process.terminate()
            process.wait(timeout=10)
