"""
backend/pdf_detector.py
Unified flag-driven PDF page detection and assembly engine.

Supports two document slots:
  1. order_info:
       - method: "barcode" | "text" | "auto" (Barcode -> Text)
       - boundary_scan: Multi-page range scan from an order's start barcode
                        through continuation pages until the next order barcode.
       - ocr_enabled: Standard Tesseract OCR fallback (upright + 180° rotated).
  2. specifications:
       - entire_file: Extract all pages of the matched specification file directly.
       - dedup_enabled: Cluster-Jump EAN-13/SKU deduplication directly in RAM.
       - method: "text" | "barcode" | "auto" (Text -> Barcode)
       - ocr_enabled: Standard Tesseract OCR fallback.
"""

from __future__ import annotations

import concurrent.futures
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from typing import Callable, Optional

import pymupdf as fitz
import pytesseract
from PIL import Image
from pyzbar.pyzbar import decode as decode_barcodes

from backend.constants import DEFAULT_BARCODE_DPI, TESSERACT_CMD, extract_parent_key
from backend.file_resolver import find_all_pdfs_batch, get_file_source
from backend.pdf_deduplicator import detect_unique_pages_dedup
from backend.pdf_processor import open_pdf_smart, read_pdf_bytes

logger = logging.getLogger(__name__)

# In-memory PDF bytes cache for zero-I/O instant Preview and Export
# Key: f"{order_id}__{doc_type}" -> PDF bytes of assembled pages for that slot
AUTO_DETECT_RAM_CACHE: dict[str, bytes] = {}
_RAM_CACHE_LOCK = threading.Lock()


def clear_ram_cache() -> None:
    """Release all PDF bytes held in AUTO_DETECT_RAM_CACHE."""
    with _RAM_CACHE_LOCK:
        AUTO_DETECT_RAM_CACHE.clear()


def get_ram_cache_bytes(order_id: str, doc_type: str) -> Optional[bytes]:
    with _RAM_CACHE_LOCK:
        return AUTO_DETECT_RAM_CACHE.get(f"{order_id}__{doc_type}")


def find_tesseract() -> Optional[str]:
    """Resolve the standard Tesseract OCR executable path."""
    if TESSERACT_CMD and os.path.isfile(TESSERACT_CMD):
        return TESSERACT_CMD

    found = shutil.which("tesseract")
    if found:
        return found

    candidates = [
        r"C:\Program Files\Tesseract-OCR\tesseract.exe",
        r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
        os.path.join(os.environ.get("LOCALAPPDATA", ""), r"Programs\Tesseract-OCR\tesseract.exe"),
    ]
    for path in candidates:
        if path and os.path.isfile(path):
            return path
    return None


def _configure_pytesseract() -> Optional[str]:
    tess_path = find_tesseract()
    if tess_path:
        pytesseract.pytesseract.tesseract_cmd = tess_path
    return tess_path


# ── Pattern Matching Helpers ─────────────────────────────────

def _compile_target_pattern(target_id: str) -> re.Pattern:
    """
    Boundary-safe case-insensitive regex for an Order ID or Spec Key.
    Prevents 'ORD-10001-1' from matching inside 'ORD-10001-10'.
    """
    escaped = re.escape(target_id.strip())
    return re.compile(rf"(?<![A-Za-z0-9]){escaped}(?![A-Za-z0-9])", re.IGNORECASE)


def _text_matches_target(text: str, target_id: str) -> bool:
    if not text or not target_id:
        return False
    return bool(_compile_target_pattern(target_id).search(text))


# ── Low-Level Page Decoders ──────────────────────────────────

def _decode_1d_barcodes_on_page(
    page: fitz.Page,
    dpi: int = DEFAULT_BARCODE_DPI,
) -> list[str]:
    """
    Decode all 1D linear barcodes on a PDF page.
    Fast-path crops top 30%, falls back to bottom 30% (180° flipped), then full page.
    """
    rect = page.rect
    w, h = rect.width, rect.height
    zoom = dpi / 72.0
    mat = fitz.Matrix(zoom, zoom)

    regions = [
        (fitz.Rect(0, 0, w, h * 0.32), False),         # Top band (standard header)
        (fitz.Rect(0, h * 0.68, w, h), True),          # Bottom band (180° rotated scan)
        (rect, False),                                  # Full page fallback
    ]

    found_values: list[str] = []
    seen: set[str] = set()

    for clip, rotate_180 in regions:
        pix = page.get_pixmap(matrix=mat, colorspace=fitz.csGRAY, clip=clip)
        img = Image.frombytes("L", (pix.width, pix.height), pix.samples)
        if rotate_180:
            img = img.rotate(180)
        decoded = decode_barcodes(img)
        for item in decoded:
            if item.type == "QRCODE":
                continue
            val = item.data.decode("utf-8", errors="ignore").strip()
            if val and val not in seen:
                seen.add(val)
                found_values.append(val)
        if found_values:
            break

    return found_values


def _ocr_page_text(
    page: fitz.Page,
    dpi: int = 150,
    try_rotated_180: bool = True,
    target_check: Optional[Callable[[str], bool]] = None,
) -> str:
    """
    Run Tesseract OCR (`--psm 6`) on a rendered PDF page.
    When `try_rotated_180` is True and upright text fails `target_check` (or is tiny),
    automatically retries on a 180°-rotated image to handle upside-down scans.
    """
    tess_path = _configure_pytesseract()
    if not tess_path:
        raise RuntimeError(
            "Tesseract OCR executable not found. Install Tesseract OCR or set TESSERACT_CMD in .env."
        )

    zoom = dpi / 72.0
    pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), colorspace=fitz.csGRAY)
    img = Image.frombytes("L", (pix.width, pix.height), pix.samples)

    upright_text = pytesseract.image_to_string(img, lang="eng", config="--psm 6") or ""
    if not try_rotated_180:
        return upright_text

    if target_check is not None:
        if target_check(upright_text):
            return upright_text
        rotated_text = pytesseract.image_to_string(img.rotate(180), lang="eng", config="--psm 6") or ""
        return f"{upright_text}\n{rotated_text}"

    # No specific target check (e.g. multi-order scan): check if upright looks garbled/empty
    alnum_count = sum(ch.isalnum() for ch in upright_text)
    if alnum_count >= 12:
        return upright_text
    rotated_text = pytesseract.image_to_string(img.rotate(180), lang="eng", config="--psm 6") or ""
    return f"{upright_text}\n{rotated_text}"


# ── Single-Document Multi-Order Detection ────────────────────

def detect_pages_in_document(
    doc: fitz.Document,
    targets: list[str],
    *,
    method: str = "barcode",
    boundary_scan: bool = False,
    ocr_enabled: bool = False,
    barcode_dpi: int = DEFAULT_BARCODE_DPI,
    cancel_event: Optional[threading.Event] = None,
) -> tuple[dict[str, list[int]], dict[str, str]]:
    """
    Scan a PDF document ONCE for all target IDs.

    Args:
        doc: Opened fitz.Document.
        targets: Target identifiers (Order IDs or Spec Keys) to locate.
        method: "barcode", "text", or "auto".
        boundary_scan: When True, scans pages sequentially: once a target starts
                       on page P, continuation pages without a new order barcode/header
                       are included until a different order marker appears.
        ocr_enabled: Enables Tesseract OCR fallback on scanned/image-only pages.

    Returns:
        (pages_by_target, method_by_target)
          pages_by_target: { target_id: [1-based page numbers] }
          method_by_target: { target_id: "barcode" | "boundary_range" | "text" | "ocr" }
    """
    clean_targets = list(dict.fromkeys(t.strip() for t in targets if t and t.strip()))
    pages_by_target: dict[str, list[int]] = {t: [] for t in clean_targets}
    method_by_target: dict[str, str] = {}
    if not clean_targets or len(doc) == 0:
        return pages_by_target, method_by_target

    compiled_patterns = {t: _compile_target_pattern(t) for t in clean_targets}
    dpi = max(72, min(300, int(barcode_dpi or DEFAULT_BARCODE_DPI)))
    total_pages = len(doc)

    # Generic pattern to detect ANY new order header barcode when boundary_scan is active
    # (e.g. a barcode belonging to another order not in our requested list stops the range)
    generic_order_barcode_re = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{4,32}$")

    if boundary_scan:
        active_target: Optional[str] = None
        for idx in range(total_pages):
            if cancel_event and cancel_event.is_set():
                break

            page = doc[idx]
            page_num = idx + 1
            matched_on_page: Optional[str] = None
            hit_method = ""
            saw_other_marker = False

            # Step 1: 1D Barcode scan (primary for boundary scan)
            if method in ("barcode", "barcode_text", "text_barcode", "auto"):
                barcodes = _decode_1d_barcodes_on_page(page, dpi=dpi)
                for code in barcodes:
                    for t in clean_targets:
                        if compiled_patterns[t].search(code):
                            matched_on_page = t
                            hit_method = "boundary_range"
                            break
                    if matched_on_page:
                        break
                if not matched_on_page and any(generic_order_barcode_re.match(b) for b in barcodes):
                    saw_other_marker = True

            # Step 2: Digital text check
            if not matched_on_page and not saw_other_marker and method in ("text", "barcode_text", "text_barcode", "auto"):
                text = page.get_text() or ""
                for t in clean_targets:
                    if compiled_patterns[t].search(text):
                        matched_on_page = t
                        hit_method = "boundary_range"
                        break

            # Step 3: OCR fallback (for scanned pages with missing/damaged barcodes)
            if not matched_on_page and not saw_other_marker and ocr_enabled:
                digital_text = (page.get_text() or "").strip()
                if len(digital_text) < 20:
                    try:
                        ocr_text = _ocr_page_text(
                            page,
                            dpi=150,
                            try_rotated_180=True,
                            target_check=lambda txt: any(p.search(txt) for p in compiled_patterns.values()),
                        )
                        for t in clean_targets:
                            if compiled_patterns[t].search(ocr_text):
                                matched_on_page = t
                                hit_method = "boundary_range+ocr"
                                break
                        # If OCR reveals a different Order ID line (e.g., ORD-XXXXX-Y), stop previous range
                        if not matched_on_page:
                            other_ids = re.findall(r"\b[A-Z]{2,5}-\d{4,}-\d{1,3}\b", ocr_text, re.IGNORECASE)
                            if other_ids and not any(
                                any(p.search(oid) for p in compiled_patterns.values()) for oid in other_ids
                            ):
                                saw_other_marker = True
                    except Exception as exc:
                        logger.warning("OCR error on page %d: %s", page_num, exc)

            if matched_on_page:
                active_target = matched_on_page
                pages_by_target[active_target].append(page_num)
                method_by_target.setdefault(active_target, hit_method)
            elif saw_other_marker:
                active_target = None
            elif active_target is not None:
                # Continuation page belonging to the active order
                pages_by_target[active_target].append(page_num)

        return pages_by_target, method_by_target

    # Standard page-by-page matching (non-range mode)
    for idx in range(total_pages):
        if cancel_event and cancel_event.is_set():
            break

        page = doc[idx]
        page_num = idx + 1
        page_hits: dict[str, str] = {}

        # Define method priority chain
        if method == "barcode":
            chain = ["barcode"]
        elif method == "text":
            chain = ["text"]
        elif method == "text_barcode":
            chain = ["text", "barcode"]
        else:
            chain = ["barcode", "text"]

        if ocr_enabled:
            chain.append("ocr")

        digital_text: Optional[str] = None
        barcodes: Optional[list[str]] = None

        for step in chain:
            remaining = [t for t in clean_targets if t not in page_hits]
            if not remaining:
                break

            if step == "barcode":
                if barcodes is None:
                    barcodes = _decode_1d_barcodes_on_page(page, dpi=dpi)
                for code in barcodes:
                    for t in remaining:
                        if compiled_patterns[t].search(code):
                            page_hits[t] = "barcode"

            elif step == "text":
                if digital_text is None:
                    digital_text = page.get_text() or ""
                if digital_text.strip():
                    for t in remaining:
                        if compiled_patterns[t].search(digital_text):
                            page_hits[t] = "text"

            elif step == "ocr":
                if digital_text is None:
                    digital_text = page.get_text() or ""
                # Run OCR when page has little/no searchable text or previous steps found nothing
                if not page_hits or len(digital_text.strip()) < 20:
                    try:
                        ocr_text = _ocr_page_text(
                            page,
                            dpi=150,
                            try_rotated_180=True,
                            target_check=lambda txt, rem=remaining: any(
                                compiled_patterns[t].search(txt) for t in rem
                            ),
                        )
                        for t in remaining:
                            if compiled_patterns[t].search(ocr_text):
                                page_hits[t] = "ocr"
                    except Exception as exc:
                        logger.warning("OCR error on page %d: %s", page_num, exc)

        for t, hit_m in page_hits.items():
            pages_by_target[t].append(page_num)
            method_by_target.setdefault(t, hit_m)

    return pages_by_target, method_by_target


# ── Unified Pipeline Orchestrator ────────────────────────────

def _resolve_files_for_orders(
    folder_input: str,
    entries: list[dict[str, str]],
    doc_type: str,
    is_drive: bool,
    entire_file: bool = False,
) -> dict[str, list[dict]]:
    """
    Resolve candidate PDFs for each Order ID.

    Lookup priority:
      - order_info:
          1. Exact Order ID filename match
          2. Parent key fallback (e.g. 'ORD-10001-1' -> 'ORD-10001')
      - specifications:
          1. Explicit Spec Key (if provided in column 2)
          2. Exact Order ID filename match
          3. Parent key fallback (only when entire_file=False, or if exact keys returned nothing)
    """
    if not folder_input or not entries:
        return {e["orderId"]: [] for e in entries}

    # Build primary exact keys + fallback parent keys
    exact_keys: list[str] = []
    parent_keys: list[str] = []

    for e in entries:
        oid = e["orderId"]
        spec_key = e.get("specKey", "")
        if doc_type == "specifications" and spec_key:
            exact_keys.append(spec_key)
        exact_keys.append(oid)
        parent = extract_parent_key(oid)
        if parent and parent != oid:
            parent_keys.append(parent)

    all_keys = list(dict.fromkeys(exact_keys + parent_keys))
    raw_map = find_all_pdfs_batch(
        folder_input,
        all_keys,
        is_drive=is_drive,
        allow_hyphen_child=False,
    )

    resolved: dict[str, list[dict]] = {}
    for e in entries:
        oid = e["orderId"]
        spec_key = e.get("specKey", "")
        parent = extract_parent_key(oid)
        candidates: list[dict] = []

        if doc_type == "specifications" and spec_key:
            candidates = [f for f in raw_map.get(spec_key, []) if f.get("found")]

        if not candidates:
            candidates = [f for f in raw_map.get(oid, []) if f.get("found")]

        if not candidates and parent and parent != oid:
            if not entire_file or doc_type == "order_info":
                candidates = [f for f in raw_map.get(parent, []) if f.get("found")]

        # Deduplicate files by file_id
        deduped: list[dict] = []
        seen_fids: set[str] = set()
        for f in candidates:
            fid = f.get("file_id") or f.get("path") or f.get("name", "")
            if fid and fid not in seen_fids:
                seen_fids.add(fid)
                deduped.append(f)
        resolved[oid] = deduped

    return resolved


def run_auto_detect_all(
    order_entries: list[dict[str, str]],
    folder_inputs: dict[str, str],
    options: dict[str, dict],
    cancel_event: Optional[threading.Event] = None,
    progress_cb: Optional[Callable[[dict], None]] = None,
) -> dict:
    """
    Execute the complete unified detection pipeline across Order Info and
    Specifications folders, populating AUTO_DETECT_RAM_CACHE in a single pass.
    """
    t0 = time.perf_counter()
    clear_ram_cache()

    def _emit(payload: dict) -> None:
        if progress_cb:
            progress_cb(payload)

    order_ids = [e["orderId"] for e in order_entries]
    spec_key_map = {e["orderId"]: e.get("specKey", "") for e in order_entries}

    oi_opts = options.get("order_info", {})
    sp_opts = options.get("specifications", {})

    oi_folder = str(folder_inputs.get("order_info", "")).strip()
    sp_folder = str(folder_inputs.get("specifications", "")).strip()

    errors: list[str] = []

    _emit({
        "phase": "search",
        "message": "Discovering matching PDF files across folders…",
        "current": 0,
        "total": len(order_ids),
    })

    # Step 1: Discover candidate files for both folders in parallel
    resolved_by_type: dict[str, dict[str, list[dict]]] = {
        "order_info": {oid: [] for oid in order_ids},
        "specifications": {oid: [] for oid in order_ids},
    }

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        fut_oi = pool.submit(
            _resolve_files_for_orders,
            oi_folder,
            order_entries,
            "order_info",
            bool(oi_opts.get("is_drive", False)),
            False,
        ) if oi_folder else None

        fut_sp = pool.submit(
            _resolve_files_for_orders,
            sp_folder,
            order_entries,
            "specifications",
            bool(sp_opts.get("is_drive", False)),
            bool(sp_opts.get("entire_file", False)),
        ) if sp_folder else None

        if fut_oi is not None:
            try:
                resolved_by_type["order_info"] = fut_oi.result()
            except Exception as exc:
                errors.append(f"Order Info folder search failed: {exc}")

        if fut_sp is not None:
            try:
                resolved_by_type["specifications"] = fut_sp.result()
            except Exception as exc:
                errors.append(f"Specifications folder search failed: {exc}")

    # Step 2: Group orders by shared file so each PDF is opened & scanned only ONCE
    assembly: dict[str, dict[str, list[dict]]] = {
        oid: {"order_info": [], "specifications": []} for oid in order_ids
    }
    summary: dict[str, dict] = {
        oid: {
            "orderId": oid,
            "specKey": spec_key_map.get(oid, ""),
            "orderInfoPages": 0,
            "specPages": 0,
            "specRawPages": None,
            "orderInfoMethod": "",
            "specMethod": "",
            "orderInfoFiles": [],
            "specFiles": [],
        }
        for oid in order_ids
    }

    # Build temporary per-order PDF buffers in RAM for zero-I/O preview & export
    ram_docs: dict[tuple[str, str], fitz.Document] = {}

    def _append_to_ram_doc(oid: str, doc_type: str, src_doc: fitz.Document, page_nums: list[int]) -> None:
        key = (oid, doc_type)
        out = ram_docs.get(key)
        if out is None:
            out = fitz.open()
            ram_docs[key] = out
        for p in page_nums:
            if 1 <= p <= len(src_doc):
                out.insert_pdf(src_doc, from_page=p - 1, to_page=p - 1)

    try:
        # ── Process Order Info Folder ────────────────────────
        oi_file_groups: dict[str, tuple[dict, list[str]]] = {}
        for oid in order_ids:
            for f in resolved_by_type["order_info"].get(oid, []):
                fid = f.get("file_id") or f.get("path", "")
                if fid not in oi_file_groups:
                    oi_file_groups[fid] = (f, [oid])
                elif oid not in oi_file_groups[fid][1]:
                    oi_file_groups[fid][1].append(oid)

        total_files = len(oi_file_groups)
        for f_idx, (fid, (f_meta, oids_for_file)) in enumerate(oi_file_groups.items(), start=1):
            if cancel_event and cancel_event.is_set():
                break

            fname = f_meta.get("name", os.path.basename(fid))
            _emit({
                "phase": "detect",
                "docType": "order_info",
                "fileName": fname,
                "current": f_idx,
                "total": max(total_files, 1),
                "message": f"Scanning Order Info: {fname}",
            })

            source = f_meta.get("bytes") or f_meta.get("path") or get_file_source(fid)
            if not source:
                continue

            doc = open_pdf_smart(source)
            try:
                pages_map, methods_map = detect_pages_in_document(
                    doc,
                    oids_for_file,
                    method=str(oi_opts.get("method", "barcode")),
                    boundary_scan=bool(oi_opts.get("boundary_scan", False)),
                    ocr_enabled=bool(oi_opts.get("ocr_enabled", False)),
                    barcode_dpi=int(oi_opts.get("barcode_dpi", DEFAULT_BARCODE_DPI)),
                    cancel_event=cancel_event,
                )
                for oid in oids_for_file:
                    matched_pages = pages_map.get(oid, [])
                    if not matched_pages:
                        continue
                    _append_to_ram_doc(oid, "order_info", doc, matched_pages)
                    for p in matched_pages:
                        assembly[oid]["order_info"].append({
                            "fileId": fid,
                            "fileName": fname,
                            "fileIdx": f_idx - 1,
                            "pageIndex": p,
                            "method": methods_map.get(oid, "barcode"),
                        })
                    summary[oid]["orderInfoPages"] += len(matched_pages)
                    if not summary[oid]["orderInfoMethod"]:
                        summary[oid]["orderInfoMethod"] = methods_map.get(oid, "")
                    if fname not in summary[oid]["orderInfoFiles"]:
                        summary[oid]["orderInfoFiles"].append(fname)
            except Exception as exc:
                errors.append(f"Order Info scan error ({fname}): {exc}")
            finally:
                doc.close()

        # ── Process Specifications Folder ────────────────────
        entire_file = bool(sp_opts.get("entire_file", False))
        dedup_enabled = bool(sp_opts.get("dedup_enabled", False))
        sp_method = str(sp_opts.get("method", "text"))
        sp_ocr = bool(sp_opts.get("ocr_enabled", False))

        sp_file_groups: dict[str, tuple[dict, list[str]]] = {}
        for oid in order_ids:
            for f in resolved_by_type["specifications"].get(oid, []):
                fid = f.get("file_id") or f.get("path", "")
                if fid not in sp_file_groups:
                    sp_file_groups[fid] = (f, [oid])
                elif oid not in sp_file_groups[fid][1]:
                    sp_file_groups[fid][1].append(oid)

        total_sp_files = len(sp_file_groups)
        for f_idx, (fid, (f_meta, oids_for_file)) in enumerate(sp_file_groups.items(), start=1):
            if cancel_event and cancel_event.is_set():
                break

            fname = f_meta.get("name", os.path.basename(fid))
            _emit({
                "phase": "detect",
                "docType": "specifications",
                "fileName": fname,
                "current": f_idx,
                "total": max(total_sp_files, 1),
                "message": f"Processing Specifications: {fname}",
            })

            source = f_meta.get("bytes") or f_meta.get("path") or get_file_source(fid)
            if not source:
                continue

            doc = open_pdf_smart(source)
            try:
                if entire_file:
                    if dedup_enabled:
                        kept_pages, raw_total = detect_unique_pages_dedup(doc, return_total=True)
                        hit_method = "entire_file+dedup"
                    else:
                        raw_total = len(doc)
                        kept_pages = list(range(1, raw_total + 1))
                        hit_method = "entire_file"

                    for oid in oids_for_file:
                        _append_to_ram_doc(oid, "specifications", doc, kept_pages)
                        for p in kept_pages:
                            assembly[oid]["specifications"].append({
                                "fileId": fid,
                                "fileName": fname,
                                "fileIdx": f_idx - 1,
                                "pageIndex": p,
                                "method": hit_method,
                            })
                        summary[oid]["specPages"] += len(kept_pages)
                        if dedup_enabled:
                            summary[oid]["specRawPages"] = (summary[oid]["specRawPages"] or 0) + raw_total
                        summary[oid]["specMethod"] = hit_method
                        if fname not in summary[oid]["specFiles"]:
                            summary[oid]["specFiles"].append(fname)
                else:
                    # Build target strings per order: prefer Spec Key if set, also allow Order ID
                    target_to_oids: dict[str, list[str]] = {}
                    for oid in oids_for_file:
                        skey = spec_key_map.get(oid, "")
                        primary = skey or oid
                        target_to_oids.setdefault(primary, []).append(oid)
                        if skey and skey != oid:
                            target_to_oids.setdefault(oid, []).append(oid)

                    pages_map, methods_map = detect_pages_in_document(
                        doc,
                        list(target_to_oids.keys()),
                        method=sp_method,
                        boundary_scan=False,
                        ocr_enabled=sp_ocr,
                        cancel_event=cancel_event,
                    )

                    for oid in oids_for_file:
                        skey = spec_key_map.get(oid, "")
                        matched_pages = pages_map.get(skey, []) if skey else []
                        hit_method = methods_map.get(skey, "") if matched_pages else ""
                        if not matched_pages:
                            matched_pages = pages_map.get(oid, [])
                            hit_method = methods_map.get(oid, "")
                        if not matched_pages:
                            continue

                        raw_count = len(matched_pages)
                        if dedup_enabled and len(matched_pages) > 1:
                            # Build temporary sub-document to run Cluster-Jump dedup on matched pages
                            sub_doc = fitz.open()
                            try:
                                for p in matched_pages:
                                    sub_doc.insert_pdf(doc, from_page=p - 1, to_page=p - 1)
                                kept_rel = detect_unique_pages_dedup(sub_doc)
                                matched_pages = [matched_pages[r - 1] for r in kept_rel if 1 <= r <= len(matched_pages)]
                                hit_method = f"{hit_method}+dedup" if hit_method else "dedup"
                                summary[oid]["specRawPages"] = (summary[oid]["specRawPages"] or 0) + raw_count
                            finally:
                                sub_doc.close()

                        _append_to_ram_doc(oid, "specifications", doc, matched_pages)
                        for p in matched_pages:
                            assembly[oid]["specifications"].append({
                                "fileId": fid,
                                "fileName": fname,
                                "fileIdx": f_idx - 1,
                                "pageIndex": p,
                                "method": hit_method or sp_method,
                            })
                        summary[oid]["specPages"] += len(matched_pages)
                        if not summary[oid]["specMethod"]:
                            summary[oid]["specMethod"] = hit_method or sp_method
                        if fname not in summary[oid]["specFiles"]:
                            summary[oid]["specFiles"].append(fname)
            except Exception as exc:
                errors.append(f"Specifications scan error ({fname}): {exc}")
            finally:
                doc.close()

        # Serialize all per-order RAM docs into AUTO_DETECT_RAM_CACHE
        with _RAM_CACHE_LOCK:
            for (oid, doc_type), rdoc in ram_docs.items():
                if len(rdoc) > 0:
                    AUTO_DETECT_RAM_CACHE[f"{oid}__{doc_type}"] = rdoc.tobytes(garbage=1, deflate=True)
    finally:
        for rdoc in ram_docs.values():
            try:
                rdoc.close()
            except Exception:
                pass

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    return {
        "success": True,
        "cancelled": bool(cancel_event and cancel_event.is_set()),
        "assembly": assembly,
        "summary": summary,
        "errors": errors,
        "elapsedMs": elapsed_ms,
    }
