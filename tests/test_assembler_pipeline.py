"""End-to-end pipeline tests covering all 3 synthetic offline demo scenarios."""

from __future__ import annotations

import pymupdf as fitz

from backend.pdf_detector import AUTO_DETECT_RAM_CACHE, find_tesseract, run_auto_detect_all
from backend.pdf_processor import export_ram_packets
from backend.sample_service import load_sample_scenario


def test_scenario_1_standard_barcode_text_and_spec_key(tmp_path):
    sc = load_sample_scenario("scenario_1_standard")
    assert sc["success"] is True

    result = run_auto_detect_all(
        sc["entries"],
        {"order_info": sc["orderInfoFolder"], "specifications": sc["specificationsFolder"]},
        sc["options"],
    )
    assert result["success"] is True
    assert result["errors"] == []

    # ORD-10001-1 -> Order Info p.2 + Specs p.1
    assert [x["pageIndex"] for x in result["assembly"]["ORD-10001-1"]["order_info"]] == [2]
    assert [x["pageIndex"] for x in result["assembly"]["ORD-10001-1"]["specifications"]] == [1]

    # ORD-10001-2 (with Spec Key SPEC-8802) -> Order Info p.3 + Specs p.3
    assert [x["pageIndex"] for x in result["assembly"]["ORD-10001-2"]["order_info"]] == [3]
    assert [x["pageIndex"] for x in result["assembly"]["ORD-10001-2"]["specifications"]] == [3]

    # Verify vector merge export produces a single 4-page print-ready PDF
    exp = export_ram_packets(
        [e["orderId"] for e in sc["entries"]],
        AUTO_DETECT_RAM_CACHE,
        str(tmp_path),
        mode="merge",
    )
    assert exp["success"] is True
    assert exp["file_count"] == 1
    assert exp["page_count"] == 4
    with fitz.open(exp["files"][0]) as out_doc:
        assert len(out_doc) == 4


def test_scenario_2_boundary_range_scan_and_180_rotation(tmp_path):
    sc = load_sample_scenario("scenario_2_boundary_ocr")
    assert sc["success"] is True

    has_tess = find_tesseract() is not None
    options = sc["options"]
    if not has_tess:
        # Still verify Boundary Range Scan + 180-degree barcode detection without Tesseract
        options = {
            "order_info": {**options["order_info"], "ocr_enabled": False},
            "specifications": {**options["specifications"], "ocr_enabled": False},
        }

    result = run_auto_detect_all(
        sc["entries"],
        {"order_info": sc["orderInfoFolder"], "specifications": sc["specificationsFolder"]},
        options,
    )
    assert result["success"] is True

    # ORD-20001-1 spans pages 1, 2, 3 and MUST stop cleanly before ORD-20001-9 on page 4
    assert [x["pageIndex"] for x in result["assembly"]["ORD-20001-1"]["order_info"]] == [1, 2, 3]
    # ORD-20001-2 is rotated 180 degrees on page 5
    assert [x["pageIndex"] for x in result["assembly"]["ORD-20001-2"]["order_info"]] == [5]

    if has_tess:
        # Scanned raster specs (page 1 upright, page 2 rotated 180°) matched via Tesseract OCR
        assert [x["pageIndex"] for x in result["assembly"]["ORD-20001-1"]["specifications"]] == [1]
        assert [x["pageIndex"] for x in result["assembly"]["ORD-20001-2"]["specifications"]] == [2]


def test_scenario_3_entire_spec_and_cluster_jump_dedup(tmp_path):
    sc = load_sample_scenario("scenario_3_entire_dedup")
    assert sc["success"] is True

    result = run_auto_detect_all(
        sc["entries"],
        {"order_info": sc["orderInfoFolder"], "specifications": sc["specificationsFolder"]},
        sc["options"],
    )
    assert result["success"] is True
    assert result["errors"] == []

    oid = "ORD-30001-1"
    assert [x["pageIndex"] for x in result["assembly"][oid]["order_info"]] == [1]
    assert [x["pageIndex"] for x in result["assembly"][oid]["specifications"]] == [1, 9, 17]
    assert result["summary"][oid]["specFiles"] == ["ORD-30001-1_spec.pdf"]
    assert result["summary"][oid]["specRawPages"] == 24
    assert result["summary"][oid]["specPages"] == 3

    exp = export_ram_packets([oid], AUTO_DETECT_RAM_CACHE, str(tmp_path), mode="split")
    assert exp["success"] is True
    assert exp["file_count"] == 1
    assert exp["page_count"] == 4
    with fitz.open(exp["files"][0]) as out_doc:
        assert len(out_doc) == 4
