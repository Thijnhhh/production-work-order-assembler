"""
backend/bridge.py
IPC bridge exposing Python backend operations to the pywebview frontend.

Long-running tasks (PDF discovery, Auto Detect, thumbnail rendering, export)
execute on daemon background threads and push structured JSON progress events
to the frontend via `window.evaluate_js()`.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import threading
from typing import Any, Optional

import pymupdf as fitz
import webview

from backend.constants import get_app_version, parse_order_entries
from backend.file_resolver import get_file_source
from backend.pdf_detector import (
    AUTO_DETECT_RAM_CACHE,
    _resolve_files_for_orders,
    clear_ram_cache,
    find_tesseract,
    get_ram_cache_bytes,
    run_auto_detect_all,
)
from backend.pdf_processor import (
    execute_export,
    export_ram_packets,
    get_page_hires,
    get_page_range_thumbnails,
    get_pdf_meta,
    page_to_temp_img,
    set_temp_dir as set_pdf_temp_dir,
)
from backend.sample_service import list_sample_scenarios, load_sample_scenario
from backend.sheets_service import get_initial_sheet_data

logger = logging.getLogger(__name__)


def _run_async(target, *args, **kwargs) -> None:
    threading.Thread(target=target, args=args, kwargs=kwargs, daemon=True).start()


def _json_str(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False)


def _js_str(value: str) -> str:
    return json.dumps(str(value), ensure_ascii=False)


class BridgeApi:
    """Public methods exposed as `window.pywebview.api.<method>()` in JS."""

    def __init__(self) -> None:
        self._window: Optional[webview.Window] = None
        self._cancel_event = threading.Event()

    def attach_window(self, window: webview.Window) -> None:
        self._window = window

    def _eval(self, js_code: str) -> None:
        if self._window is not None:
            self._window.evaluate_js(js_code)

    def set_temp_dir(self, temp_dir: str) -> None:
        set_pdf_temp_dir(temp_dir)

    # ── 1. Bootstrap & Sample Scenarios ─────────────────────

    def get_initial_data(self) -> dict:
        """Load app version, OCR availability, offline sample scenarios, and optional Google Sheets presets."""
        version = get_app_version()
        tess_ok = find_tesseract() is not None
        raw_scenarios = list_sample_scenarios()
        scenarios = [
            {
                "id": s["id"],
                "title": s.get("title") or s.get("label") or s["id"],
                "description": s.get("description", ""),
            }
            for s in raw_scenarios
        ]

        try:
            sheet_data = get_initial_sheet_data()
            return {
                "success": True,
                "version": version,
                "tesseractAvailable": tess_ok,
                "googleConfigured": bool(sheet_data.get("configured", False)),
                "presets": sheet_data.get("presets", []),
                "orderMap": sheet_data.get("orderMap", {}),
                "scenarios": scenarios,
            }
        except Exception as exc:
            logger.warning("Failed to load Google Sheets presets: %s", exc)
            return {
                "success": True,
                "version": version,
                "tesseractAvailable": tess_ok,
                "googleConfigured": False,
                "presets": [],
                "orderMap": {},
                "scenarios": scenarios,
                "warning": str(exc),
            }

    def load_sample_scenario(self, scenario_id: str) -> dict:
        """Return paths, synthetic order entries, and preset flags for an offline demo scenario."""
        data = load_sample_scenario(scenario_id)
        if not data.get("success"):
            return data
        return {
            "success": True,
            "id": data["id"],
            "title": data.get("title", scenario_id),
            "description": data.get("description", ""),
            "orderInfoFolder": data["orderInfoFolder"],
            "specificationsFolder": data["specificationsFolder"],
            "outputFolder": data["outputFolder"],
            "entries": data.get("entries") or data.get("orders") or [],
            "options": data.get("options") or data.get("flags") or {},
        }

    # ── 2. Auto Detect & Instant RAM Preview ────────────────

    def run_auto_detect(
        self,
        entries_json: str,
        folders_json: str,
        options_json: str,
    ) -> None:
        """Asynchronously execute the unified flag-driven Auto Detect pipeline."""
        self._cancel_event.clear()

        def _task() -> None:
            try:
                raw_entries = json.loads(entries_json) if entries_json else []
                entries = parse_order_entries(raw_entries)
                folders = json.loads(folders_json) if folders_json else {}
                options = json.loads(options_json) if options_json else {}

                if not entries:
                    self._eval(
                        f"window._onAutoDetectDone({_json_str({'success': False, 'error': 'No valid Order IDs provided.'})})"
                    )
                    return

                def _progress(payload: dict) -> None:
                    self._eval(f"window._onAutoDetectProgress({_json_str(payload)})")

                result = run_auto_detect_all(
                    entries,
                    folders,
                    options,
                    cancel_event=self._cancel_event,
                    progress_cb=_progress,
                )
                self._eval(f"window._onAutoDetectDone({_json_str(result)})")
            except Exception as exc:
                logger.exception("Auto Detect failed")
                self._eval(f"window._onAutoDetectDone({_json_str({'success': False, 'error': str(exc)})})")

        _run_async(_task)

    def cancel_auto_detect(self) -> None:
        self._cancel_event.set()

    def clear_auto_detect_ram_cache(self) -> None:
        clear_ram_cache()

    def fetch_auto_detect_preview(
        self,
        order_id: str,
        order_assembly_json: str,
        dpi: int = 96,
    ) -> None:
        """Render instant preview thumbnails straight from AUTO_DETECT_RAM_CACHE (zero I/O)."""
        def _task() -> None:
            cards_map: dict[str, str] = {}
            try:
                asm: dict[str, list[dict]] = json.loads(order_assembly_json) if order_assembly_json else {}
                for doc_type in ("order_info", "specifications"):
                    entries = asm.get(doc_type, [])
                    cached_bytes = get_ram_cache_bytes(order_id, doc_type)
                    if not cached_bytes or not entries:
                        continue
                    doc = fitz.open(stream=cached_bytes, filetype="pdf")
                    try:
                        for idx in range(min(len(entries), len(doc))):
                            img_url = page_to_temp_img(doc[idx], dpi=int(dpi), fmt="jpeg", quality=80)
                            cards_map[f"preview-{doc_type}-{idx}"] = img_url
                    finally:
                        doc.close()
            except Exception as exc:
                logger.warning("Preview render failed for %s: %s", order_id, exc)

            self._eval(f"window._onAutoDetectPreviewReady({_js_str(order_id)}, {_json_str(cards_map)})")

        _run_async(_task)

    def get_ram_preview_hires(self, order_id: str, doc_type: str, seq_idx: int, dpi: int = 160) -> dict:
        """Render a single high-res page from AUTO_DETECT_RAM_CACHE for the Lightbox."""
        try:
            cached_bytes = get_ram_cache_bytes(order_id, doc_type)
            if not cached_bytes:
                return {"success": False, "error": "Preview buffer not found in RAM."}
            doc = fitz.open(stream=cached_bytes, filetype="pdf")
            try:
                idx = max(0, min(int(seq_idx), len(doc) - 1))
                url = page_to_temp_img(doc[idx], dpi=int(dpi), fmt="jpeg", quality=86)
                return {"success": True, "url": url}
            finally:
                doc.close()
        except Exception as exc:
            logger.warning("High-res RAM preview failed: %s", exc)
            return {"success": False, "error": str(exc)}

    def export_from_auto_detect(
        self,
        order_ids_json: str,
        output_folder: str,
        export_mode: str = "merge",
    ) -> None:
        """Export assembled PDFs directly from AUTO_DETECT_RAM_CACHE."""
        def _task() -> None:
            try:
                order_ids = json.loads(order_ids_json) if order_ids_json else []
                res = export_ram_packets(
                    order_ids,
                    AUTO_DETECT_RAM_CACHE,
                    output_folder,
                    mode=export_mode,
                    progress_cb=lambda pct: self._eval(f"window._onExportProgress({int(pct)})"),
                )
            except Exception as exc:
                logger.exception("Auto Detect export failed")
                res = {"success": False, "error": str(exc), "files": []}
            self._eval(f"window._onExportDone({_json_str(res)})")

        _run_async(_task)

    # ── 3. Manual 3-Panel Workspace ─────────────────────────

    def pre_fetch_all_pdfs(
        self,
        entries_json: str,
        folders_json: str,
        options_json: str,
    ) -> None:
        """Discover matching PDFs for the Manual Workspace and push per-file metadata."""
        def _task() -> None:
            try:
                entries = parse_order_entries(json.loads(entries_json) if entries_json else [])
                folders = json.loads(folders_json) if folders_json else {}
                options = json.loads(options_json) if options_json else {}

                for doc_type in ("order_info", "specifications"):
                    folder = str(folders.get(doc_type, "")).strip()
                    if not folder:
                        continue
                    slot_opts = options.get(doc_type, {})
                    is_drive = bool(slot_opts.get("is_drive", False)) if isinstance(slot_opts, dict) else bool(slot_opts)
                    resolved = _resolve_files_for_orders(
                        folder,
                        entries,
                        doc_type,
                        is_drive=is_drive,
                        entire_file=False,
                    )
                    for entry in entries:
                        oid = entry["orderId"]
                        for f in resolved.get(oid, []):
                            source = f.get("bytes") or f.get("path")
                            try:
                                meta = get_pdf_meta(source)
                                fid = f.get("file_id") or f.get("path") or f.get("name", "")
                                payload = {
                                    "found": True,
                                    "orderId": oid,
                                    "docType": doc_type,
                                    "name": f.get("name", ""),
                                    "fileId": fid,
                                    "fullPath": f.get("path") or f.get("url") or f.get("name", ""),
                                    "pageCount": meta["page_count"],
                                }
                            except Exception as exc:
                                payload = {"found": False, "error": str(exc)}
                            self._eval(
                                f"window._onPdfMetaReady({_js_str(oid)}, {_js_str(doc_type)}, {_json_str(payload)})"
                            )
            except Exception as exc:
                logger.warning("Manual workspace pre-fetch error: %s", exc)
            finally:
                self._eval("window._onPreFetchDone()")

        _run_async(_task)

    def fetch_page_range(
        self,
        order_id: str,
        doc_type: str,
        file_id: str,
        start_page: int,
        count: int,
        file_idx: int = 0,
        dpi: int = 76,
    ) -> None:
        """Render thumbnail page range for a file in the Manual Workspace."""
        def _task() -> None:
            pages_map: dict = {}
            try:
                source = get_file_source(file_id)
                if source:
                    pages_map = get_page_range_thumbnails(source, int(start_page), int(count), dpi=int(dpi))
            except Exception as exc:
                logger.warning("fetch_page_range failed for %s: %s", file_id, exc)
            self._eval(
                f"window._onPageRangeReady({_js_str(order_id)}, {_js_str(doc_type)}, {int(start_page)}, {_json_str(pages_map)}, {int(file_idx)})"
            )

        _run_async(_task)

    def get_page_hires_by_path(self, file_id: str, page_index: int, dpi: int = 160) -> dict:
        """Render a single high-resolution page for the Lightbox."""
        try:
            source = get_file_source(file_id)
            if not source:
                return {"success": False, "error": "Source PDF not found."}
            url = get_page_hires(source, int(page_index), dpi=int(dpi))
            return {"success": True, "url": url}
        except Exception as exc:
            logger.warning("Lightbox hires render failed: %s", exc)
            return {"success": False, "error": str(exc)}

    def export_assembly(
        self,
        assembly_json: str,
        output_folder: str,
        export_mode: str = "merge",
    ) -> None:
        """Export manually arranged pages from the 3-Panel Workspace."""
        def _task() -> None:
            try:
                assembly = json.loads(assembly_json) if assembly_json else {}
                res = execute_export(
                    assembly,
                    get_file_source,
                    output_folder,
                    mode=export_mode,
                    progress_cb=lambda pct: self._eval(f"window._onExportProgress({int(pct)})"),
                )
            except Exception as exc:
                logger.exception("Manual export failed")
                res = {"success": False, "error": str(exc), "files": []}
            self._eval(f"window._onExportDone({_json_str(res)})")

        _run_async(_task)

    # ── 4. OS Dialogs & Folder Utilities ────────────────────

    def browse_folder_dialog(self) -> str:
        """Open a native folder picker dialog via pywebview."""
        if not self._window:
            return ""
        try:
            dialog_type = getattr(webview, "FileDialog", None)
            folder_mode = dialog_type.FOLDER if dialog_type is not None else webview.FOLDER_DIALOG
            result = self._window.create_file_dialog(folder_mode)
            if result:
                return str(result[0] if isinstance(result, (list, tuple)) else result)
        except Exception as exc:
            logger.warning("Folder dialog failed: %s", exc)
        return ""

    def open_folder(self, folder_path: str) -> None:
        """Open a folder in the OS file explorer."""
        if not folder_path or not os.path.isdir(folder_path):
            return
        try:
            if sys.platform == "win32":
                os.startfile(folder_path)
            elif sys.platform == "darwin":
                subprocess.Popen(["open", folder_path])
            else:
                subprocess.Popen(["xdg-open", folder_path])
        except Exception as exc:
            logger.warning("Unable to open folder '%s': %s", folder_path, exc)
