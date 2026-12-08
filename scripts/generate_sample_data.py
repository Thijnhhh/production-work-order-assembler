"""
scripts/generate_sample_data.py
Generates 100% synthetic sample PDFs (with real scannable Code 128B & EAN-13
barcodes, multi-page boundary ranges, 180-degree rotated scans, and contiguous
repeated SKU pages) for the 3 offline demo scenarios under `sample_data/`.

Run from repo root:
    python scripts/generate_sample_data.py
"""

from __future__ import annotations

import json
import os
import sys

import pymupdf as fitz
from PIL import Image
from pyzbar.pyzbar import decode as decode_barcodes

REPO_ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
SAMPLE_ROOT = os.path.join(REPO_ROOT, "sample_data")

# ── Standard Code 128 Width Table (codes 0..106) ─────────────
# Each string gives alternating bar/space module widths (6 widths summing to 11;
# stop code 106 has 7 widths summing to 13).
_CODE128_WIDTHS = [
    "212222", "222122", "222221", "121223", "121322", "131222", "122213", "122312", "132212", "221213",
    "221312", "231212", "112232", "122132", "122231", "113222", "123122", "123221", "223211", "221132",
    "221231", "213212", "223112", "312131", "311222", "321122", "321221", "312212", "322112", "322211",
    "212123", "212321", "232121", "111323", "131123", "131321", "112313", "132113", "132311", "211313",
    "231113", "231311", "112133", "112331", "132131", "113123", "113321", "133121", "313121", "211331",
    "231131", "213113", "213311", "213131", "311123", "311321", "331121", "312113", "312311", "332111",
    "314111", "221411", "431111", "111224", "111422", "121124", "121421", "141122", "141221", "112214",
    "112412", "122114", "122411", "142112", "142211", "241211", "221114", "413111", "241112", "134111",
    "111242", "121142", "121241", "114212", "124112", "124211", "411212", "421112", "421211", "212141",
    "214121", "412121", "111143", "111341", "131141", "114113", "114311", "411113", "411311", "113141",
    "114131", "311141", "411131", "211412", "211214", "211232", "2331112",
]


def _encode_code128b(text: str) -> str:
    """Encode an ASCII string into a Code 128B bitstring ('1' = black bar, '0' = white space)."""
    codes = [104]  # Start Code B
    checksum = 104
    for pos, ch in enumerate(text, start=1):
        val = ord(ch) - 32
        if not (0 <= val <= 94):
            raise ValueError(f"Unsupported Code 128B character: {ch!r}")
        codes.append(val)
        checksum += val * pos
    codes.append(checksum % 103)
    codes.append(106)  # Stop

    bits: list[str] = ["0" * 12]  # Left quiet zone
    for code in codes:
        widths = _CODE128_WIDTHS[code]
        for idx, w in enumerate(widths):
            bits.append(("1" if idx % 2 == 0 else "0") * int(w))
    bits.append("0" * 12)  # Right quiet zone
    return "".join(bits)


# ── Standard EAN-13 Tables ───────────────────────────────────
_EAN_L = ["0001101", "0011001", "0010011", "0111101", "0100011", "0110001", "0101111", "0111011", "0110111", "0001011"]
_EAN_G = ["0100111", "0110011", "0011011", "0100001", "0011101", "0111001", "0000101", "0010001", "0001001", "0010111"]
_EAN_R = ["1110010", "1100110", "1101100", "1000010", "1011100", "1001110", "1010000", "1000100", "1001000", "1110100"]
_EAN_PARITY = ["LLLLLL", "LLGLGG", "LLGGLG", "LLGGGL", "LGLLGG", "LGGLLG", "LGGGLL", "LGLGLG", "LGLGGL", "LGGLGL"]


def _make_ean13(prefix12: str) -> str:
    digits = [int(c) for c in prefix12]
    if len(digits) != 12:
        raise ValueError("EAN-13 prefix must be 12 digits.")
    total = sum(d if i % 2 == 0 else d * 3 for i, d in enumerate(digits))
    check = (10 - (total % 10)) % 10
    return f"{prefix12}{check}"


def _encode_ean13(code13: str) -> str:
    if len(code13) != 13 or not code13.isdigit():
        raise ValueError(f"Invalid EAN-13: {code13}")
    first = int(code13[0])
    parity = _EAN_PARITY[first]
    bits = ["0" * 11, "101"]
    for i in range(1, 7):
        d = int(code13[i])
        bits.append(_EAN_L[d] if parity[i - 1] == "L" else _EAN_G[d])
    bits.append("01010")
    for i in range(7, 13):
        bits.append(_EAN_R[int(code13[i])])
    bits.append("101")
    bits.append("0" * 11)
    return "".join(bits)


def _draw_barcode(page: fitz.Page, bitstring: str, x: float, y: float, width: float, height: float) -> None:
    """Draw a crisp vector 1D barcode onto a PyMuPDF page."""
    module_w = width / len(bitstring)
    # White background behind quiet zones
    page.draw_rect(fitz.Rect(x, y, x + width, y + height), color=None, fill=(1, 1, 1))
    i = 0
    n = len(bitstring)
    while i < n:
        if bitstring[i] == "1":
            start = i
            while i < n and bitstring[i] == "1":
                i += 1
            bar_rect = fitz.Rect(
                x + start * module_w,
                y + 4,
                x + i * module_w,
                y + height - 4,
            )
            page.draw_rect(bar_rect, color=None, fill=(0, 0, 0))
        else:
            i += 1


def _verify_page_barcode(page: fitz.Page, expected: str) -> None:
    pix = page.get_pixmap(dpi=150, colorspace=fitz.csGRAY)
    img = Image.frombytes("L", (pix.width, pix.height), pix.samples)
    vals = [d.data.decode("utf-8", errors="ignore") for d in decode_barcodes(img)]
    if expected not in vals:
        raise RuntimeError(f"Barcode verification failed! Expected {expected!r}, got {vals!r}")


def _rasterize_doc(src_doc: fitz.Document, rotate_pages: dict[int, int] | None = None, dpi: int = 180) -> fitz.Document:
    """
    Convert every page of `src_doc` into a pure image-only PDF page (zero searchable text)
    to realistically simulate physical scanned documents.
    `rotate_pages`: { 1-based page number: degrees (e.g. 180) }
    """
    rotate_pages = rotate_pages or {}
    out = fitz.open()
    zoom = dpi / 72.0
    mat = fitz.Matrix(zoom, zoom)

    for idx, src_page in enumerate(src_doc, start=1):
        pix = src_page.get_pixmap(matrix=mat, alpha=False)
        img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        rot = rotate_pages.get(idx, 0)
        if rot:
            img = img.rotate(rot, expand=True)

        import io
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        new_page = out.new_page(width=src_page.rect.width, height=src_page.rect.height)
        new_page.insert_image(new_page.rect, stream=buf.getvalue())

    return out


# ── Scenario 1: Standard (Barcode + Text + Optional Spec Key) ───────────────

def build_scenario_1() -> None:
    base = os.path.join(SAMPLE_ROOT, "scenario_1_standard")
    oi_dir = os.path.join(base, "order_info")
    sp_dir = os.path.join(base, "specifications")
    os.makedirs(oi_dir, exist_ok=True)
    os.makedirs(sp_dir, exist_ok=True)

    # Order Info batch PDF: 4 pages containing 2 target orders + 2 unrelated orders
    oi_doc = fitz.open()
    pages_spec = [
        ("ORD-10001-9", "Batch Filler Order (Should be skipped)", "Item: Standard Hangtag — Qty: 500"),
        ("ORD-10001-1", "Production Work Order Sheet", "Item: Woven Care Label | Line 1 | Qty: 2,500 pcs"),
        ("ORD-10001-2", "Production Work Order Sheet", "Item: Thermal Barcode Sticker | Line 2 | Spec Ref: SPEC-8802"),
        ("ORD-10001-8", "Unrelated Order (Should be skipped)", "Item: Packaging Insert — Qty: 1,000"),
    ]
    for code, heading, details in pages_spec:
        page = oi_doc.new_page(width=595, height=842)
        _draw_barcode(page, _encode_code128b(code), x=140, y=42, width=315, height=64)
        _verify_page_barcode(page, code)
        page.insert_text((60, 145), heading, fontsize=18, fontname="helv")
        page.insert_text((60, 180), f"Order ID: {code}", fontsize=14, fontname="helv")
        page.insert_text((60, 212), details, fontsize=12, fontname="helv")
        page.insert_text((60, 250), "Synthetic sample document generated for offline demonstration.", fontsize=10, fontname="helv")

    oi_doc.save(os.path.join(oi_dir, "ORD-10001_orders.pdf"), deflate=True)
    oi_doc.close()

    # Specifications PDF: 3 pages (page 1 matches ORD-10001-1 directly, page 3 matches SPEC-8802)
    sp_doc = fitz.open()
    spec_pages = [
        ("Technical Drawing — Front View", "Reference Order: ORD-10001-1", "Dimensions: 45mm x 80mm | Ink: Black Matte"),
        ("Internal Template Index", "Reference: UNUSED-000", "Cover page — should not be selected."),
        ("Technical Drawing — Spec Sheet", "Drawing Code: SPEC-8802", "Material: Thermal Paper 120gsm | Finish: Satin"),
    ]
    for title, ref_line, body in spec_pages:
        page = sp_doc.new_page(width=595, height=842)
        page.draw_rect(fitz.Rect(45, 45, 550, 795), color=(0.2, 0.25, 0.35), width=1.5)
        page.insert_text((70, 100), title, fontsize=18, fontname="helv")
        page.insert_text((70, 140), ref_line, fontsize=14, fontname="helv")
        page.insert_text((70, 175), body, fontsize=12, fontname="helv")
        page.draw_rect(fitz.Rect(90, 240, 500, 480), color=(0.3, 0.4, 0.6), fill=(0.95, 0.97, 1.0), width=1.2)
        page.insert_text((190, 365), "[ SYNTHETIC ARTWORK PREVIEW ]", fontsize=14, fontname="helv")

    sp_doc.save(os.path.join(sp_dir, "ORD-10001_specs.pdf"), deflate=True)
    sp_doc.close()

    meta = {
        "title": "Scenario 1: Standard (Barcode + Text + Spec Key)",
        "description": "Isolates work orders from a multi-order batch via 1D Barcode and matches specifications by Order ID or optional Spec Key.",
        "entries": [
            {"orderId": "ORD-10001-1", "specKey": ""},
            {"orderId": "ORD-10001-2", "specKey": "SPEC-8802"},
        ],
        "options": {
            "order_info": {"is_drive": False, "method": "barcode_text", "boundary_scan": False, "ocr_enabled": False},
            "specifications": {"is_drive": False, "entire_file": False, "dedup_enabled": False, "method": "text_barcode", "ocr_enabled": False},
        },
    }
    with open(os.path.join(base, "metadata.json"), "w", encoding="utf-8") as fh:
        json.dump(meta, fh, indent=2)


# ── Scenario 2: Boundary Range Scan + 180° Rotation + OCR ───────────────────

def build_scenario_2() -> None:
    base = os.path.join(SAMPLE_ROOT, "scenario_2_boundary_ocr")
    oi_dir = os.path.join(base, "order_info")
    sp_dir = os.path.join(base, "specifications")
    os.makedirs(oi_dir, exist_ok=True)
    os.makedirs(sp_dir, exist_ok=True)

    # Build vector pages first, then rasterize into pure scanned image PDF
    vec_oi = fitz.open()

    # Page 1: Start of ORD-20001-1 (has barcode)
    p1 = vec_oi.new_page(width=595, height=842)
    _draw_barcode(p1, _encode_code128b("ORD-20001-1"), x=140, y=42, width=315, height=64)
    p1.insert_text((60, 150), "SCANNED WORK ORDER — PAGE 1 OF 3", fontsize=18, fontname="helv")
    p1.insert_text((60, 188), "ORDER ID: ORD-20001-1", fontsize=15, fontname="helv")
    p1.insert_text((60, 224), "Multi-page order header. Pages 2 and 3 have no header barcode.", fontsize=12, fontname="helv")

    # Page 2: Continuation page of ORD-20001-1 (NO barcode, NO order ID)
    p2 = vec_oi.new_page(width=595, height=842)
    p2.insert_text((60, 120), "CONTINUATION SHEET — PAGE 2 OF 3", fontsize=18, fontname="helv")
    p2.insert_text((60, 160), "Bill of Materials & Color Breakdown", fontsize=14, fontname="helv")
    p2.insert_text((60, 200), "Captured automatically when Boundary Scan (Range) is enabled.", fontsize=12, fontname="helv")

    # Page 3: Continuation page of ORD-20001-1 (NO barcode, NO order ID)
    p3 = vec_oi.new_page(width=595, height=842)
    p3.insert_text((60, 120), "CONTINUATION SHEET — PAGE 3 OF 3", fontsize=18, fontname="helv")
    p3.insert_text((60, 160), "Quality Control & Packing Instructions", fontsize=14, fontname="helv")
    p3.insert_text((60, 200), "Final continuation page before the next work order starts.", fontsize=12, fontname="helv")

    # Page 4: Unrelated order ORD-20001-9 (stops the range of ORD-20001-1!)
    p4 = vec_oi.new_page(width=595, height=842)
    _draw_barcode(p4, _encode_code128b("ORD-20001-9"), x=140, y=42, width=315, height=64)
    p4.insert_text((60, 150), "UNRELATED ORDER — STOP BOUNDARY", fontsize=18, fontname="helv")
    p4.insert_text((60, 188), "ORDER ID: ORD-20001-9", fontsize=15, fontname="helv")

    # Page 5: ORD-20001-2 (will be rotated 180° when rasterized!)
    p5 = vec_oi.new_page(width=595, height=842)
    _draw_barcode(p5, _encode_code128b("ORD-20001-2"), x=140, y=42, width=315, height=64)
    p5.insert_text((60, 155), "UPSIDE-DOWN SCANNED ORDER (180 DEG)", fontsize=18, fontname="helv")
    p5.insert_text((60, 195), "ORDER ID: ORD-20001-2", fontsize=16, fontname="helv")
    p5.insert_text((60, 232), "Tests bottom-band 180-degree barcode & OCR fallback.", fontsize=12, fontname="helv")

    scanned_oi = _rasterize_doc(vec_oi, rotate_pages={5: 180}, dpi=170)
    scanned_oi.save(os.path.join(oi_dir, "ORD-20001_scanned.pdf"), deflate=True)
    scanned_oi.close()
    vec_oi.close()

    # Scanned Specifications PDF (no text layer, no barcode -> exercises Tesseract OCR + 180° retry!)
    vec_sp = fitz.open()
    for oid, note in [
        ("ORD-20001-1", "Upright scanned technical specification sheet."),
        ("ORD-20001-2", "180-degree upside-down scanned specification sheet."),
    ]:
        pg = vec_sp.new_page(width=595, height=842)
        pg.insert_text((70, 130), "TECHNICAL SPECIFICATION SHEET", fontsize=22, fontname="helv")
        pg.insert_text((70, 185), f"ORDER REF: {oid}", fontsize=20, fontname="helv")
        pg.insert_text((70, 235), note, fontsize=14, fontname="helv")

    scanned_sp = _rasterize_doc(vec_sp, rotate_pages={2: 180}, dpi=170)
    scanned_sp.save(os.path.join(sp_dir, "ORD-20001_spec_scanned.pdf"), deflate=True)
    scanned_sp.close()
    vec_sp.close()

    meta = {
        "title": "Scenario 2: Boundary Range Scan + OCR Fallback",
        "description": "Scans pure-image PDFs: captures 3-page continuation ranges via Boundary Scan and detects 180° rotated pages via OCR/Barcode fallback.",
        "entries": [
            {"orderId": "ORD-20001-1", "specKey": ""},
            {"orderId": "ORD-20001-2", "specKey": ""},
        ],
        "options": {
            "order_info": {"is_drive": False, "method": "barcode_text", "boundary_scan": True, "ocr_enabled": True},
            "specifications": {"is_drive": False, "entire_file": False, "dedup_enabled": False, "method": "text_barcode", "ocr_enabled": True},
        },
    }
    with open(os.path.join(base, "metadata.json"), "w", encoding="utf-8") as fh:
        json.dump(meta, fh, indent=2)


# ── Scenario 3: Entire File + Cluster-Jump EAN-13 Deduplication ─────────────

def build_scenario_3() -> None:
    base = os.path.join(SAMPLE_ROOT, "scenario_3_entire_dedup")
    oi_dir = os.path.join(base, "order_info")
    sp_dir = os.path.join(base, "specifications")
    os.makedirs(oi_dir, exist_ok=True)
    os.makedirs(sp_dir, exist_ok=True)

    # Order Info PDF
    oi_doc = fitz.open()
    page = oi_doc.new_page(width=595, height=842)
    _draw_barcode(page, _encode_code128b("ORD-30001-1"), x=140, y=42, width=315, height=64)
    _verify_page_barcode(page, "ORD-30001-1")
    page.insert_text((60, 150), "Production Work Order — Apparel Hangtag Batch", fontsize=18, fontname="helv")
    page.insert_text((60, 185), "Order ID: ORD-30001-1", fontsize=14, fontname="helv")
    page.insert_text((60, 218), "Spec pack contains 3 SKU variants repeated 8x each (24 pages total).", fontsize=12, fontname="helv")
    oi_doc.save(os.path.join(oi_dir, "ORD-30001_orders.pdf"), deflate=True)
    oi_doc.close()

    # Target Specification PDF: 24 pages (3 contiguous clusters x 8 repeated pages each)
    sku_variants = [
        (_make_ean13("893000000001"), "Size: S  | Color: Navy Blue"),
        (_make_ean13("893000000002"), "Size: M  | Color: Charcoal Gray"),
        (_make_ean13("893000000003"), "Size: L  | Color: Forest Green"),
    ]
    sp_doc = fitz.open()
    for ean13, desc in sku_variants:
        bits = _encode_ean13(ean13)
        for copy_num in range(1, 9):
            pg = sp_doc.new_page(width=420, height=595)
            pg.draw_rect(fitz.Rect(25, 25, 395, 570), color=(0.15, 0.2, 0.3), width=1.4)
            pg.insert_text((45, 75), "PRODUCT LABEL SPECIFICATION", fontsize=15, fontname="helv")
            pg.insert_text((45, 108), f"Order: ORD-30001-1", fontsize=12, fontname="helv")
            pg.insert_text((45, 134), desc, fontsize=12, fontname="helv")
            pg.insert_text((45, 160), f"Batch Print Copy #{copy_num} of 8", fontsize=10, fontname="helv")
            _draw_barcode(pg, bits, x=85, y=420, width=250, height=78)
            pg.insert_text((155, 516), ean13, fontsize=13, fontname="helv")
            if copy_num == 1:
                _verify_page_barcode(pg, ean13)

    sp_doc.save(os.path.join(sp_dir, "ORD-30001-1_spec.pdf"), deflate=True)
    sp_doc.close()

    # Decoy file: ORD-30001-10_spec.pdf (must NOT be matched when searching for ORD-30001-1!)
    decoy_doc = fitz.open()
    dp = decoy_doc.new_page(width=420, height=595)
    dp.insert_text((45, 100), "DECOY FILE FOR ORD-30001-10", fontsize=15, fontname="helv")
    dp.insert_text((45, 135), "Must never be matched by ORD-30001-1.", fontsize=11, fontname="helv")
    decoy_doc.save(os.path.join(sp_dir, "ORD-30001-10_spec.pdf"), deflate=True)
    decoy_doc.close()

    meta = {
        "title": "Scenario 3: Entire Spec File + Auto Deduplicate",
        "description": "Extracts the entire matched specification pack (ignoring decoy ORD-30001-10) and deduplicates 24 contiguous EAN-13 pages down to 3 unique SKUs.",
        "entries": [
            {"orderId": "ORD-30001-1", "specKey": ""},
        ],
        "options": {
            "order_info": {"is_drive": False, "method": "barcode_text", "boundary_scan": False, "ocr_enabled": False},
            "specifications": {"is_drive": False, "entire_file": True, "dedup_enabled": True, "method": "text_barcode", "ocr_enabled": False},
        },
    }
    with open(os.path.join(base, "metadata.json"), "w", encoding="utf-8") as fh:
        json.dump(meta, fh, indent=2)


def main() -> None:
    os.makedirs(SAMPLE_ROOT, exist_ok=True)
    build_scenario_1()
    print("[OK] Generated scenario_1_standard")
    build_scenario_2()
    print("[OK] Generated scenario_2_boundary_ocr")
    build_scenario_3()
    print("[OK] Generated scenario_3_entire_dedup")
    print(f"All synthetic sample scenarios generated in: {SAMPLE_ROOT}")


if __name__ == "__main__":
    main()
