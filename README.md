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
- PDF → page-by-page JPG
- Text-based PDF → DOCX
- Scanned PDF → searchable PDF with a transparent OCR text layer, plus editable OCR text
- Image → editable OCR text
- OCR text export as TXT, DOCX, or PDF

PDF rendering uses PDF.js. OCR uses Tesseract.js with the English language model. On first OCR use, Tesseract downloads its worker/language assets from jsDelivr; the document itself remains local. Internet access is required until these assets are cached by the browser.

## Hosting on GitHub Pages

Yes—this project is a static site, so GitHub Pages can host the interface and client-side converters without an app server. A GitHub Actions workflow is included at `.github/workflows/deploy-pages.yml`; it builds and publishes on pushes to `main` or `arena/**`. In the repository settings, enable **Pages → Build and deployment → GitHub Actions**. For this repository the expected project-site URL is `https://figuringoutthings8.github.io/Edit-OCR-PDF/` once Pages is enabled and a deployment succeeds.

Pages does not provide a backend. Browser storage is suitable only for small, device-local preferences/history. It is not shared, backed up, or durable like a database, and it does not provide accounts, cloud files, or server-side conversion. For those features, keep the Pages frontend and add an API/object-storage backend (for example, a small FastAPI or Node service on a platform such as Fly.io, Render, or Cloud Run, with private object storage and automatic file deletion). Do not store uploaded file contents in `localStorage`.

## Fidelity and OCR limitations

An exact, pixel-identical conversion across unrelated formats cannot be guaranteed: formats have different layout and font models, and missing fonts, embedded charts, complex tables, forms, and scanned content behave differently. PDF-to-JPG preserves the rendered appearance; the DOCX↔PDF text conversions intentionally prioritize editable text over matching the original document's styles. OCR is recognition, not recovery of the original source file: accuracy depends on scan quality, language, layout, and handwriting. The searchable-PDF feature keeps the original PDF page artwork and adds invisible recognized text; the OCR text layer uses a standard Latin PDF font, so non-Latin scripts may not be fully searchable in that PDF. The separately exported DOCX/TXT contains Tesseract's recognized text and may need proofreading.

For high-fidelity Word/Excel/PowerPoint conversion, PDF editing, more OCR languages, large files, or guaranteed fidelity, use a server-side conversion engine (for example LibreOffice in a sandboxed worker) and a carefully selected commercial/document OCR engine. GitHub Pages alone cannot run these server-side programs.
