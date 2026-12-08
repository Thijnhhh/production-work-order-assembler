# Synthetic Sample Data (`sample_data/`)

All PDFs in this directory are **100% synthetic** and generated programmatically via `scripts/generate_sample_data.py` so anyone cloning the repository can immediately test every feature flag offline without Google Cloud credentials.

## Included Scenarios

1. **`scenario_1_standard/`** — *Barcode + Text + Optional Spec Key*
   - Isolates `ORD-10001-1` and `ORD-10001-2` from a 4-page multi-order batch PDF via 1D Code 128 barcodes.
   - Matches specifications directly by Order ID (`ORD-10001-1`) and by secondary Spec Key (`SPEC-8802`).
2. **`scenario_2_boundary_ocr/`** — *Boundary Scan (Multi-Page Range) + OCR Fallback*
   - Pure rasterized image-only PDFs (zero searchable text layer).
   - `ORD-20001-1` spans 3 contiguous pages where only page 1 has a barcode (stops cleanly before unrelated order `ORD-20001-9`).
   - `ORD-20001-2` is rotated **180° upside-down** to demonstrate automatic 180° barcode and Tesseract OCR fallback.
3. **`scenario_3_entire_dedup/`** — *Entire File + Cluster-Jump Deduplication*
   - Boundary-safe filename resolution matches `ORD-30001-1_spec.pdf` while ignoring the decoy `ORD-30001-10_spec.pdf`.
   - Deduplicates 24 contiguous repeated EAN-13 label pages (3 SKUs × 8 copies) down to **3 unique pages** directly in RAM using `O(K log(N/K))` Cluster-Jump Binary Search.

## Regenerating Sample PDFs

```bash
python scripts/generate_sample_data.py
```
