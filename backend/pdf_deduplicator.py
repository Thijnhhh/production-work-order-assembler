"""
backend/pdf_deduplicator.py
Cluster-Jump Binary Search PDF page deduplication engine for contiguous
repeated specification/label pages (e.g. EAN-13 / GTIN-13 SKU sheets).

Strategy (auto-detected on page 1):
  1. TEXT mode (fast path):
       Extracts searchable PDF text and matches a 13-digit numeric SKU/EAN-13 ID.
  2. BARCODE mode (fallback):
       Renders a progressive ROI at 150 DPI and decodes 1D barcodes via pyzbar.

Cluster-Jump Binary Search optimization:
  Assumes identical pages appear in contiguous clusters (A A A ... B B B ... C C C ...).
  Jumps forward with exponentially growing steps (1, 2, 4, 8, 16, ...) to pass
  over duplicates and binary-searches the exact start of the next cluster.
  Complexity: O(K * log(N / K)) page reads instead of O(N), where K is the number
  of unique clusters and N is the total page count.
"""

from __future__ import annotations

import re
from typing import Optional

import pymupdf as fitz
from PIL import Image
from pyzbar.pyzbar import decode as decode_barcodes

from backend.pdf_processor import open_pdf_smart

# 13-digit numeric SKU / EAN-13 pattern (solid or single-space separated)
_EAN13_PATTERN = re.compile(r"(?<!\d)(?<!\d )(?:\d{13}|\d(?: \d){12})(?! ?\d)")


def _extract_text_id(page: fitz.Page) -> Optional[str]:
    text = page.get_text() or ""
    if not text:
        return None
    match = _EAN13_PATTERN.search(text)
    return match.group(0).replace(" ", "") if match else None


def _scan_barcode(
    page: fitz.Page,
    clip: fitz.Rect,
    dpi: int = 150,
) -> tuple[Optional[str], Optional[fitz.Rect]]:
    pix = page.get_pixmap(dpi=dpi, colorspace=fitz.csGRAY, clip=clip)
    pil_img = Image.frombytes("L", (pix.width, pix.height), pix.samples)
    decoded = decode_barcodes(pil_img)
    for item in decoded:
        if item.type != "QRCODE":
            scale = 72.0 / dpi
            rect = fitz.Rect(
                clip.x0 + item.rect.left * scale,
                clip.y0 + item.rect.top * scale,
                clip.x0 + (item.rect.left + item.rect.width) * scale,
                clip.y0 + (item.rect.top + item.rect.height) * scale,
            )
            return item.data.decode("utf-8", errors="ignore").strip(), rect
    return None, None


def _determine_crop_rect(page: fitz.Page) -> tuple[fitz.Rect, Optional[str]]:
    """Progressive ROI search on page 1 to lock onto the barcode region."""
    w, h = page.rect.width, page.rect.height
    regions = [
        fitz.Rect(0, h * 0.5, w * 0.5, h),  # bottom-left quarter
        fitz.Rect(0, 0, w * 0.5, h),        # left half
        page.rect,                           # full page
    ]
    for region in regions:
        val, exact = _scan_barcode(page, region)
        if val and exact:
            pad_x = max(18.0, exact.width * 0.25)
            pad_y = max(18.0, exact.height * 0.35)
            tight = fitz.Rect(
                max(0.0, exact.x0 - pad_x),
                max(0.0, exact.y0 - pad_y),
                min(w, exact.x1 + pad_x),
                min(h, exact.y1 + pad_y),
            )
            return tight, val
    return page.rect, None


def detect_unique_pages_dedup(
    pdf_source: "str | bytes | fitz.Document",
    *,
    return_total: bool = False,
) -> "list[int] | tuple[list[int], int]":
    """
    Identify 1-based page numbers representing the first unique page of every
    contiguous SKU/EAN-13 cluster using Exponential Cluster-Jump + Binary Search.

    If no recognizable 13-digit text or 1D barcode exists on page 1, safely falls
    back to keeping all pages in original order.

    Returns:
        list[int] of 1-based page indices (or (kept_pages, total_pages) when return_total=True).
    """
    owns_doc = not isinstance(pdf_source, fitz.Document)
    doc = open_pdf_smart(pdf_source) if owns_doc else pdf_source

    try:
        total_pages = len(doc)
        if total_pages == 0:
            return ([], 0) if return_total else []
        if total_pages == 1:
            return ([1], 1) if return_total else [1]

        # Auto-detect fast TEXT mode vs BARCODE mode on page 1
        first_text_id = _extract_text_id(doc[0])
        use_text_mode = first_text_id is not None
        tight_rect: Optional[fitz.Rect] = None
        first_id = first_text_id

        if not use_text_mode:
            tight_rect, first_id = _determine_crop_rect(doc[0])

        # If page 1 has neither 13-digit ID nor 1D barcode, avoid dropping pages
        if not first_id:
            all_pages = list(range(1, total_pages + 1))
            return (all_pages, total_pages) if return_total else all_pages

        id_cache: dict[int, Optional[str]] = {0: first_id}

        def _get_page_id(idx: int) -> Optional[str]:
            if idx in id_cache:
                return id_cache[idx]
            page = doc[idx]
            if use_text_mode:
                val = _extract_text_id(page)
            else:
                assert tight_rect is not None
                val, _ = _scan_barcode(page, tight_rect)
                if val is None:
                    val, _ = _scan_barcode(page, page.rect)
            id_cache[idx] = val
            return val

        kept_pages: list[int] = []
        seen_ids: set[str] = set()
        curr = 0

        while curr < total_pages:
            curr_id = _get_page_id(curr)
            if curr_id is None:
                kept_pages.append(curr + 1)
                curr += 1
                continue

            if curr_id not in seen_ids:
                seen_ids.add(curr_id)
                kept_pages.append(curr + 1)

            # Exponential forward jump while ID stays identical
            step = 1
            lo = curr
            hi = curr
            while curr + step < total_pages:
                probe = curr + step
                if _get_page_id(probe) == curr_id:
                    lo = probe
                    step *= 2
                else:
                    hi = probe
                    break
            else:
                # Reached end of document inside the same cluster
                if lo == total_pages - 1 or _get_page_id(total_pages - 1) == curr_id:
                    break
                hi = total_pages - 1

            # Binary search exact transition point between lo (same ID) and hi (different ID)
            while hi - lo > 1:
                mid = (lo + hi) // 2
                if _get_page_id(mid) == curr_id:
                    lo = mid
                else:
                    hi = mid

            curr = hi

        return (kept_pages, total_pages) if return_total else kept_pages
    finally:
        if owns_doc:
            doc.close()
