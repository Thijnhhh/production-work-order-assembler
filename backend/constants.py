"""
backend/constants.py
Centralized runtime configuration, environment loading, and Order ID helpers.
"""

from __future__ import annotations

import json
import os
import re

REPO_ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))


def _load_dotenv() -> None:
    """Load simple KEY=VALUE pairs from repo-root .env without overriding existing env vars."""
    dotenv_path = os.path.join(REPO_ROOT, ".env")
    if not os.path.isfile(dotenv_path):
        return
    try:
        with open(dotenv_path, "r", encoding="utf-8") as fh:
            for raw_line in fh:
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                key = key.strip()
                value = value.strip().strip('"').strip("'")
                if key and key not in os.environ:
                    os.environ[key] = value
    except OSError:
        pass


_load_dotenv()


# ── Application Settings ─────────────────────────────────────
APP_TITLE = "Production Work Order Assembler"
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").strip() or "INFO"
WEBVIEW_DEBUG = os.getenv("WEBVIEW_DEBUG", "false").strip().lower() in ("1", "true", "yes")

# Document slots for the unified assembler workflow
DOC_TYPES = ("order_info", "specifications")
DOC_TYPE_LABELS = {
    "order_info": "Order Info",
    "specifications": "Specifications",
}


# ── Google Workspace Settings (Optional) ─────────────────────
GOOGLE_SPREADSHEET_ID = os.getenv("GOOGLE_SPREADSHEET_ID", "").strip()
GOOGLE_PRESETS_SHEET_NAME = os.getenv("GOOGLE_PRESETS_SHEET_NAME", "Presets").strip() or "Presets"
GOOGLE_SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets.readonly",
    "https://www.googleapis.com/auth/drive.readonly",
]

# ── OCR Settings ─────────────────────────────────────────────
TESSERACT_CMD = os.getenv("TESSERACT_CMD", "").strip()
DEFAULT_BARCODE_DPI = 120


def get_app_version() -> str:
    """Read semantic version string from config/version.json."""
    version_path = os.path.join(REPO_ROOT, "config", "version.json")
    try:
        with open(version_path, "r", encoding="utf-8") as fh:
            return str(json.load(fh).get("version", "1.0.0"))
    except Exception:
        return "1.0.0"


def get_service_account_path() -> str:
    """Resolve the path to Google Service Account JSON credentials."""
    configured = (
        os.getenv("GOOGLE_SERVICE_ACCOUNT_PATH", "").strip()
        or os.getenv("GOOGLE_APPLICATION_CREDENTIALS", "").strip()
        or os.path.join("config", "service_account.json")
    )
    if os.path.isabs(configured):
        return os.path.normpath(configured)
    return os.path.normpath(os.path.join(REPO_ROOT, configured))


def has_service_account() -> bool:
    """Return True if a readable service_account.json file exists."""
    return os.path.isfile(get_service_account_path())


def get_sample_data_dir() -> str:
    """Return the absolute path to the bundled synthetic sample_data directory."""
    return os.path.normpath(os.path.join(REPO_ROOT, "sample_data"))


# ── Order ID Helpers ─────────────────────────────────────────
# Matches an order line with a trailing numeric line suffix, e.g.:
#   "ORD-10001-1" -> parent "ORD-10001", line "1"
#   "144187563-12" -> parent "144187563", line "12"
_ORDER_LINE_RE = re.compile(r"^(.+)-(\d{1,4})$")
_VALID_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-/]{1,63}$")


def normalize_order_id(raw: str) -> str:
    """Trim surrounding whitespace from an Order ID or Spec Key."""
    return str(raw or "").strip()


def is_valid_order_id(order_id: str) -> bool:
    """Validate that an Order ID is a clean alphanumeric identifier."""
    cleaned = normalize_order_id(order_id)
    return bool(cleaned and _VALID_ID_RE.match(cleaned))


def extract_parent_key(order_id: str) -> str:
    """
    Extract the parent batch/order key by stripping a trailing `-<line>` suffix
    when present (e.g. 'ORD-10001-1' -> 'ORD-10001').
    If no trailing numeric line suffix exists, returns the order_id unchanged.
    """
    cleaned = normalize_order_id(order_id)
    if not cleaned:
        return ""
    match = _ORDER_LINE_RE.match(cleaned)
    return match.group(1) if match else cleaned


def parse_order_entries(raw_entries: list) -> list[dict[str, str]]:
    """
    Normalize input entries into a deduplicated list of
    `{"orderId": str, "specKey": str}` dicts.

    Accepts:
      - list of dicts: [{"orderId": "ORD-1", "specKey": "SPEC-1"}, ...]
      - list of strings: ["ORD-1", "ORD-2, SPEC-2", "ORD-3\\tSPEC-3"]
    """
    normalized: list[dict[str, str]] = []
    seen: set[str] = set()

    for item in raw_entries or []:
        order_id = ""
        spec_key = ""

        if isinstance(item, dict):
            order_id = normalize_order_id(item.get("orderId") or item.get("order_id") or "")
            spec_key = normalize_order_id(item.get("specKey") or item.get("spec_key") or "")
        elif isinstance(item, str):
            line = item.strip()
            if not line:
                continue
            parts = re.split(r"[\t,;]+", line, maxsplit=1)
            order_id = normalize_order_id(parts[0])
            spec_key = normalize_order_id(parts[1]) if len(parts) > 1 else ""

        if not order_id or order_id in seen:
            continue
        seen.add(order_id)
        normalized.append({"orderId": order_id, "specKey": spec_key})

    return normalized
