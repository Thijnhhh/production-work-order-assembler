"""Unit tests for backend/pdf_deduplicator.py (Cluster-Jump Binary Search)."""

from __future__ import annotations

import os

import pymupdf as fitz

from backend.pdf_deduplicator import detect_unique_pages_dedup


def test_cluster_jump_dedup_text_mode(sample_root):
    spec_pdf = os.path.join(
        sample_root,
        "scenario_3_entire_dedup",
        "specifications",
        "ORD-30001-1_spec.pdf",
    )
    kept, total = detect_unique_pages_dedup(spec_pdf, return_total=True)
    assert total == 24
    # 3 contiguous SKU clusters x 8 copies each -> first page of each cluster: 1, 9, 17
    assert kept == [1, 9, 17]


def test_cluster_jump_dedup_barcode_only_fallback(sample_root):
    """Rasterize the 24-page spec PDF (zero text layer) to verify barcode fallback mode."""
    spec_pdf = os.path.join(
        sample_root,
        "scenario_3_entire_dedup",
        "specifications",
        "ORD-30001-1_spec.pdf",
    )
    src = fitz.open(spec_pdf)
    raster_doc = fitz.open()
    try:
        for page in src:
            pix = page.get_pixmap(dpi=150, alpha=False)
            new_p = raster_doc.new_page(width=page.rect.width, height=page.rect.height)
            new_p.insert_image(new_p.rect, stream=pix.tobytes("png"))

        kept, total = detect_unique_pages_dedup(raster_doc, return_total=True)
        assert total == 24
        assert kept == [1, 9, 17]
    finally:
        src.close()
        raster_doc.close()
