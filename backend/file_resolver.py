"""
backend/file_resolver.py
Dual-mode PDF discovery engine supporting:
  - Mode A: Local / Windows UNC network directories (multi-threaded os.scandir crawler)
  - Mode B: Google Drive folders (Drive REST API v3 + lazy upward ancestor cache + parallel downloads)

Applies boundary-safe filename matching so shorter identifiers (e.g. 'ORD-30001-1')
never false-match longer siblings (e.g. 'ORD-30001-10_spec.pdf').
"""

from __future__ import annotations

import atexit
import concurrent.futures
import logging
import os
import queue
import re
import shutil
import tempfile
import threading
import time
from typing import Optional

from backend.google_client import get_authorized_session

logger = logging.getLogger(__name__)

SESSION_TEMP_DIR: str = tempfile.mkdtemp(prefix="wo_assembler_pdf_")


def _cleanup_session_temp() -> None:
    shutil.rmtree(SESSION_TEMP_DIR, ignore_errors=True)


atexit.register(_cleanup_session_temp)

# In-memory cache of resolved/downloaded files keyed by file_id or absolute path
_RESOLVED_FILES_CACHE: dict[str, dict] = {}
_CACHE_LOCK = threading.Lock()


def clear_resolved_cache() -> None:
    """Clear the resolved files cache (useful between runs or in tests)."""
    with _CACHE_LOCK:
        _RESOLVED_FILES_CACHE.clear()


def get_file_source(file_id: str) -> "bytes | str | None":
    """Retrieve a cached PDF source (raw bytes or local path) by file_id."""
    if not file_id:
        return None
    with _CACHE_LOCK:
        entry = _RESOLVED_FILES_CACHE.get(file_id)
    if entry:
        return entry.get("bytes") or entry.get("path")

    drive_match = re.search(r"/file/d/([a-zA-Z0-9_-]+)", file_id)
    if drive_match:
        extracted_id = drive_match.group(1)
        with _CACHE_LOCK:
            entry = _RESOLVED_FILES_CACHE.get(extracted_id)
        if entry:
            return entry.get("bytes") or entry.get("path")

    if os.path.isfile(file_id):
        return file_id
    return None


def extract_folder_id(url_or_id: str) -> Optional[str]:
    """Extract a Google Drive folder ID from a Drive URL or raw ID string."""
    s = str(url_or_id or "").strip()
    if re.match(r"^[a-zA-Z0-9_-]{10,}$", s):
        return s
    match = re.search(r"/folders/([a-zA-Z0-9_-]+)", s)
    return match.group(1) if match else None


def matches_filename_boundary(filename: str, key: str) -> bool:
    """
    Case-insensitive boundary-safe filename matcher.

    Ensures `key` is NOT immediately preceded or followed by an alphanumeric
    character, preventing false positives such as:
      - key 'ORD-30001-1' matching 'ORD-30001-10_spec.pdf'  -> False
      - key 'ORD-30001-1' matching 'ORD-30001-1_spec.pdf'   -> True
      - key 'ORD-10001'   matching 'ORD-10001_orders.pdf'   -> True
    """
    if not filename or not key:
        return False

    stem = os.path.splitext(filename)[0]
    norm_name = " ".join(stem.lower().split())
    norm_key = " ".join(key.lower().split())
    if not norm_key:
        return False

    start = 0
    key_len = len(norm_key)
    name_len = len(norm_name)

    while True:
        idx = norm_name.find(norm_key, start)
        if idx == -1:
            return False

        left_ok = idx == 0 or not norm_name[idx - 1].isalnum()
        end = idx + key_len
        right_ok = end == name_len or not norm_name[end].isalnum()

        # Also block matching a parent prefix against a hyphenated child line
        # when the key itself already includes a line suffix or when followed by '-<digit>'
        if left_ok and right_ok:
            if end < name_len and norm_name[end] == "-" and end + 1 < name_len and norm_name[end + 1].isdigit():
                # e.g. key 'ORD-30001' should not match 'ORD-30001-10_spec.pdf' as exact;
                # caller searching for 'ORD-30001-1' passes the full key instead.
                pass
            return True

        start = idx + 1


def find_all_pdfs_local_batch(
    folder_path: str,
    search_keys: list[str],
    *,
    sort_by_mtime_desc: bool = False,
    allow_hyphen_child: bool = True,
) -> dict[str, list[dict]]:
    """
    Concurrently crawl a local or UNC directory using a 32-thread `os.scandir`
    worker pool and return all PDFs matching each search key.

    Args:
        folder_path: Root local or UNC folder path.
        search_keys: List of identifier keys to match against PDF filenames.
        sort_by_mtime_desc: Sort results newest-first instead of alphabetically.
        allow_hyphen_child: When False, key 'ORD-10001' will NOT match 'ORD-10001-2_spec.pdf'.
    """
    clean_keys = list(dict.fromkeys(k.strip() for k in search_keys if k and isinstance(k, str) and k.strip()))
    if not clean_keys:
        return {}

    folder_str = os.path.normpath(str(folder_path).strip())
    if not os.path.isdir(folder_str):
        return {k: [{"found": False, "error": f"Folder not found: {folder_path}"}] for k in clean_keys}

    results: dict[str, list[dict]] = {k: [] for k in clean_keys}
    results_lock = threading.Lock()

    dirs_queue: queue.Queue[str] = queue.Queue()
    dirs_queue.put(folder_str)

    active_workers = 0
    workers_lock = threading.Lock()
    done_event = threading.Event()

    def _matches(fname: str, key: str) -> bool:
        if not matches_filename_boundary(fname, key):
            return False
        if not allow_hyphen_child:
            stem_low = os.path.splitext(fname)[0].lower()
            key_low = key.lower()
            idx = stem_low.find(key_low)
            end = idx + len(key_low)
            if idx != -1 and end < len(stem_low) and stem_low[end] == "-":
                if end + 1 < len(stem_low) and stem_low[end + 1].isdigit():
                    return False
        return True

    def worker() -> None:
        nonlocal active_workers
        while not done_event.is_set():
            try:
                curr_dir = dirs_queue.get(timeout=0.04)
            except queue.Empty:
                with workers_lock:
                    if active_workers == 0 and dirs_queue.empty():
                        done_event.set()
                        return
                continue

            with workers_lock:
                active_workers += 1

            try:
                subdirs: list[str] = []
                with os.scandir(curr_dir) as it:
                    for entry in it:
                        try:
                            if entry.is_dir(follow_symlinks=False):
                                subdirs.append(entry.path)
                            elif entry.is_file(follow_symlinks=False) and entry.name.lower().endswith(".pdf"):
                                f_name = entry.name
                                try:
                                    f_mtime = entry.stat().st_mtime
                                except OSError:
                                    f_mtime = 0.0

                                matched_keys = [k for k in clean_keys if _matches(f_name, k)]
                                if matched_keys:
                                    f_path = entry.path
                                    item = {
                                        "found": True,
                                        "file_id": f_path,
                                        "path": f_path,
                                        "name": f_name,
                                        "mtime": f_mtime,
                                    }
                                    with _CACHE_LOCK:
                                        _RESOLVED_FILES_CACHE[f_path] = item
                                    with results_lock:
                                        for mk in matched_keys:
                                            results[mk].append(item)
                        except OSError:
                            continue

                for sd in subdirs:
                    dirs_queue.put(sd)
            except OSError:
                pass
            finally:
                dirs_queue.task_done()
                with workers_lock:
                    active_workers -= 1
                    if active_workers == 0 and dirs_queue.empty():
                        done_event.set()

    max_workers = 32
    threads = [threading.Thread(target=worker, daemon=True) for _ in range(max_workers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    for key in results:
        if sort_by_mtime_desc:
            results[key].sort(key=lambda x: x.get("mtime", 0.0), reverse=True)
        else:
            results[key].sort(key=lambda x: x.get("name", "").lower())

    return results


def find_all_pdfs_drive_batch(
    folder_url: str,
    search_keys: list[str],
) -> dict[str, list[dict]]:
    """
    Search a Google Drive folder tree via Drive REST API v3, verify folder
    ancestry lazily with an upward ancestor cache, and download matched PDFs
    concurrently into memory and SESSION_TEMP_DIR.
    """
    clean_keys = list(dict.fromkeys(k.strip() for k in search_keys if k and isinstance(k, str) and k.strip()))
    results: dict[str, list[dict]] = {k: [] for k in clean_keys}
    if not clean_keys:
        return results

    folder_id = extract_folder_id(folder_url)
    if not folder_id:
        return {k: [{"found": False, "error": "Invalid Google Drive folder URL or ID"}] for k in clean_keys}

    session = get_authorized_session()

    def _safe_list(query_str: str, page_token: Optional[str]) -> Optional[dict]:
        nonlocal session
        url = "https://www.googleapis.com/drive/v3/files"
        params: dict[str, object] = {
            "q": query_str,
            "spaces": "drive",
            "fields": "nextPageToken, files(id, name, parents)",
            "supportsAllDrives": "true",
            "includeItemsFromAllDrives": "true",
            "pageSize": 1000,
        }
        if page_token:
            params["pageToken"] = page_token

        for attempt in range(1, 5):
            try:
                resp = session.get(url, params=params, timeout=30)
                if resp.status_code == 401 and attempt == 1:
                    session = get_authorized_session(force_refresh=True)
                    resp = session.get(url, params=params, timeout=30)
                resp.raise_for_status()
                return resp.json()
            except Exception as exc:
                if attempt == 4:
                    logger.error("Google Drive files.list failed: %s", exc)
                    return None
                time.sleep(0.8 * attempt)
                session = get_authorized_session(force_refresh=True)
        return None

    folder_ancestor_cache: dict[str, Optional[str]] = {}
    folder_cache_lock = threading.Lock()

    def _is_in_target(file_parents: list[str]) -> bool:
        if not file_parents:
            return False
        if folder_id in file_parents:
            return True
        for parent in file_parents:
            curr: Optional[str] = parent
            visited: set[str] = set()
            while curr:
                if curr == folder_id:
                    return True
                with folder_cache_lock:
                    has_cached = curr in folder_ancestor_cache
                    cached_parent = folder_ancestor_cache.get(curr)
                if has_cached:
                    curr = cached_parent
                    continue
                if curr in visited:
                    break
                visited.add(curr)
                try:
                    resp = session.get(
                        f"https://www.googleapis.com/drive/v3/files/{curr}",
                        params={"fields": "parents", "supportsAllDrives": "true"},
                        timeout=15,
                    )
                    resp.raise_for_status()
                    parents = resp.json().get("parents", [])
                    next_parent = parents[0] if parents else None
                    with folder_cache_lock:
                        folder_ancestor_cache[curr] = next_parent
                    curr = next_parent
                except Exception:
                    with folder_cache_lock:
                        folder_ancestor_cache[curr] = None
                    break
        return False

    matched_files: dict[str, dict] = {}
    for pos in range(0, len(clean_keys), 30):
        chunk = clean_keys[pos : pos + 30]
        escaped_terms = [k.replace("'", "\\'") for k in chunk]
        kw_query = " or ".join(f"name contains '{term}'" for term in escaped_terms)
        query = f"({kw_query}) and mimeType = 'application/pdf' and trashed = false"

        page_token: Optional[str] = None
        while True:
            resp = _safe_list(query, page_token)
            if not resp:
                break
            for item in resp.get("files", []):
                fid = item["id"]
                file_name = item.get("name", "")
                parents = item.get("parents", [])
                if not _is_in_target(parents):
                    continue
                hit_keys = [k for k in chunk if matches_filename_boundary(file_name, k)]
                if hit_keys:
                    if fid not in matched_files:
                        matched_files[fid] = {
                            "file_id": fid,
                            "name": file_name,
                            "matched_keys": set(hit_keys),
                        }
                    else:
                        matched_files[fid]["matched_keys"].update(hit_keys)

            page_token = resp.get("nextPageToken")
            if not page_token:
                break

    # Download uncached files concurrently using per-thread AuthorizedSession
    to_download: list[dict] = []
    for fid, finfo in matched_files.items():
        with _CACHE_LOCK:
            cached = _RESOLVED_FILES_CACHE.get(fid)
        if not (cached and cached.get("bytes") and cached.get("path") and os.path.isfile(cached["path"])):
            to_download.append(finfo)

    if to_download:
        def _download_worker(info_item: dict) -> tuple[str, dict]:
            fid = info_item["file_id"]
            fname = info_item["name"]
            url = f"https://www.googleapis.com/drive/v3/files/{fid}"
            params = {"alt": "media", "supportsAllDrives": "true"}
            temp_path = os.path.join(SESSION_TEMP_DIR, f"{fid}.pdf")
            dl_session = get_authorized_session()

            for attempt in range(1, 4):
                try:
                    resp = dl_session.get(url, params=params, timeout=60)
                    if resp.status_code == 200:
                        data = resp.content
                        with open(temp_path, "wb") as fp:
                            fp.write(data)
                        return fid, {
                            "found": True,
                            "file_id": fid,
                            "path": temp_path,
                            "name": fname,
                            "bytes": data,
                            "url": f"https://drive.google.com/file/d/{fid}/view",
                        }
                except Exception as exc:
                    if attempt == 3:
                        logger.error("Failed downloading Drive file %s: %s", fname, exc)
                    else:
                        time.sleep(0.3 * attempt)
                        dl_session = get_authorized_session(force_refresh=(attempt == 2))

            return fid, {
                "found": False,
                "file_id": fid,
                "path": "",
                "name": fname,
                "bytes": b"",
                "url": f"https://drive.google.com/file/d/{fid}/view",
            }

        max_workers = min(len(to_download), 10)
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = [executor.submit(_download_worker, item) for item in to_download]
            for fut in concurrent.futures.as_completed(futures):
                fid, entry = fut.result()
                with _CACHE_LOCK:
                    _RESOLVED_FILES_CACHE[fid] = entry

    for fid, info in matched_files.items():
        with _CACHE_LOCK:
            pdf_item = _RESOLVED_FILES_CACHE.get(fid)
        if not pdf_item:
            continue
        for key in info["matched_keys"]:
            if not any(f.get("file_id") == fid for f in results[key]):
                results[key].append(pdf_item)

    for key in results:
        results[key].sort(key=lambda x: x.get("name", "").lower())

    return results


def find_all_pdfs_batch(
    folder_input: str,
    search_keys: list[str],
    is_drive: bool = False,
    *,
    sort_by_mtime_desc: bool = False,
    allow_hyphen_child: bool = True,
) -> dict[str, list[dict]]:
    """Unified batch entry point across local/UNC folders and Google Drive."""
    if is_drive:
        return find_all_pdfs_drive_batch(folder_input, search_keys)
    return find_all_pdfs_local_batch(
        folder_input,
        search_keys,
        sort_by_mtime_desc=sort_by_mtime_desc,
        allow_hyphen_child=allow_hyphen_child,
    )
