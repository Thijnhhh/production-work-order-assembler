# Technical Architecture — Production Work Order Assembler

This document summarizes the architecture, concurrency model, and core algorithms of **Production Work Order Assembler**.

---

## 1. Architectural Overview

The application uses a **Hybrid Desktop–Web architecture**:
- **UI Layer (`assets/`):** Single-page HTML5 / CSS3 / Vanilla ES6 JavaScript app running inside Microsoft Edge Chromium WebView2 via `pywebview`.
- **Local Micro-Server & IPC (`main.py`, `backend/bridge.py`):** An embedded `bottle` WSGI app serves static frontend assets and session JPEG thumbnails from a temporary directory (`%TEMP%/wo_assembler_img_*`), while `BridgeApi` exposes Python methods as asynchronous JavaScript Promises (`window.pywebview.api.*`).
- **Core Engine (`backend/`):** Pure standard-library Python + native C-backed libraries (`PyMuPDF`, `pyzbar`, `pytesseract`, `Pillow`, `google-auth`, `requests`).

![System Architecture Diagram](diagrams/architecture.svg)

---

## 2. Concurrency & I/O Optimizations

### Multi-Threaded Local & Network Discovery (`backend/file_resolver.py`)
- Uses a 32-thread `os.scandir()` worker queue to traverse nested local and Windows UNC (`\\server\share`) directory trees concurrently instead of blocking single-threaded traversal.
- Applies **boundary-safe filename matching** (`matches_filename_boundary`) so shorter IDs (e.g. `ORD-30001-1`) never false-match sibling files (`ORD-30001-10_spec.pdf`).

### Adaptive PDF Opening (`backend/pdf_processor.py`)
- UNC network paths are read sequentially into RAM in a single pass (`open(path, "rb").read()`) before passing to `fitz.open(stream=..., filetype="pdf")`, eliminating high-latency random SMB seeks.
- Local disk files are opened directly with `fitz.open(path)` to leverage the OS page cache.

### Google Drive Lazy Ancestor Cache (`backend/file_resolver.py`, `backend/google_client.py`)
- Authentication uses standard `google-auth` (`google.oauth2.service_account.Credentials` + thread-local `AuthorizedSession` instances with HTTP Keep-Alive pooling).
- Rather than downloading an entire Google Drive folder tree upfront, matched files verify ancestry upward from their parent IDs with a thread-safe `folder_ancestor_cache`.
- Matched PDFs are downloaded concurrently with a `ThreadPoolExecutor` (up to 10 workers).

---

## 3. Detection & Deduplication Algorithms

### Single-Pass Multi-Order Scanning (`backend/pdf_detector.py`)
- Orders sharing the same batch PDF file are grouped so each PDF is opened and scanned **once** across all requested targets.
- **1D Barcode Detection (`pyzbar`):** Crops the header top 32% band first (fast path), falls back to the bottom 32% band rotated 180° (for upside-down scans), and finally checks the full page.
- **Boundary Scan (Multi-Page Range Mode):** Walks pages sequentially; when an Order ID barcode starts on page `P`, subsequent continuation pages without a new order barcode are attached to that order until a different order barcode is detected.
- **OCR Fallback (`pytesseract`):** Runs Tesseract with `--psm 6` (uniform block segmentation) at 150 DPI on image-only pages, automatically retrying on a 180°-rotated image if the upright pass misses.

### Cluster-Jump Binary Search Deduplication (`backend/pdf_deduplicator.py`)
Production specification packs often repeat identical SKU/label pages in contiguous blocks (`A A A ... B B B ... C C C ...`).
1. Page 1 auto-calibrates fast **TEXT mode** (regex for 13-digit EAN-13/GTIN-13 IDs) or falls back to **BARCODE mode** with a progressive tight ROI crop.
2. For each cluster, the scanner probes forward with exponentially growing step sizes (`1, 2, 4, 8, 16, ...`) until the SKU changes, then binary-searches the exact cluster transition boundary.
3. Reduces page reads from $O(N)$ to $O(K \log(N / K))$, where $K$ is the number of unique SKUs and $N$ is total pages.

---

## 4. Zero-Intermediate-Disk Vector Export

- During Auto Detect, matched pages for each `(order_id, doc_type)` pair are copied into in-memory `fitz.Document` buffers (`AUTO_DETECT_RAM_CACHE`).
- Clicking **Preview** renders JPEG thumbnails directly from RAM with zero disk or network I/O.
- Clicking **Export PDF** concatenates vector page streams via `insert_pdf()` and writes the final PDF(s) with `garbage=3, deflate=True`, enforcing Windows `MAX_PATH` (259 usable characters) and automatically appending ` (1)`, ` (2)`, ... if the destination file is locked by a PDF viewer.
