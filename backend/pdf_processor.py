"""
backend/pdf_processor.py
High-speed PDF rendering, vector page assembly, and safe export using PyMuPDF (fitz).
"""

from __future__ import annotations

import base64
import os
import re
import uuid
from typing import Callable, Optional

import pymupdf as fitz

from backend.constants import extract_parent_key

_TEMP_DIR: Optional[str] = None


def set_temp_dir(temp_dir: str) -> None:
    """Configure the session directory used to store rendered thumbnail JPEGs."""
    global _TEMP_DIR
    _TEMP_DIR = temp_dir


def is_network_path(path: str) -> bool:
    """Return True for Windows UNC network paths (e.g. \\\\server\\share\\...)."""
    if not path or not isinstance(path, str):
        return False
    return os.path.normpath(path).startswith("\\\\")


def read_pdf_bytes(path: str) -> bytes:
    """Read an entire PDF file sequentially in a single pass."""
    with open(path, "rb") as fh:
        return fh.read()


def open_pdf_smart(source: "str | bytes | bytearray") -> fitz.Document:
    """
    Open a PDF document adaptively:
      - bytes / bytearray: open directly from RAM stream.
      - UNC network share: read sequentially into RAM first to avoid slow random SMB I/O.
      - local path: open directly via OS page cache.
    """
    if isinstance(source, (bytes, bytearray)):
        return fitz.open(stream=source, filetype="pdf")
    if is_network_path(source):
        return fitz.open(stream=read_pdf_bytes(source), filetype="pdf")
    return fitz.open(source)


def sanitize_filename(name: str) -> str:
    """Remove characters illegal in Windows/POSIX filenames."""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", str(name or "").strip())
    return cleaned.strip(" .") or "work_order"


def generate_merged_filename(
    order_ids: list[str],
    output_path: Optional[str] = None,
    max_len: int = 220,
) -> str:
    """
    Build a concise, grouped filename for merged multi-order exports, e.g.:
      ['ORD-10001-1', 'ORD-10001-2', 'ORD-10002-1'] -> 'ORD-10001-1,2 ORD-10002-1'

    Dynamically respects Windows MAX_PATH (259 usable characters).
    """
    windows_max_path = 259
    ext_len = 4  # ".pdf"
    min_name_len = 12

    if output_path is not None:
        abs_folder = os.path.abspath(output_path)
        remaining = windows_max_path - len(abs_folder) - 1 - ext_len
        effective_max = max(min_name_len, min(240, remaining))
    else:
        effective_max = max_len

    clean_ids = list(dict.fromkeys(str(oid).strip() for oid in order_ids if oid and str(oid).strip()))
    if not clean_ids:
        return "assembled_work_orders"

    parent_groups: dict[str, list[str]] = {}
    parent_order: list[str] = []
    line_re = re.compile(r"^(.+)-(\d{1,4})$")

    for oid in clean_ids:
        m = line_re.match(oid)
        if m:
            parent, line_str = m.group(1), m.group(2)
            if parent not in parent_groups:
                parent_groups[parent] = []
                parent_order.append(parent)
            if line_str not in parent_groups[parent]:
                parent_groups[parent].append(line_str)
        else:
            if oid not in parent_groups:
                parent_groups[oid] = []
                parent_order.append(oid)

    parts: list[str] = []
    for parent in parent_order:
        lines = parent_groups[parent]
        if lines:
            sorted_lines = sorted(lines, key=lambda x: int(x))
            parts.append(f"{parent}-{','.join(sorted_lines)}")
        else:
            parts.append(parent)

    merged_name = sanitize_filename(" ".join(parts))
    if len(merged_name) > effective_max:
        merged_name = merged_name[:effective_max].rstrip(" ,-_")
    return merged_name or "assembled_work_orders"


def _is_file_locked(filepath: str) -> bool:
    """Check whether an existing file is currently locked by another process."""
    if not os.path.exists(filepath):
        return False
    try:
        with open(filepath, "r+b"):
            pass
        return False
    except OSError:
        return True


def save_pdf_safely(
    doc: fitz.Document,
    output_folder: str,
    base_name: str,
    garbage: int = 3,
    deflate: bool = True,
    max_attempts: int = 100,
) -> str:
    """
    Save a fitz.Document safely to `output_folder`:
      - Automatically appends ' (1)', ' (2)', ... if target file is locked.
      - Strictly enforces Windows MAX_PATH (259 usable chars).
    """
    os.makedirs(output_folder, exist_ok=True)
    abs_folder = os.path.abspath(output_folder)
    windows_max_path = 259
    ext = ".pdf"
    remaining_budget = windows_max_path - len(abs_folder) - 1 - len(ext)
    effective_max = max(10, min(240, remaining_budget))

    clean_base = base_name[:-4] if base_name.lower().endswith(".pdf") else base_name
    clean_base = sanitize_filename(clean_base)

    candidate_base = clean_base[:effective_max].rstrip(" ,-_") or "output"
    candidate_path = os.path.join(output_folder, f"{candidate_base}{ext}")

    if not _is_file_locked(candidate_path):
        try:
            doc.save(candidate_path, garbage=garbage, deflate=deflate)
            return candidate_path
        except Exception as exc:
            err_lower = str(exc).lower()
            if not ("cannot remove file" in err_lower or "permission denied" in err_lower or isinstance(exc, PermissionError)):
                raise

    for idx in range(1, max_attempts + 1):
        suffix = f" ({idx})"
        allowed = max(5, effective_max - len(suffix))
        truncated = clean_base[:allowed].rstrip(" ,-_") or "output"[:allowed]
        new_path = os.path.join(output_folder, f"{truncated}{suffix}{ext}")
        if _is_file_locked(new_path):
            continue
        try:
            doc.save(new_path, garbage=garbage, deflate=deflate)
            return new_path
        except Exception as exc:
            err_lower = str(exc).lower()
            if "cannot remove file" in err_lower or "permission denied" in err_lower or isinstance(exc, PermissionError):
                continue
            raise

    raise PermissionError(f"Unable to save PDF in '{output_folder}': target file is locked.")


def page_to_temp_img(page: fitz.Page, dpi: int = 90, fmt: str = "jpeg", quality: int = 78) -> str:
    """Render a fitz.Page to a temp JPEG/PNG file and return its `/temp/...` URL."""
    zoom = dpi / 72.0
    pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)

    if fmt.lower() == "jpeg":
        img_bytes = pix.tobytes("jpeg", jpg_quality=quality)
        ext = "jpg"
    else:
        img_bytes = pix.tobytes("png")
        ext = "png"

    filename = f"{uuid.uuid4().hex}.{ext}"
    if _TEMP_DIR:
        os.makedirs(_TEMP_DIR, exist_ok=True)
        filepath = os.path.join(_TEMP_DIR, filename)
        with open(filepath, "wb") as fh:
            fh.write(img_bytes)
        return f"/temp/{filename}"

    b64 = base64.b64encode(img_bytes).decode("ascii")
    mime = "image/jpeg" if ext == "jpg" else "image/png"
    return f"data:{mime};base64,{b64}"


def get_pdf_meta(source: "str | bytes") -> dict:
    """Return page count for a PDF without rendering."""
    doc = open_pdf_smart(source)
    try:
        return {"page_count": len(doc)}
    finally:
        doc.close()


def get_page_range_thumbnails(
    source: "str | bytes",
    start_page: int,
    count: int,
    dpi: int = 76,
) -> dict[int, str]:
    """Render a 1-based page range to thumbnail image URLs."""
    doc = open_pdf_smart(source)
    results: dict[int, str] = {}
    try:
        total = len(doc)
        end_page = min(start_page + count - 1, total)
        for p_idx in range(max(0, start_page - 1), end_page):
            results[p_idx + 1] = page_to_temp_img(doc[p_idx], dpi=dpi, fmt="jpeg", quality=75)
    finally:
        doc.close()
    return results


def get_page_hires(source: "str | bytes", page_index: int, dpi: int = 160) -> str:
    """Render a single 1-based page at high resolution for Lightbox inspection."""
    doc = open_pdf_smart(source)
    try:
        idx = max(0, min(page_index - 1, len(doc) - 1))
        return page_to_temp_img(doc[idx], dpi=dpi, fmt="jpeg", quality=86)
    finally:
        doc.close()


def execute_export(
    assembly_data: dict[str, list[dict]],
    source_resolver: Callable[[str], "bytes | str | None"],
    output_folder: str,
    mode: str = "merge",
    progress_cb: Optional[Callable[[int], None]] = None,
) -> dict:
    """
    Assemble queued PDF pages into print-ready PDF file(s) using PyMuPDF vector copy.

    Args:
        assembly_data: { order_id: [ { fileId, pageIndex (1-based), ... }, ... ] }
        source_resolver: callable(file_id) -> bytes | local_path | None
        output_folder: target directory on disk
        mode: "split" (1 PDF per order) or "merge" (1 combined PDF for all orders)
    """
    os.makedirs(output_folder, exist_ok=True)
    order_ids = [oid for oid, pages in assembly_data.items() if pages]
    if not order_ids:
        return {"success": False, "error": "No pages selected for export.", "files": []}

    open_docs: dict[str, fitz.Document] = {}

    def _get_doc(file_id: str) -> Optional[fitz.Document]:
        if file_id in open_docs:
            return open_docs[file_id]
        src = source_resolver(file_id)
        if src is None:
            return None
        doc = open_pdf_smart(src)
        open_docs[file_id] = doc
        return doc

    exported_files: list[str] = []
    total_pages = sum(len(assembly_data[oid]) for oid in order_ids)
    done_pages = 0

    try:
        if mode == "split":
            for oid in order_ids:
                out_doc = fitz.open()
                try:
                    for item in assembly_data[oid]:
                        fid = item.get("fileId", "")
                        page_num = int(item.get("pageIndex", 1))
                        src_doc = _get_doc(fid)
                        if src_doc is not None and 1 <= page_num <= len(src_doc):
                            out_doc.insert_pdf(src_doc, from_page=page_num - 1, to_page=page_num - 1)
                        done_pages += 1
                        if progress_cb and total_pages:
                            progress_cb(int(done_pages * 100 / total_pages))

                    if len(out_doc) > 0:
                        saved = save_pdf_safely(out_doc, output_folder, sanitize_filename(oid))
                        exported_files.append(saved)
                finally:
                    out_doc.close()
        else:
            out_doc = fitz.open()
            try:
                for oid in order_ids:
                    for item in assembly_data[oid]:
                        fid = item.get("fileId", "")
                        page_num = int(item.get("pageIndex", 1))
                        src_doc = _get_doc(fid)
                        if src_doc is not None and 1 <= page_num <= len(src_doc):
                            out_doc.insert_pdf(src_doc, from_page=page_num - 1, to_page=page_num - 1)
                        done_pages += 1
                        if progress_cb and total_pages:
                            progress_cb(int(done_pages * 100 / total_pages))

                if len(out_doc) > 0:
                    merged_base = generate_merged_filename(order_ids, output_path=output_folder)
                    saved = save_pdf_safely(out_doc, output_folder, merged_base)
                    exported_files.append(saved)
            finally:
                out_doc.close()

        return {
            "success": bool(exported_files),
            "files": exported_files,
            "file_count": len(exported_files),
            "page_count": total_pages,
            "output_folder": os.path.abspath(output_folder),
            "mode": mode,
        }
    finally:
        for doc in open_docs.values():
            try:
                doc.close()
            except Exception:
                pass


def export_ram_packets(
    order_ids: list[str],
    ram_cache: dict[str, bytes],
    output_folder: str,
    mode: str = "split",
    progress_cb: Optional[Callable[[int], None]] = None,
) -> dict:
    """
    Fast-path vector export directly from in-RAM sub-documents built during Auto Detect.
    Combines `<order_id>__order_info` followed by `<order_id>__specifications` for each order.
    """
    os.makedirs(output_folder, exist_ok=True)
    valid_orders = [
        oid for oid in order_ids
        if ram_cache.get(f"{oid}__order_info") or ram_cache.get(f"{oid}__specifications")
    ]
    if not valid_orders:
        return {"success": False, "error": "No detected pages available in RAM cache.", "files": []}

    saved_files: list[str] = []
    total_pages = 0
    total = len(valid_orders)

    if mode == "merge":
        merged_doc = fitz.open()
        try:
            for idx, oid in enumerate(valid_orders, start=1):
                for dtype in ("order_info", "specifications"):
                    raw_bytes = ram_cache.get(f"{oid}__{dtype}")
                    if raw_bytes:
                        sub_doc = fitz.open(stream=raw_bytes, filetype="pdf")
                        try:
                            total_pages += len(sub_doc)
                            merged_doc.insert_pdf(sub_doc)
                        finally:
                            sub_doc.close()
                if progress_cb:
                    progress_cb(int(idx * 100 / total))

            if len(merged_doc) > 0:
                base_name = generate_merged_filename(valid_orders, output_path=output_folder)
                saved_files.append(save_pdf_safely(merged_doc, output_folder, base_name))
        finally:
            merged_doc.close()
    else:
        for idx, oid in enumerate(valid_orders, start=1):
            out_doc = fitz.open()
            try:
                for dtype in ("order_info", "specifications"):
                    raw_bytes = ram_cache.get(f"{oid}__{dtype}")
                    if raw_bytes:
                        sub_doc = fitz.open(stream=raw_bytes, filetype="pdf")
                        try:
                            total_pages += len(sub_doc)
                            out_doc.insert_pdf(sub_doc)
                        finally:
                            sub_doc.close()
                if len(out_doc) > 0:
                    saved_files.append(save_pdf_safely(out_doc, output_folder, sanitize_filename(oid)))
            finally:
                out_doc.close()
            if progress_cb:
                progress_cb(int(idx * 100 / total))

    return {
        "success": bool(saved_files),
        "files": saved_files,
        "file_count": len(saved_files),
        "page_count": total_pages,
        "output_folder": os.path.abspath(output_folder),
        "mode": mode,
    }
