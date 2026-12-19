# Paperflow — browser-based document tools

A static React/Vite app for common document conversions and OCR. The app runs in the browser: uploaded document bytes are processed locally and are never sent to an application server. Recent activity stores only filenames, tool names, timestamps, and file sizes in `localStorage`; it does not store the documents themselves.

## Run locally

```sh
npm ci
npm run dev
```

## Available tools

- Image (PNG/JPEG/WEBP) → PDF
- DOCX → PDF (text extraction and a clean re-layout; **not** a faithful reproduction of the DOCX design)
- TXT/Markdown → PDF
- PDF → page-by-page JPG or lossless PNG renders at 200 DPI
- Text-based PDF → DOCX
- Scanned PDF → searchable PDF with a transparent OCR text layer, plus editable OCR text
- Image → editable OCR text
- OCR text export as TXT, DOCX, or PDF

PDF rendering uses PDF.js. OCR uses Tesseract.js with the English language model. On first OCR use, Tesseract downloads its worker/language assets from jsDelivr; the document itself remains local. Internet access is required until these assets are cached by the browser.

## Hosting on GitHub Pages

Yes—this project is a static site, so GitHub Pages can host the interface and client-side converters without an app server. A GitHub Actions workflow is included at `.github/workflows/deploy-pages.yml`; it builds and publishes on pushes to `main` or `arena/**`. In the repository settings, enable **Pages → Build and deployment → GitHub Actions**. For this repository the expected project-site URL is `https://figuringoutthings8.github.io/Edit-OCR-PDF/` once Pages is enabled and a deployment succeeds.

Pages does not provide a backend. Browser storage is suitable only for small, device-local preferences/history. It is not shared, backed up, or durable like a database, and it does not provide accounts, cloud files, or server-side conversion. For those features, keep the Pages frontend and add an API/object-storage backend (for example, a small FastAPI or Node service on a platform such as Fly.io, Render, or Cloud Run, with private object storage and automatic file deletion). Do not store uploaded file contents in `localStorage`.

## Fidelity and OCR limitations

## What “pixel-identical” can actually mean

There is no general-purpose converter that can guarantee pixel-identical output **and** keep a document semantically editable across arbitrary formats. A DOCX page is a reflowable description; PDF is fixed-layout; JPG is lossy; fonts, renderers, print settings, and color-management change pixels. A practical, testable visual guarantee is possible only after choosing a *reference renderer and resolution*: render each source page with that renderer, then package those exact pixels as lossless PNG/TIFF pages in a PDF. At that chosen raster resolution the exported page artwork is preserved; text, vectors, links, accessibility, and editability are flattened/lost. OCR may add a separate invisible text layer, but does not recover original formatting.

For PDFs this app now offers PDF→PNG at a fixed 200 DPI using PDF.js. PNG avoids JPG compression artifacts, but 200-DPI raster output is not identical to the original vector PDF at every zoom level. PDF→JPG is necessarily lossy. Image→PDF embeds the source image, and scanned-PDF OCR preserves the original PDF page artwork while adding hidden recognized text.

For Office files, fidelity requires converting through the document's authoritative renderer (ideally Word/Excel/PowerPoint itself), with the exact fonts, versions, and print settings. Microsoft Graph offers an authenticated `driveItem/content?format=pdf` conversion for supported formats, but it requires the file to be in OneDrive/SharePoint and has a 2 MB conversion limit; this would send documents to Microsoft and therefore cannot honestly be described as local-only ([Microsoft Graph conversion docs](https://learn.microsoft.com/en-us/graph/api/driveitem-get-content-format?view=graph-rest-1.0)). A self-hosted LibreOffice worker is a practical open-source fallback, but it is a different renderer and is not a pixel-identity guarantee. A production fidelity pipeline should preserve the source, generate a PDF with the chosen native renderer, embed fonts where licensing permits, rasterize both reference and output at the same DPI, compute per-pixel differences, and reject/flag anything that exceeds a declared tolerance.

The current DOCX→PDF option extracts text and lays it out anew; it is explicitly **not** a faithful style-preserving conversion. The text-based PDF→DOCX option likewise extracts text rather than reconstructing original formatting. OCR is recognition, not recovery of the source; accuracy depends on scan quality, language, layout, and handwriting. The OCR text layer currently uses a standard Latin PDF font, so non-Latin scripts may not be fully searchable in the PDF. The separately exported DOCX/TXT contains recognized text and may need proofreading.

To offer authoritative Office rendering while retaining a static GitHub Pages frontend, add a separately hosted, authenticated conversion API. If files must never leave the user's device, the alternative is to use the user's own desktop Word/Excel export or a native local LibreOffice install; a static browser page cannot invoke those native renderers. GitHub Pages alone cannot run a server-side converter.
