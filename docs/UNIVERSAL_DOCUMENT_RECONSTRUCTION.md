# Universal document reconstruction roadmap

## Product contract

Paperflow should accept documents with different formats, page sizes, orientations, resolutions, page counts, and mixed content. It must not assume A4, portrait orientation, one page size per file, or a single OCR/conversion strategy.

The product should distinguish two different outcomes:

- **Native preservation:** keep an already-editable source package and its original objects/structure whenever the requested output is compatible with the source.
- **Reconstruction:** for scans, images, and PDFs without a reusable editable source, create editable text positioned against preserved visual artwork. This is an approximation and must report uncertainty rather than claim perfect recovery.

## Input-aware processing paths

| Input | Preferred path |
|---|---|
| DOCX | Preserve the original package for visual-preservation output; provide a separate normalized/reconstruction mode only when requested |
| DOC, ODT, RTF | Convert using LibreOffice with page geometry and fonts recorded; preserve native structure where a reliable direct conversion exists |
| PDF with text | Extract text spans, font metadata, positions, vector drawings, images, crop/media boxes, rotation, and per-page dimensions before OCR fallback |
| Scanned PDF | Render pages at bounded adaptive resolution; detect layout regions; OCR text; preserve non-text artwork; reconstruct editable text boxes |
| Raster image | Respect pixel dimensions and embedded DPI/orientation metadata; infer physical page size only when metadata supports it, otherwise expose the assumption |
| PPT/PPTX/ODP | Treat slides as slide canvases, not paper pages; preserve slide dimensions, text, shapes, images, and z-order |
| XLS/XLSX/ODS/CSV | Treat sheets as grids with print areas and page-break settings; preserve cells, formulas, formatting, widths, heights, and sheet relationships where possible |
| TXT/MD | Apply an explicit generated-page layout; do not claim source margins or formatting existed |

## Geometry and layout rules

- Read each page's actual MediaBox/CropBox, rotation, UserUnit, and physical dimensions.
- Preserve mixed page sizes and orientations within one PDF or output document.
- Keep coordinates in a normalized page coordinate system and transform consistently between source pixels, PDF points, and Word EMUs.
- Do not use fixed percentage bands to decide that headers or footers are never editable. Region classification must be layout-aware and configurable.
- Avoid changing source content when OCR confidence is low or a text region overlaps a logo, stamp, signature, watermark, or illustration.
- Retain original handwriting and signatures as visual objects. Handwriting transcription, if offered, must be a separate editable text layer and must never replace the original mark.
- Preserve watermarks as artwork, including pale colored, translucent, diagonal, and repeated watermarks that cross behind text. OCR cleanup must protect colored watermark pixels even when they overlap an OCR word box; ambiguous overlap should favor retaining the artwork over aggressive text erasure.
- Apply the same colored-artwork protection in both server-side Python OCR cleanup and the in-browser JavaScript fallback so output behavior does not change merely because the user switched execution paths.
- Preserve source colors and estimate fonts conservatively; report font substitutions and uncertain formatting.

## Verification and quality gates

Each supported path needs fixtures covering:
- small and large pages, custom dimensions, portrait and landscape;
- mixed-size multipage PDFs;
- letterheads, logos, seals, stamps, watermarks, photographs, signatures, handwriting;
- headers, footers, columns, tables, forms, checkboxes, and dense text;
- multilingual scripts and rotated/skewed scans;
- low-resolution, faint, noisy, and unevenly lit scans.

Automated checks should include output-openability, page count and geometry, text coverage, object counts, and visual image-difference metrics. A human-review report should identify low-confidence or overlapping regions.

## Current scope of this branch

This branch adds a non-destructive path for DOCX-to-visual-DOCX: it copies the native DOCX package rather than rasterizing it through PDF. A regression test protects that behavior.

The existing scanned-PDF reconstruction still uses a full-page raster with OCR text overlays and has known limitations, including heuristic font sizing, limited paragraph semantics, and imperfect text/artwork separation. The current PDF OCR path also has a fixed vertical inclusion heuristic. Those limitations require separate, measured improvements; they are not solved by the DOCX preservation change.

The current conversion service also applies deployment limits for uploads, page count, image pixels, concurrency, and processing time. Those are resource-safety limits, not universal format limits, and should be configurable according to the deployment's available resources.

## Delivery policy

Do not advertise a format as fully structurally reconstructed until its own fixtures and visual regression tests pass. If a format can only be preserved as page artwork with editable OCR overlays, label it as visual reconstruction and explain the trade-off in the UI.
