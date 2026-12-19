# Paperflow — self-hosted document conversion & OCR

Paperflow has a browser engine and a self-hosted conversion API. The API does not call iLovePDF, Microsoft Graph, Google, or any hosted conversion/OCR API. It runs open-source engines under your account: LibreOffice for office document rendering, OCRmyPDF + Tesseract for OCR/searchable PDFs, Poppler for PDF rendering/text extraction, Pillow/img2pdf for images, and FastAPI for Paperflow's conversion API.

The English OCR worker and language model are included in the browser build. Dependency packages and base images are downloaded when building; document processing itself runs locally in the browser or on the server you configure.

## Run the complete stack yourself

Install Docker Engine and the Docker Compose plugin on your own computer/server, then:

```sh
cp .env.example .env
docker compose up --build -d
```

Open **http://127.0.0.1:8080** and use the **Engine** control. If you set `PAPERFLOW_API_KEY` in `.env`, enter that same key in the Engine panel. On loopback the key is optional; do not expose an unauthenticated endpoint to the public internet. The API is private behind the frontend container. Uploaded files are put in a temporary job folder and removed after the response. See `.env.example` to tune upload size, timeouts, OCR languages, and worker concurrency.

## Host the UI on Cloudflare and the backend on Render.com

This is a straightforward cloud setup that does not require your computer to stay on. Cloudflare hosts the static React site; Render runs the Docker-based conversion API. Files are sent from the visitor's browser to **your Render service** when the user selects the server engine—this is your own API instance, not an external conversion API provider.

### 1. Deploy the backend on Render

A Render Blueprint is included as `render.yaml`. In Render, choose **New → Blueprint**, connect this GitHub repository/branch, and review the `paperflow-api` web service. Render supports Docker services built from a repository Dockerfile, including a Dockerfile at a non-root path; the service uses `backend/Dockerfile` with the repository root as its build context ([Render Docker docs](https://render.com/docs/docker)).

Set these values in Render's environment settings:

- `PAPERFLOW_API_KEY`: a long random secret. Never commit it. The Blueprint prompts you to supply it.
- `CORS_ORIGINS`: the exact Cloudflare Pages origin, e.g. `https://your-project.pages.dev` (add a custom domain too if you use one).
- `MAX_UPLOAD_MB=80`, `JOB_TIMEOUT_SECONDS=180`, `MAX_CONCURRENT_JOBS=2`, `OCR_LANGUAGES=eng+spa+fra+deu`.
- `PORT=8000` is already set by the Blueprint; the API listens on that port.

Set the Render health-check path to `/api/health` (also configured in `render.yaml`). Once deployed, visit `https://<your-service>.onrender.com/api/health`; a fully provisioned backend should report `ok: true` and the local engine availability.

For real OCR/conversion traffic, choose a paid Render plan with adequate memory. Render's Free web services have 512 MB RAM, spin down after 15 minutes without traffic, and can take about a minute to wake up; that is not a good fit for a responsive LibreOffice/OCR service ([Render Free plan limits](https://render.com/docs/free), [compute plans](https://render.com/docs/compute-plans)). The API only uses temporary job storage, so it does not need a persistent disk.

### 2. Deploy the frontend on Cloudflare Pages

Create a Pages project in Cloudflare and connect the same repository/branch. Set the build command to `npm ci && npm run build` and the output directory to `dist`. Pages serves only the frontend; it does not run the conversion engines. The `render.yaml` Blueprint deploys the API separately.

After both deployments are ready, open the Pages site → **Engine**. Set **Self-hosted server URL** to the Render origin only (for example `https://paperflow-api-abc.onrender.com`, without `/api`), enter the same `PAPERFLOW_API_KEY`, click **Test connection**, then choose **Use my server**. The key is stored in the browser tab's `sessionStorage`; the endpoint is saved locally. CORS must allow the exact Pages origin, or the browser will block uploads.

### Cloudflare Workers + Containers alternative

Instead of Pages + Render, this repo also has a single-origin Workers Static Assets + Containers deployment in `wrangler.jsonc` and `cloudflare/worker.ts`. Cloudflare serves the site and runs the conversion Docker image; no Render service is needed. Deploy it through **Workers Builds** using build command `npm ci && npm run build && npm run check:cloudflare` and deploy command `npm run deploy:cloudflare`. Add the secret `PAPERFLOW_API_KEY` in the Worker's **Settings → Variables and Secrets**. This option requires Cloudflare Containers and is billed separately from static Pages; check the [current pricing](https://developers.cloudflare.com/containers/platform/pricing/) and [limits](https://developers.cloudflare.com/containers/platform/limits/). See [Workers Builds](https://developers.cloudflare.com/workers/ci-cd/builds/) and [Containers deployment](https://developers.cloudflare.com/containers/guides/deploy/).

## Self-hosted API formats

`POST /api/convert` takes multipart fields `file`, `target`, and optional `dpi`, `language`, and `ocr`. Targets: `pdf`, `docx`, `txt`, `jpg`, `png`, `searchable-pdf`, and `visual-docx`. Multipage PDF-to-image output is a ZIP. `/api/capabilities` reports languages and limits. `X-API-Key` is enforced when `PAPERFLOW_API_KEY` is set.

- DOC/DOCX/ODT/RTF/PPT/PPTX/ODS/XLS/XLSX/CSV → PDF/TXT/DOCX uses local LibreOffice.
- PDF → JPG/PNG uses local Poppler; editable PDF → DOCX uses `pdf2docx` reconstruction; PDF → TXT uses `pdftotext`.
- PDF → **visual DOCX** renders each page to a 300-DPI lossless PNG, places each image on its own Word page, then appends a separate editable text transcript. The visible pages retain the rendered logos, stamps, colors, handwriting, and layout; transcript edits cannot move the page artwork. This requires the self-hosted engine.
- Scanned PDF → searchable PDF uses OCRmyPDF/Tesseract. Image → TXT uses Tesseract; image → PDF embeds the image locally.

## Visual fidelity: precise trade-off

A visual DOCX preserves the source renderer's page appearance by making each visible Word page a high-resolution image. That is the strongest way to keep stamps, logos, colors, and layout together for the human eye. The page itself is **not line-by-line editable text**; its OCR transcript is appended separately and is editable. If you edit the transcript, it does not repaint the image. If you need words editable at their original positions, a converter must reconstruct text, fonts, colors, and image patches; layout/color differences then become possible. No cross-format tool can guarantee both arbitrary in-place editability and pixel-identical appearance for every source document.

For an original scanned PDF, **Make PDF searchable** is the closest match: it keeps the PDF's page artwork and adds an invisible recognized text layer. The 300-DPI visual DOCX keeps rendered page artwork in a Word container, not the original vector instructions. PDF-to-PNG is lossless at its chosen 200-DPI render; zooming beyond that can reveal raster pixels. OCR is recognition and may need proofreading.
