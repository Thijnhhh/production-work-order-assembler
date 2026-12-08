"""Unit tests for backend/file_resolver.py and backend/constants.py."""

from __future__ import annotations

import os

from backend.constants import extract_parent_key, parse_order_entries
from backend.file_resolver import (
    clear_resolved_cache,
    extract_folder_id,
    find_all_pdfs_local_batch,
    matches_filename_boundary,
)


def test_extract_parent_key():
    assert extract_parent_key("ORD-10001-1") == "ORD-10001"
    assert extract_parent_key("144187563-12") == "144187563"
    assert extract_parent_key("WO2026A") == "WO2026A"


def test_parse_order_entries_one_and_two_columns():
    parsed = parse_order_entries([
        "ORD-10001-1",
        "ORD-10001-2, SPEC-8802",
        "ORD-10001-1",  # duplicate ignored
        "ORD-10003-1\tSPEC-9001",
        "   ",
    ])
    assert parsed == [
        {"orderId": "ORD-10001-1", "specKey": ""},
        {"orderId": "ORD-10001-2", "specKey": "SPEC-8802"},
        {"orderId": "ORD-10003-1", "specKey": "SPEC-9001"},
    ]


def test_matches_filename_boundary_prevents_prefix_collision():
    assert matches_filename_boundary("ORD-30001-1_spec.pdf", "ORD-30001-1") is True
    assert matches_filename_boundary("ORD-30001-10_spec.pdf", "ORD-30001-1") is False
    assert matches_filename_boundary("ORD-10001_orders.pdf", "ORD-10001") is True
    assert matches_filename_boundary("XORD-10001_orders.pdf", "ORD-10001") is False


def test_extract_folder_id():
    assert extract_folder_id("https://drive.google.com/drive/folders/1AbCdEfGhIjKlMnOpQrStUvWxYz") == "1AbCdEfGhIjKlMnOpQrStUvWxYz"
    assert extract_folder_id("1AbCdEfGhIjKlMnOpQrStUvWxYz") == "1AbCdEfGhIjKlMnOpQrStUvWxYz"
    assert extract_folder_id("short") is None


def test_local_batch_ignores_decoy_hyphen_sibling(sample_root):
    clear_resolved_cache()
    spec_dir = os.path.join(sample_root, "scenario_3_entire_dedup", "specifications")
    found = find_all_pdfs_local_batch(spec_dir, ["ORD-30001-1"], allow_hyphen_child=False)
    names = [item["name"] for item in found["ORD-30001-1"] if item.get("found")]
    assert names == ["ORD-30001-1_spec.pdf"]
