"""
backend/sheets_service.py
Reads user presets and order lists from Google Sheets API v4 using `google-auth`.

Expected Spreadsheet Structure:
  1. Presets tab (default: "Presets", columns A:D):
       A: Preset Name
       B: Order_Info_Folder (local/UNC path or Google Drive folder URL)
       C: Specifications_Folder (local/UNC path or Google Drive folder URL)
       D: Output_Folder (local/UNC destination folder)
  2. One tab per preset name (columns A:B):
       A: Order_ID (required)
       B: Spec_Key (optional secondary lookup key for Specifications Folder)
"""

from __future__ import annotations

import logging
import time
import urllib.parse

from backend.constants import (
    GOOGLE_PRESETS_SHEET_NAME,
    GOOGLE_SPREADSHEET_ID,
    has_service_account,
)
from backend.google_client import get_authorized_session, reset_google_client

logger = logging.getLogger(__name__)


def _values_get(spreadsheet_id: str, range_name: str) -> dict:
    session = get_authorized_session()
    encoded = urllib.parse.quote(range_name, safe="")
    url = f"https://sheets.googleapis.com/v4/spreadsheets/{spreadsheet_id}/values/{encoded}"
    resp = session.get(url, timeout=30)
    resp.raise_for_status()
    return resp.json()


def _values_batch_get(spreadsheet_id: str, ranges: list[str]) -> dict:
    session = get_authorized_session()
    url = f"https://sheets.googleapis.com/v4/spreadsheets/{spreadsheet_id}/values:batchGet"
    params = [("ranges", r) for r in ranges]
    resp = session.get(url, params=params, timeout=30)
    resp.raise_for_status()
    return resp.json()


def _parse_order_rows(value_range: dict) -> list[dict[str, str]]:
    """Parse columns A:B (Order_ID, optional Spec_Key) from a Sheet value range."""
    rows = value_range.get("values", [])
    entries: list[dict[str, str]] = []
    seen: set[str] = set()

    for row in rows[1:]:  # skip header row
        if not row or not str(row[0]).strip():
            continue
        order_id = str(row[0]).strip()
        if order_id in seen:
            continue
        seen.add(order_id)
        spec_key = str(row[1]).strip() if len(row) > 1 and row[1] is not None else ""
        entries.append({"orderId": order_id, "specKey": spec_key})

    return entries


def get_initial_sheet_data() -> dict:
    """
    Fetch presets and per-preset Order ID lists from Google Sheets.

    Returns gracefully with `configured: False` when credentials or
    `GOOGLE_SPREADSHEET_ID` are not configured so Offline Demo mode works smoothly.
    """
    if not has_service_account() or not GOOGLE_SPREADSHEET_ID:
        return {
            "configured": False,
            "presets": [],
            "orderMap": {},
            "message": "Google Sheets is not configured. Using Manual Input or Offline Sample Data.",
        }

    for attempt in range(1, 4):
        try:
            preset_resp = _values_get(GOOGLE_SPREADSHEET_ID, f"{GOOGLE_PRESETS_SHEET_NAME}!A:D")
            preset_rows = preset_resp.get("values", [])

            presets: list[dict[str, str]] = []
            for row in preset_rows[1:]:
                if not row or not str(row[0]).strip():
                    continue
                presets.append({
                    "name": str(row[0]).strip(),
                    "orderInfoFolder": str(row[1]).strip() if len(row) > 1 else "",
                    "specificationsFolder": str(row[2]).strip() if len(row) > 2 else "",
                    "outputFolder": str(row[3]).strip() if len(row) > 3 else "",
                })

            order_map: dict[str, list[dict[str, str]]] = {}
            if presets:
                preset_names = [p["name"] for p in presets]
                ranges = [f"'{name}'!A:B" for name in preset_names]

                batch_ok = False
                try:
                    batch_resp = _values_batch_get(GOOGLE_SPREADSHEET_ID, ranges)
                    value_ranges = batch_resp.get("valueRanges", [])
                    for idx, name in enumerate(preset_names):
                        vr = value_ranges[idx] if idx < len(value_ranges) else {}
                        order_map[name] = _parse_order_rows(vr)
                    batch_ok = True
                except Exception as exc:
                    logger.warning("Batch Sheets fetch failed (%s); falling back to per-tab fetch.", exc)

                if not batch_ok:
                    for name in preset_names:
                        try:
                            resp = _values_get(GOOGLE_SPREADSHEET_ID, f"'{name}'!A:B")
                            order_map[name] = _parse_order_rows(resp)
                        except Exception:
                            order_map[name] = []

            return {
                "configured": True,
                "presets": presets,
                "orderMap": order_map,
            }
        except Exception as exc:
            if attempt == 3:
                raise exc
            logger.warning("Google Sheets fetch attempt %d failed: %s", attempt, exc)
            reset_google_client()
            time.sleep(0.5 * attempt)

    return {"configured": True, "presets": [], "orderMap": {}}
