"""Unit tests for backend/pdf_processor.py."""

from __future__ import annotations

import os

import pymupdf as fitz

from backend.pdf_processor import (
    export_ram_packets,
    generate_merged_filename,
    save_pdf_safely,
)


def test_generate_merged_filename_groups_order_lines():
    name = generate_merged_filename(["ORD-10001-2", "ORD-10001-1", "ORD-10002-1"])
    assert name == "ORD-10001-1,2 ORD-10002-1"


def test_save_pdf_safely_respects_windows_max_path(tmp_path):
    doc = fitz.open()
    doc.new_page(width=200, height=200)
    try:
        very_long_name = "ORD-" + "9" * 300
        saved = save_pdf_safely(doc, str(tmp_path), very_long_name)
        assert os.path.isfile(saved)
        assert len(os.path.abspath(saved)) <= 259
    finally:
        doc.close()


def test_export_ram_packets_merge_and_split(tmp_path):
    def _make_pdf_bytes(label: str, pages: int) -> bytes:
        d = fitz.open()
        try:
            for i in range(1, pages + 1):
                p = d.new_page(width=300, height=300)
                p.insert_text((30, 50), f"{label} p{i}")
            return d.tobytes()
        finally:
            d.close()

    ram_cache = {
        "ORD-1__order_info": _make_pdf_bytes("ORD-1 OI", 1),
        "ORD-1__specifications": _make_pdf_bytes("ORD-1 SP", 2),
        "ORD-2__order_info": _make_pdf_bytes("ORD-2 OI", 1),
        "ORD-2__specifications": _make_pdf_bytes("ORD-2 SP", 1),
    }

    # Merge export -> 1 PDF with 5 pages
    merge_dir = tmp_path / "merge"
    res_merge = export_ram_packets(["ORD-1", "ORD-2"], ram_cache, str(merge_dir), mode="merge")
    assert res_merge["success"] is True
    assert res_merge["file_count"] == 1
    assert res_merge["page_count"] == 5
    with fitz.open(res_merge["files"][0]) as merged_doc:
        assert len(merged_doc) == 5

    # Split export -> 2 PDFs (3 pages + 2 pages)
    split_dir = tmp_path / "split"
    res_split = export_ram_packets(["ORD-1", "ORD-2"], ram_cache, str(split_dir), mode="split")
    assert res_split["success"] is True
    assert res_split["file_count"] == 2
    assert res_split["page_count"] == 5
