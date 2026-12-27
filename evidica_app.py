"""Native-window launcher for Evidica (pywebview) — experiment toward a .app/.dmg.

Runs the FastAPI/uvicorn server in a background thread and shows the UI in its
own desktop window: no browser tab, no terminal. Close the window to quit.

    pip install pywebview        # on macOS this pulls pyobjc automatically
    PYTHONPATH=src python evidica_app.py

Everything else is the same evidica package; this file only wraps it in a
native window instead of opening a browser tab.
"""
import threading
import time
import urllib.request

import uvicorn
import webview                       # pywebview

from evidica.util import find_free_port
from evidica.web.app import app


class _Server(uvicorn.Server):
    # uvicorn runs off the main thread here, so it must NOT install signal
    # handlers (signal.signal only works on the main thread).
    def install_signal_handlers(self):
        pass


def _serve(port: int):
    _Server(uvicorn.Config(app, host="127.0.0.1", port=port,
                           log_level="warning")).run()


def _wait_until_up(port: int, timeout: float = 20.0) -> bool:
    """Poll the server so the window doesn't load before it's ready."""
    url = f"http://127.0.0.1:{port}/"
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            urllib.request.urlopen(url, timeout=1)
            return True
        except Exception:
            time.sleep(0.2)
    return False


def main():
    port = find_free_port(8000)
    threading.Thread(target=_serve, args=(port,), daemon=True).start()
    _wait_until_up(port)
    # ?native=1 lets the page apply app-only styling (e.g. centered toolbar)
    webview.create_window("Evidica", f"http://127.0.0.1:{port}/?native=1",
                          width=1340, height=880, min_size=(900, 600))
    webview.start()                  # blocks until the window closes; then exit


if __name__ == "__main__":
    main()
