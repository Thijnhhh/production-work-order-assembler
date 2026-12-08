"""
backend/sample_service.py
Offline demo scenario loader backed by synthetic PDFs under `sample_data/`.

Allows anyone cloning the repository to test every feature flag (Barcode, Text,
Boundary Range Scan, OCR Fallback + 180° rotation, Entire File, and Cluster-Jump
EAN-13 Deduplication) without configuring Google Cloud credentials.
"""

from __future__ import annotations

import json
import os
from typing import Any

from backend.constants import get_sample_data_dir

SAMPLE_SCENARIOS: list[dict[str, str]] = [
    {
        "id": "scenario_1_standard",
        "title": "Scenario 1: Standard (Barcode + Text + Spec Key)",
        "description": "Isolates orders via 1D Barcode and matches specs by Order ID or optional Spec Key.",
    },
    {
        "id": "scenario_2_boundary_ocr",
        "title": "Scenario 2: Boundary Range Scan + OCR Fallback",
        "description": "Captures multi-page continuation ranges in scanned PDFs, including a 180° upside-down page.",
    },
    {
        "id": "scenario_3_entire_dedup",
        "title": "Scenario 3: Entire Spec File + Auto Deduplicate",
        "description": "Boundary-safe filename match (ignores decoy -10 file) + Cluster-Jump dedup (24 → 3 EAN-13 pages).",
    },
]


def list_sample_scenarios() -> list[dict[str, str]]:
    """Return metadata for all available synthetic offline demo scenarios."""
    return [dict(item) for item in SAMPLE_SCENARIOS]


def load_sample_scenario(scenario_id: str) -> dict[str, Any]:
    """
    Load folder paths, synthetic order entries, and recommended detection flags
    for the requested offline demo scenario.
    """
    base_dir = get_sample_data_dir()
    scenario_dir = os.path.normpath(os.path.join(base_dir, scenario_id))
    metadata_path = os.path.join(scenario_dir, "metadata.json")

    if not os.path.isfile(metadata_path):
        return {
            "success": False,
            "error": (
                f"Sample scenario '{scenario_id}' not found at '{metadata_path}'. "
                "Run `python scripts/generate_sample_data.py` to generate sample PDFs."
            ),
        }

    with open(metadata_path, "r", encoding="utf-8") as fh:
        meta = json.load(fh)

    order_info_dir = os.path.join(scenario_dir, "order_info")
    specs_dir = os.path.join(scenario_dir, "specifications")
    output_dir = os.path.join(scenario_dir, "output")

    os.makedirs(order_info_dir, exist_ok=True)
    os.makedirs(specs_dir, exist_ok=True)
    os.makedirs(output_dir, exist_ok=True)

    return {
        "success": True,
        "id": scenario_id,
        "title": meta.get("title", scenario_id),
        "description": meta.get("description", ""),
        "orderInfoFolder": order_info_dir,
        "specificationsFolder": specs_dir,
        "outputFolder": output_dir,
        "entries": meta.get("entries", []),
        "options": meta.get("options", {}),
    }
