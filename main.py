"""
main.py — Application Entry Point
Production Work Order Assembler

Starts a local Bottle WSGI server for static frontend assets and session
thumbnail images, then opens a native desktop window powered by pywebview
(Edge Chromium WebView2 on Windows) bridged to BridgeApi.

Run locally:
    python main.py
"""

from __future__ import annotations

import atexit
import logging
import os
import shutil
import sys
import tempfile

# Ensure UTF-8 console output on Windows so Unicode filenames never raise charmap errors.
for _stream in (sys.stdout, sys.stderr):
    if _stream is not None and hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

import bottle
import webview

from backend.bridge import BridgeApi
from backend.constants import APP_TITLE, LOG_LEVEL, WEBVIEW_DEBUG


def _configure_logging() -> None:
    level = getattr(logging, LOG_LEVEL.upper(), logging.INFO)
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )


def resolve_assets_path() -> str:
    """Return the absolute path to the assets/ folder."""
    base = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(base, "assets")


def main() -> None:
    _configure_logging()
    api = BridgeApi()
    assets_dir = resolve_assets_path()

    # Isolated temporary directory for session page thumbnails
    temp_dir = tempfile.mkdtemp(prefix="wo_assembler_img_")

    def _cleanup() -> None:
        shutil.rmtree(temp_dir, ignore_errors=True)

    atexit.register(_cleanup)

    app = bottle.Bottle()

    @app.route("/")
    def index():
        return bottle.static_file("index.html", root=assets_dir)

    @app.route("/temp/<filepath:path>")
    def serve_temp(filepath):
        return bottle.static_file(filepath, root=temp_dir)

    @app.route("/<filepath:path>")
    def serve_assets(filepath):
        return bottle.static_file(filepath, root=assets_dir)

    api.set_temp_dir(temp_dir)

    window = webview.create_window(
        title=APP_TITLE,
        url=app,
        js_api=api,
        width=1440,
        height=900,
        min_size=(980, 680),
        resizable=True,
        background_color="#F8FAFC",
    )

    api.attach_window(window)
    webview.start(debug=WEBVIEW_DEBUG)


if __name__ == "__main__":
    main()
