import React, { useCallback, useEffect, useRef, useState } from 'react';
import { flattenOcrWords } from './ocrWords.js';
import { cleanOcrGlyphs, makePositionedPdfDocx } from './visualDocx.js';
import { cleanStationeryPage, makeStationeryDocx, prepareStationeryDraft } from './stationery.js';
import {
  ArrowDownToLine, ArrowLeftRight, ArrowRight, BadgeCheck, BookOpenText, Check,
  ChevronDown, CircleHelp, CloudOff, FileImage, FileInput, FileOutput,
  FileSearch, FileText, Files, Image, LockKeyhole, Menu, MoreHorizontal, ScanText,
  Server, ShieldCheck, Sparkles, Upload, X, Zap
} from 'lucide-react';
let pdfjsPromise;
const getPdfJs = async () => {
  if (!pdfjsPromise) pdfjsPromise = import('pdfjs-dist').then(async lib => {
    const workerUrl = (await import('pdfjs-dist/build/pdf.worker.min.mjs?url')).default;
    lib.GlobalWorkerOptions.workerSrc = workerUrl;
    return lib;
  });
  return pdfjsPromise;
};

const TOOL_GROUPS = [
  { title: 'Convert to PDF', tools: [
    { id: 'image-pdf', label: 'Image to PDF', icon: Image, accepts: '.jpg,.jpeg,.png,.webp,.tif,.tiff,.bmp', formats: 'JPG, PNG, WEBP, TIFF, BMP', tone: 'violet' },
    { id: 'word-pdf', label: 'Word to PDF', icon: FileText, accepts: '.docx,.doc', formats: 'DOCX', tone: 'blue' },
    { id: 'text-pdf', label: 'Text to PDF', icon: FileInput, accepts: '.txt,.md', formats: 'TXT, MD', tone: 'green' },
  ]},
  { title: 'Convert from PDF', tools: [
    { id: 'pdf-image', label: 'PDF to JPG', icon: FileImage, accepts: '.pdf', formats: 'PDF', tone: 'orange' },
    { id: 'pdf-png', label: 'PDF to PNG · 200 DPI', icon: FileImage, accepts: '.pdf', formats: 'PDF', tone: 'violet' },
    { id: 'pdf-visual-docx', label: 'Any document to Word (visual)', icon: BookOpenText, accepts: '.pdf,.doc,.docx,.odt,.rtf,.ppt,.pptx,.odp,.xls,.xlsx,.ods,.csv,.txt,.md,.png,.jpg,.jpeg,.webp,.tif,.tiff,.bmp', formats: 'PDF, Office, images, TXT, MD', tone: 'pink' },
    { id: 'pdf-text', label: 'PDF to Word (editable)', icon: BookOpenText, accepts: '.pdf', formats: 'PDF', tone: 'blue' },
  ]},
  { title: 'OCR & edit', tools: [
    { id: 'ocr-pdf', label: 'Make PDF searchable', icon: ScanText, accepts: '.pdf', formats: 'Scanned PDF', tone: 'violet', featured: true },
    { id: 'ocr-image', label: 'Image to editable text', icon: FileSearch, accepts: '.jpg,.jpeg,.png,.webp,.tif,.tiff,.bmp', formats: 'JPG, PNG, WEBP, TIFF, BMP', tone: 'pink' },
  ]},
  { title: 'Stationery', tools: [
    { id: 'stationery-template', label: 'Create stationery template', icon: FileImage, accepts: '.pdf,.jpg,.jpeg,.png,.webp,.tif,.tiff,.bmp', formats: 'PDF, scanned images', tone: 'green' },
  ]},
];
const ALL_TOOLS = TOOL_GROUPS.flatMap(g => g.tools);
const toolDescriptions = {
  'image-pdf': 'Place your scan on a PDF page without resampling supported source images.',
  'word-pdf': 'Extract DOCX text into a clean PDF. Original page styling is not retained.',
  'text-pdf': 'Turn plain text or Markdown into a PDF.',
  'pdf-image': 'Export every PDF page as a high-resolution JPG.',
  'pdf-png': 'Lossless PNG page renders at 200 DPI; unlike JPG, PNG adds no compression artifacts.',
  'pdf-visual-docx': 'Convert PDFs, Office documents, spreadsheets, presentations, images, and text files into a page-faithful Word copy. Preserve rendered page size, padding, margins, letterhead, logos, watermarks, signatures, and images as artwork; keep the letter body and recognized dates editable with OCR.',
  'pdf-text': 'Rebuild selectable PDF text; if a page is a scan, run local OCR and export editable text. Layout may change.',
  'ocr-pdf': 'Recognize scanned pages and add a hidden, searchable text layer.',
  'ocr-image': 'Read text from an image and edit or export the result.',
  'stationery-template': 'Create a reusable Word stationery template from scanned paper. Review OCR suggestions, remove typed body text, and retain the rest as a movable page background.'
};
const iconClass = tone => `tool-icon ${tone}`;
const prettySize = bytes => bytes < 1024 * 1024 ? `${Math.max(1, Math.round(bytes / 1024))} KB` : `${(bytes / 1024 / 1024).toFixed(1)} MB`;
const storageRemove = (store, key) => { try { window[store]?.removeItem(key); } catch { /* Storage may be disabled. */ } };
const downloadBlob = (blob, name) => {
  const url = URL.createObjectURL(blob); const a = document.createElement('a');
  a.href = url; a.download = name || 'download'; a.style.display = 'none';
  document.body.appendChild(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(url), 1_000);
};
const outputName = (name, ext) => `${name.replace(/\.[^.]+$/, '')}.${ext}`;
async function fetchWithTimeout(url, options = {}, timeoutMs = 240_000) {
  const controller = new AbortController(); const timer = setTimeout(() => controller.abort(), timeoutMs);
  try { return await fetch(url, { ...options, signal: controller.signal }); }
  catch (error) {
    if (error?.name === 'AbortError') {
      const timeout = new Error(`The server did not respond within ${Math.round(timeoutMs / 1000)} seconds.`);
      timeout.code = 'SERVER_TIMEOUT';
      throw timeout;
    }
    if (error instanceof TypeError) {
      const unreachable = new Error('Could not reach the conversion server. Check its URL, connection, and CORS settings.');
      unreachable.code = 'SERVER_UNREACHABLE';
      throw unreachable;
    }
    throw error;
  } finally { clearTimeout(timer); }
}
const canRunVisualLocally = error => ['SERVER_TIMEOUT', 'SERVER_UNREACHABLE'].includes(error?.code);
const pdfDocument = async file => (await getPdfJs()).getDocument({ data: await file.arrayBuffer() }).promise;
const canvasToBlob = canvas => new Promise((resolve, reject) => canvas.toBlob(blob => blob ? resolve(blob) : reject(new Error('Could not create image.')), 'image/jpeg', .94));
const sanitizePdfText = text => text.replace(/[^\x20-\xFF\n\t]/g, '?');
const pageImageName = (name, page, extension) => `${name.replace(/\.[^.]+$/, '')}-page-${String(page).padStart(2, '0')}.${extension}`;

async function imageDpi(file) {
  const bytes = new Uint8Array(await file.slice(0, Math.min(file.size, 4 * 1024 * 1024)).arrayBuffer());
  const fallback = [300, 300];
  const valid = (x, y) => Number.isFinite(x) && Number.isFinite(y) && x >= 10 && x <= 2400 && y >= 10 && y <= 2400;
  const u16 = (view, offset, little) => view.getUint16(offset, little);
  const u32 = (view, offset, little) => view.getUint32(offset, little);
  const parseTiff = (start, end) => {
    if (start + 8 > end || start + 8 > bytes.length) return null;
    const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    const little = bytes[start] === 0x49 && bytes[start + 1] === 0x49;
    if ((!little && !(bytes[start] === 0x4d && bytes[start + 1] === 0x4d)) || u16(view, start + 2, little) !== 42) return null;
    const ifd = start + u32(view, start + 4, little);
    if (ifd + 2 > end || ifd + 2 > bytes.length) return null;
    const count = Math.min(u16(view, ifd, little), 256); let x = null; let y = null; let unit = 2;
    const rational = entry => {
      if (u16(view, entry + 2, little) !== 5 || u32(view, entry + 4, little) !== 1) return null;
      const offset = start + u32(view, entry + 8, little);
      if (offset + 8 > end || offset + 8 > bytes.length) return null;
      const numerator = u32(view, offset, little); const denominator = u32(view, offset + 4, little);
      return denominator ? numerator / denominator : null;
    };
    for (let i = 0; i < count; i++) {
      const entry = ifd + 2 + i * 12; if (entry + 12 > end || entry + 12 > bytes.length) break;
      const tag = u16(view, entry, little);
      if (tag === 282) x = rational(entry);
      else if (tag === 283) y = rational(entry);
      else if (tag === 296) unit = u16(view, entry + 8, little);
    }
    const factor = unit === 3 ? 2.54 : unit === 2 ? 1 : 0;
    if (!factor || !valid(x * factor, y * factor)) return null;
    return [x * factor, y * factor];
  };

  // PNG pHYs stores pixels per meter; convert to dots per inch.
  if (bytes[0] === 0x89 && bytes[1] === 0x50) {
    for (let offset = 8; offset + 20 <= bytes.length;) {
      const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
      const size = u32(view, offset, false); const type = String.fromCharCode(...bytes.slice(offset + 4, offset + 8));
      if (type === 'pHYs' && size >= 9 && bytes[offset + 16] === 1) {
        const dpi = [u32(view, offset + 8, false) * 0.0254, u32(view, offset + 12, false) * 0.0254];
        return valid(...dpi) ? dpi : fallback;
      }
      if (type === 'IEND' || size > bytes.length - offset - 12) break;
      offset += size + 12;
    }
  }
  // TIFF resolution tags (and JPEG EXIF) use the same IFD structure.
  if ((bytes[0] === 0x49 && bytes[1] === 0x49) || (bytes[0] === 0x4d && bytes[1] === 0x4d)) {
    return parseTiff(0, bytes.length) || fallback;
  }
  // JPEG JFIF density, then EXIF density if JFIF doesn't provide it.
  if (bytes[0] === 0xff && bytes[1] === 0xd8) {
    let offset = 2;
    while (offset + 4 < bytes.length && bytes[offset] === 0xff) {
      const marker = bytes[offset + 1]; const length = (bytes[offset + 2] << 8) | bytes[offset + 3];
      if (length < 2 || offset + 2 + length > bytes.length) break;
      const data = offset + 4;
      if (marker === 0xe0 && String.fromCharCode(...bytes.slice(data, data + 5)) === 'JFIF\0') {
        const unit = bytes[data + 7]; const factor = unit === 2 ? 2.54 : unit === 1 ? 1 : 0;
        const dpi = [((bytes[data + 8] << 8) | bytes[data + 9]) * factor, ((bytes[data + 10] << 8) | bytes[data + 11]) * factor];
        if (factor && valid(...dpi)) return dpi;
      }
      if (marker === 0xe1 && String.fromCharCode(...bytes.slice(data, data + 6)) === 'Exif\0\0') {
        const dpi = parseTiff(data + 6, offset + 2 + length);
        if (dpi) return dpi;
      }
      if (marker === 0xda || marker === 0xd9) break;
      offset += length + 2;
    }
  }
  return fallback;
}

async function extractPdfText(file, onProgress, { ocrScannedPages = false } = {}) {
  const pdf = await pdfDocument(file); let text = ''; let worker = null; let usedOcr = false; let activePage = 1;
  try {
    for (let i = 1; i <= pdf.numPages; i++) {
      activePage = i;
      const page = await pdf.getPage(i); const content = await page.getTextContent();
      let pageText = content.items.map(item => item.str).join(' ').trim();
      if (ocrScannedPages && pageText.replace(/\s/g, '').length < 80) {
        worker ||= await getOcrWorker(message => {
          if (message.status === 'recognizing text') onProgress(Math.round(((activePage - 1) + message.progress) / pdf.numPages * 100));
        });
        const viewport = page.getViewport({ scale: 1.8 });
        const canvas = document.createElement('canvas'); canvas.width = Math.ceil(viewport.width); canvas.height = Math.ceil(viewport.height);
        await page.render({ canvasContext: canvas.getContext('2d'), viewport }).promise;
        const { data } = await worker.recognize(canvas, {}, { text: true });
        const recognized = data.text?.trim() || '';
        if (recognized.replace(/\s/g, '').length > pageText.replace(/\s/g, '').length * 1.2) {
          pageText = recognized; usedOcr = true;
        }
      }
      text += `Page ${i}\n${pageText}\n\n`;
      onProgress(Math.round(i / pdf.numPages * 100));
    }
  } finally { if (worker) await worker.terminate(); }
  const result = text.trim();
  return ocrScannedPages ? { text: result, usedOcr } : result;
}
async function renderPdfJpg(file, onProgress) {
  const pdf = await pdfDocument(file); const outputs = [];
  for (let i = 1; i <= pdf.numPages; i++) {
    const page = await pdf.getPage(i); const viewport = page.getViewport({ scale: 1.8 });
    const canvas = document.createElement('canvas'); canvas.width = viewport.width; canvas.height = viewport.height;
    await page.render({ canvasContext: canvas.getContext('2d'), viewport }).promise;
    outputs.push({ blob: await canvasToBlob(canvas), name: pageImageName(file.name, i, 'jpg') });
    onProgress(Math.round(i / pdf.numPages * 100));
  }
  return outputs;
}
async function renderPdfPng(file, onProgress) {
  const pdf = await pdfDocument(file); const outputs = [];
  for (let i = 1; i <= pdf.numPages; i++) {
    const page = await pdf.getPage(i); const viewport = page.getViewport({ scale: 200 / 72 });
    const canvas = document.createElement('canvas'); canvas.width = Math.ceil(viewport.width); canvas.height = Math.ceil(viewport.height);
    await page.render({ canvasContext: canvas.getContext('2d'), viewport }).promise;
    const blob = await new Promise((resolve, reject) => canvas.toBlob(value => value ? resolve(value) : reject(new Error('Could not create PNG.')), 'image/png'));
    outputs.push({ blob, name: pageImageName(file.name, i, 'png') });
    onProgress(Math.round(i / pdf.numPages * 100));
  }
  return outputs;
}
async function imageAsPdf(inputFiles) {
  const files = Array.isArray(inputFiles) ? inputFiles : [inputFiles];
  const { PDFDocument } = await import('pdf-lib');
  const doc = await PDFDocument.create();
  for (const file of files) {
    let bytes = await file.arrayBuffer();
    let image;
    if (file.type === 'image/png') image = await doc.embedPng(bytes);
    else if (file.type === 'image/jpeg') image = await doc.embedJpg(bytes);
    else {
      const bitmap = await createImageBitmap(file);
      const canvas = document.createElement('canvas'); canvas.width = bitmap.width; canvas.height = bitmap.height;
      canvas.getContext('2d').drawImage(bitmap, 0, 0); bitmap.close();
      bytes = await new Promise((resolve, reject) => canvas.toBlob(blob => blob ? blob.arrayBuffer().then(resolve) : reject(new Error(`Could not decode ${file.name}.`)), 'image/png'));
      image = await doc.embedPng(bytes);
    }
    const [dpiX, dpiY] = await imageDpi(file);
    const pageWidth = image.width * 72 / dpiX;
    const pageHeight = image.height * 72 / dpiY;
    const page = doc.addPage([pageWidth, pageHeight]);
    page.drawImage(image, { x: 0, y: 0, width: pageWidth, height: pageHeight });
  }
  return new Blob([await doc.save()], { type: 'application/pdf' });
}
async function makePdf(text) {
  const { jsPDF } = await import('jspdf');
  const doc = new jsPDF({ unit: 'pt', format: 'a4' });
  const lines = doc.splitTextToSize(text || ' ', 515); let y = 52;
  for (const line of lines) { if (y > 785) { doc.addPage(); y = 52; } doc.text(line, 42, y); y += 16; }
  return doc.output('blob');
}
async function makeDocx(text) {
  const { Document, Packer, Paragraph, TextRun } = await import('docx');
  const lines = (text || '').split(/\r?\n/);
  const doc = new Document({ sections: [{ children: lines.map(line => new Paragraph({ children: [new TextRun(line || ' ')] })) }] });
  return Packer.toBlob(doc);
}
async function visualPdfFromInput(file) {
  const extension = file.name.toLowerCase().split('.').pop();
  if (extension === 'pdf') return file;
  if (['png', 'jpg', 'jpeg', 'webp', 'tif', 'tiff', 'bmp'].includes(extension)) {
    const pdf = await imageAsPdf(file);
    return new File([pdf], outputName(file.name, 'pdf'), { type: 'application/pdf' });
  }
  if (['txt', 'md'].includes(extension)) {
    const pdf = await makePdf(await file.text());
    return new File([pdf], outputName(file.name, 'pdf'), { type: 'application/pdf' });
  }
  throw new Error('This document type needs the self-hosted conversion engine to preserve its original page layout and margins. Reconnect the server and try again.');
}
async function recognizeImage(image, worker, onProgress) {
  const { data } = await worker.recognize(image, {}, { text: true, blocks: true });
  onProgress(100);
  return data;
}
async function getOcrWorker(logger) {
  const { createWorker } = await import('tesseract.js');
  const base = import.meta.env.BASE_URL;
  return createWorker('eng', 1, {
    workerPath: `${base}tesseract/worker.min.js`,
    corePath: `${base}tesseract/core/`,
    langPath: `${base}tesseract/lang`,
    logger,
  });
}
async function convertOnSelfHostedServer({ file, files = [file], tool, baseUrl, apiKey, onProgress, setOcrText }) {
  const targetByTool = {
    'image-pdf': 'pdf', 'word-pdf': 'pdf', 'text-pdf': 'pdf', 'pdf-image': 'jpg',
    'pdf-png': 'png', 'pdf-visual-docx': 'visual-docx', 'pdf-text': 'docx', 'ocr-pdf': 'searchable-pdf', 'ocr-image': 'txt',
  };
  const target = targetByTool[tool.id];
  if (!target) throw new Error('This conversion is not supported by the self-hosted engine.');
  const apiBase = baseUrl.trim().replace(/\/+$/, '');
  if (!apiBase) throw new Error('Enter your self-hosted server URL in Engine settings first.');
  const capsResponse = await fetchWithTimeout(`${apiBase}/api/capabilities`, {}, 15_000);
  if (!capsResponse.ok) throw new Error(`Could not read server capabilities (HTTP ${capsResponse.status}).`);
  let serverLimits;
  try { serverLimits = await capsResponse.json(); }
  catch { throw new Error('The server returned invalid capabilities data. Check the server URL.'); }
  const inputFiles = tool.id === 'image-pdf' ? files.filter(Boolean) : [file];
  const maxUploadMb = Number(serverLimits.max_upload_mb) || 10;
  const totalBytes = inputFiles.reduce((sum, item) => sum + item.size, 0);
  if (totalBytes > maxUploadMb * 1024 * 1024) throw new Error(`Combined files exceed this server's ${maxUploadMb} MB upload limit.`);
  const maxImageFiles = Number(serverLimits.max_image_files) || 5;
  if (tool.id === 'image-pdf' && inputFiles.length > maxImageFiles) throw new Error(`Select no more than ${maxImageFiles} scanned images per PDF.`);
  const maxDpi = Number(serverLimits.max_dpi) || 200;
  const form = new FormData();
  if (tool.id === 'image-pdf') inputFiles.forEach(item => form.append('files', item));
  else form.append('file', file);
  form.append('target', target);
  if (target === 'png' || target === 'jpg') form.append('dpi', String(Math.min(200, maxDpi)));
  if (target === 'visual-docx') form.append('dpi', String(Math.min(Number(serverLimits.visual_docx_dpi) || 200, maxDpi)));
  if (target === 'searchable-pdf' || target === 'visual-docx' || (target === 'docx' && tool.id === 'pdf-text') || (target === 'txt' && tool.id === 'ocr-image')) {
    const languages = Array.isArray(serverLimits.ocr_languages) ? serverLimits.ocr_languages : [];
    form.append('language', languages.includes('eng') ? 'eng' : (languages[0] || 'eng'));
  }
  onProgress(10);
  const response = await fetchWithTimeout(`${apiBase}/api/convert`, {
    method: 'POST', headers: apiKey ? { 'X-API-Key': apiKey } : {}, body: form,
  }, 240_000);
  if (!response.ok) {
    let detail = `Self-hosted converter returned ${response.status}.`;
    try { detail = (await response.json()).detail || detail; } catch { /* retain status */ }
    throw new Error(detail);
  }
  onProgress(88);
  const blob = await response.blob();
  const disposition = response.headers.get('Content-Disposition') || '';
  const encoded = disposition.match(/filename\*=UTF-8''([^;]+)/i)?.[1];
  const quoted = disposition.match(/filename="?([^";]+)"?/i)?.[1];
  let name = encoded ? decodeURIComponent(encoded) : (quoted || outputName(file.name, target === 'searchable-pdf' ? 'searchable.pdf' : target));
  if (tool.id === 'ocr-image') {
    const text = await blob.text(); setOcrText(text);
    onProgress(100); return { text, label: 'Text recognized by your server' };
  }
  if (tool.id === 'ocr-pdf') {
    const searchable = new File([blob], name, { type: 'application/pdf' });
    const text = await extractPdfText(searchable, onProgress); setOcrText(text);
    return { blob, name, label: 'Searchable PDF created by your server', extracted: text };
  }
  onProgress(100);
  const label = tool.id === 'pdf-visual-docx'
    ? 'Visual Word copy created with positioned editable OCR text over the scanned artwork'
    : `Converted by your self-hosted engine${blob.type === 'application/zip' ? ' (all pages)' : ''}`;
  return { blob, name, label };
}

export default function App() {
  const [activeTool, setActiveTool] = useState(ALL_TOOLS.find(tool => tool.id === 'ocr-pdf'));
  const [file, setFile] = useState(null);
  const [batchFiles, setBatchFiles] = useState([]);
  const [dragging, setDragging] = useState(false);
  const [busy, setBusy] = useState(false);
  const [progress, setProgress] = useState(0);
  const [result, setResult] = useState(null);
  const [stationeryDraft, setStationeryDraft] = useState(null);
  const [error, setError] = useState('');
  const [ocrText, setOcrText] = useState('');
  const selfHostedBuild = import.meta.env.VITE_SELF_HOSTED_MODE === 'true';
  const [engineMode, setEngineMode] = useState(selfHostedBuild ? 'server' : 'browser');
  const [serverUrl, setServerUrl] = useState(selfHostedBuild ? window.location.origin : '');
  const [apiKey, setApiKey] = useState('');
  const [serverPanel, setServerPanel] = useState(false);
  const [toolMenuOpen, setToolMenuOpen] = useState(false);
  const [serverMessage, setServerMessage] = useState('');
  const [serverStatus, setServerStatus] = useState('unknown');
  const [serverCapabilities, setServerCapabilities] = useState(null);
  useEffect(() => {
    // Remove data saved by older versions; file metadata, engine settings, and API keys stay in page memory only.
    for (const [store, key] of [
      ['localStorage', 'paperflow-history'],
      ['localStorage', 'paperflow-engine-mode'],
      ['localStorage', 'paperflow-server-url'],
      ['sessionStorage', 'paperflow-api-key'],
    ]) storageRemove(store, key);
  }, []);
  const inputRef = useRef(null);
  const discardStationeryDraft = () => { stationeryDraft?.forEach(page => URL.revokeObjectURL(page.previewUrl)); setStationeryDraft(null); };
  const selectTool = tool => { if (busy) return; discardStationeryDraft(); setActiveTool(tool); setFile(null); setBatchFiles([]); setResult(null); setError(''); setOcrText(''); setProgress(0); setToolMenuOpen(false); };
  const acceptFiles = incoming => {
    const chosen = Array.from(incoming || []).filter(Boolean);
    if (!chosen.length) return;
    const selected = activeTool.id === 'image-pdf' ? chosen : chosen.slice(0, 1);
    const limitMb = engineMode === 'server' ? (serverCapabilities?.max_upload_mb || 10) : 80;
    const maxImageFiles = engineMode === 'server' ? (serverCapabilities?.max_image_files || 5) : 5;
    if (selected.length > maxImageFiles) { setError(`Select no more than ${maxImageFiles} scanned images per PDF.`); setFile(null); setBatchFiles([]); return; }
    if (selected.reduce((sum, item) => sum + item.size, 0) > limitMb * 1024 * 1024) { setError(`Selected files exceed this engine's combined ${limitMb} MB upload limit.`); setFile(null); setBatchFiles([]); return; }
    discardStationeryDraft(); setError(''); setResult(null); setOcrText(''); setFile(selected[0]); setBatchFiles(selected);
  };
  const onDrop = e => { e.preventDefault(); setDragging(false); acceptFiles(e.dataTransfer.files); };
  const clearCurrent = () => { discardStationeryDraft(); setFile(null); setBatchFiles([]); setResult(null); setError(''); setOcrText(''); setProgress(0); setToolMenuOpen(false); };
  const engineBase = serverUrl.trim().replace(/\/+$/, '');
  const saveEngineSettings = mode => {
    if (mode === 'server' && !selfHostedBuild) {
      try {
        const parsed = new URL(engineBase);
        if (!['http:', 'https:'].includes(parsed.protocol)) throw new Error();
      } catch { setServerMessage('Enter a valid self-hosted server URL (http:// or https://).'); return; }
    }
    setEngineMode(mode); setServerMessage(''); setServerPanel(false);
  };
  const testEngine = async () => {
    if (!engineBase) { setServerStatus('offline'); setServerMessage('Enter your self-hosted server URL first.'); return; }
    setServerStatus('checking'); setServerMessage('');
    try {
      const controller = new AbortController(); const timer = setTimeout(() => controller.abort(), 12_000);
      let healthResponse; let capabilitiesResponse;
      try {
        [healthResponse, capabilitiesResponse] = await Promise.all([
          fetch(`${engineBase}/api/health`, { signal: controller.signal }),
          fetch(`${engineBase}/api/capabilities`, { signal: controller.signal }),
        ]);
      } finally { clearTimeout(timer); }
      if (!healthResponse.ok || !capabilitiesResponse.ok) throw new Error(`Server returned HTTP ${healthResponse.status}/${capabilitiesResponse.status}.`);
      const [health, capabilities] = await Promise.all([healthResponse.json(), capabilitiesResponse.json()]);
      setServerCapabilities(capabilities);
      setServerStatus(health.ok ? 'online' : 'degraded');
      if (!health.ok) setServerMessage(`Server is reachable, but required engines are missing: ${Object.entries(health.engines || {}).filter(([, ok]) => !ok).map(([name]) => name).join(', ') || 'check server health'}${health.ocr_languages?.length ? '' : '; no OCR languages are installed'}.`);
    } catch (error) {
      setServerStatus('offline');
      setServerMessage(error?.name === 'AbortError' ? 'Connection timed out after 12 seconds.' : error instanceof TypeError ? 'Could not reach the server. Verify the URL, that the server is online, and its CORS settings.' : error?.message || 'Could not reach the server. Check its URL and CORS settings.');
    }
  };
  const run = useCallback(async () => {
    if (!file || busy) return;
    setBusy(true); setError(''); setResult(null); setProgress(0);
    const progressCb = n => setProgress(Math.max(0, Math.min(100, n)));
    try {
      let output;
      if (activeTool.id === 'stationery-template') {
        const pages = await prepareStationeryDraft(file, {
          pdfDocument, getOcrWorker, imageDpi,
          onProgress: progressCb,
        });
        const reviewPages = pages.map(page => ({
          ...page,
          previewUrl: URL.createObjectURL(page.sourceImage),
          removeLineIndexes: new Set(page.lines.filter(line => line.suggestedRemove).map(line => line.lineIndex)),
        }));
        setStationeryDraft(reviewPages);
        setResult({ stationeryReview: true, label: 'Review the suggested text cleanup before creating your template' });
        progressCb(100);
        return;
      }
      if (engineMode === 'server' && activeTool.id === 'pdf-visual-docx') {
        try {
          output = await convertOnSelfHostedServer({ file, files: batchFiles, tool: activeTool, baseUrl: engineBase, apiKey, onProgress: progressCb, setOcrText });
        } catch (serverError) {
          // If the server is unreachable or times out, build the same artwork-preserving DOCX in-browser.
          // Do not hide HTTP/conversion errors such as unsupported files or server page limits.
          if (!canRunVisualLocally(serverError)) throw serverError;
          console.warn('Visual DOCX server connection failed; creating a supported input locally in this browser.', serverError);
          const visualPdf = await visualPdfFromInput(file);
          const blob = await makePositionedPdfDocx(visualPdf, progressCb, { pdfDocument, getOcrWorker });
          output = { blob, name: outputName(file.name, 'docx'), label: 'Created locally in this browser after the conversion server could not be reached' };
        }
      } else if (engineMode === 'server') {
        output = await convertOnSelfHostedServer({ file, files: batchFiles, tool: activeTool, baseUrl: engineBase, apiKey, onProgress: progressCb, setOcrText });
      } else {
      switch (activeTool.id) {
        case 'image-pdf': {
          output = { blob: await imageAsPdf(batchFiles), name: outputName(file.name, 'pdf'), label: batchFiles.length > 1 ? `PDF created from ${batchFiles.length} scanned images` : 'PDF created' }; break;
        }
        case 'word-pdf': {
          if (!file.name.toLowerCase().endsWith('.docx')) throw new Error('Please choose a .docx file. Legacy .doc files are not supported in browser mode.');
          const mammoth = await import('mammoth/mammoth.browser');
          const parsed = await mammoth.default.extractRawText({ arrayBuffer: await file.arrayBuffer() });
          output = { blob: await makePdf(parsed.value), name: outputName(file.name, 'pdf'), label: 'PDF created' }; break;
        }
        case 'text-pdf': {
          output = { blob: await makePdf(await file.text()), name: outputName(file.name, 'pdf'), label: 'PDF created' }; break;
        }
        case 'pdf-image': {
          const items = await renderPdfJpg(file, progressCb);
          if (items.length === 1) output = { ...items[0], label: 'JPG image created' };
          else output = { items, label: `${items.length} JPG pages ready` };
          break;
        }
        case 'pdf-png': {
          const items = await renderPdfPng(file, progressCb);
          if (items.length === 1) output = { ...items[0], label: 'Lossless PNG page created (200 DPI)' };
          else output = { items, label: `${items.length} lossless PNG pages ready (200 DPI)` };
          break;
        }
        case 'pdf-visual-docx': {
          const visualPdf = await visualPdfFromInput(file);
          const blob = await makePositionedPdfDocx(visualPdf, progressCb, { pdfDocument, getOcrWorker });
          output = { blob, name: outputName(file.name, 'docx'), label: 'Visual Word copy created with positioned editable OCR text over the page artwork (review OCR)' };
          break;
        }
        case 'pdf-text': {
          const extracted = await extractPdfText(file, progressCb, { ocrScannedPages: true });
          const text = extracted.text || '';
          const actualText = text.split('\n').filter(line => !/^Page \d+$/.test(line.trim())).join('').trim();
          if (!actualText) throw new Error('No text could be extracted from this PDF. Try a clearer scan or use a searchable PDF first.');
          output = { blob: await makeDocx(text), name: outputName(file.name, 'docx'), label: extracted.usedOcr ? 'Editable Word text created with local OCR; layout may differ from the scan' : 'Editable Word file created' }; break;
        }
        case 'ocr-image': {
          const worker = await getOcrWorker(m => { if (m.status === 'recognizing text') progressCb(Math.round(m.progress * 100)); });
          try { const data = await recognizeImage(file, worker, progressCb); setOcrText(data.text || ''); output = { text: data.text || '', label: 'Text recognized' }; }
          finally { await worker.terminate(); }
          break;
        }
        case 'ocr-pdf': {
          const { PDFDocument, StandardFonts, rgb } = await import('pdf-lib');
          const src = await pdfDocument(file); const docBytes = await file.arrayBuffer(); const edited = await PDFDocument.load(docBytes);
          const font = await edited.embedFont(StandardFonts.Helvetica); const worker = await getOcrWorker(m => { if (m.status === 'recognizing text') progressCb(Math.round(m.progress * 100)); });
          let allText = '';
          try {
            for (let i = 1; i <= src.numPages; i++) {
              const original = await src.getPage(i); const view = original.getViewport({ scale: 1.7 });
              const canvas = document.createElement('canvas'); canvas.width = view.width; canvas.height = view.height;
              await original.render({ canvasContext: canvas.getContext('2d'), viewport: view }).promise;
              const { data } = await worker.recognize(canvas, {}, { text: true, blocks: true }); allText += `Page ${i}\n${data.text || ''}\n\n`;
              const target = edited.getPage(i - 1); const { width, height } = target.getSize();
              for (const word of flattenOcrWords(data)) {
                if (!word.text?.trim()) continue;
                const bounds = word.bbox; const x = bounds.x0 / canvas.width * width;
                const y = height - bounds.y1 / canvas.height * height;
                const size = Math.max(3, (bounds.y1 - bounds.y0) / canvas.height * height * .88);
                try { target.drawText(sanitizePdfText(word.text), { x, y, size, font, color: rgb(0, 0, 0), opacity: 0 }); } catch { /* Skip words the standard PDF font cannot encode. */ }
              }
              progressCb(Math.round(i / src.numPages * 100));
            }
          } finally { await worker.terminate(); }
          setOcrText(allText.trim());
          output = { blob: new Blob([await edited.save()], { type: 'application/pdf' }), name: outputName(file.name, 'searchable.pdf'), label: 'Searchable PDF created', extracted: allText.trim() };
          break;
        }
        default: throw new Error('This conversion is not available.');
      }
      }
      setProgress(100); setResult(output);
    } catch (err) {
      console.error(err); setError(err?.message || 'Something went wrong while processing this file.');
    } finally { setBusy(false); }
  }, [file, batchFiles, busy, activeTool, engineMode, engineBase, apiKey]);
  const toggleStationeryLine = (pageIndex, lineIndex, shouldRemove) => {
    setStationeryDraft(current => current?.map((page, index) => {
      if (index !== pageIndex) return page;
      const removeLineIndexes = new Set(page.removeLineIndexes);
      shouldRemove ? removeLineIndexes.add(lineIndex) : removeLineIndexes.delete(lineIndex);
      return { ...page, removeLineIndexes };
    }) || null);
  };
  const createStationery = async () => {
    if (!stationeryDraft?.length || busy) return;
    setBusy(true); setError(''); setProgress(0);
    try {
      const outputPages = [];
      for (const [index, page] of stationeryDraft.entries()) {
        const cleanedImage = await cleanStationeryPage(page, page.removeLineIndexes, cleanOcrGlyphs);
        outputPages.push({ ...page, cleanedImage });
        setProgress(Math.round((index + 1) / stationeryDraft.length * 75));
      }
      const blob = await makeStationeryDocx(outputPages);
      discardStationeryDraft();
      setResult({ blob, name: outputName(file.name, 'stationery.docx'), label: 'Reusable Word stationery template created' });
      setProgress(100);
    } catch (err) {
      setError(err?.message || 'Could not create the stationery template.');
    } finally { setBusy(false); }
  };
  const exportText = async type => {
    const text = ocrText;
    try {
      if (type === 'txt') downloadBlob(new Blob([text], { type: 'text/plain;charset=utf-8' }), outputName(file?.name || 'recognized', 'txt'));
      else if (type === 'docx') downloadBlob(await makeDocx(text), outputName(file?.name || 'recognized', 'docx'));
      else downloadBlob(await makePdf(text), outputName(file?.name || 'recognized', 'pdf'));
      clearCurrent();
    } catch (err) { setError(`Could not export the edited text: ${err?.message || 'unknown error'}`); }
  };
  const canRun = file && !busy;

  return <div className="app-shell">
    <aside className="sidebar">
      <a className="brand" href="#top" aria-label="Paperflow home"><span className="brand-mark"><Files size={19} strokeWidth={2.4}/></span><span>paperflow<span className="brand-period">.</span></span></a>
      <div className="sidebar-scroll">
        <div className="side-label">WORKSPACE</div>
        <button className="nav-item selected" onClick={() => document.getElementById('tools')?.scrollIntoView({ behavior: 'smooth' })}><Zap size={17}/><span>All tools</span><span className="nav-count">{ALL_TOOLS.length}</span></button>
        <div className="side-label tools-label">TOOLS</div>
        {TOOL_GROUPS.map(group => <section className="side-group" key={group.title}><div className="side-group-title">{group.title}</div>{group.tools.map(tool => <button key={tool.id} className={`nav-item ${activeTool.id === tool.id ? 'nav-active' : ''}`} disabled={busy} onClick={() => selectTool(tool)}><tool.icon size={16}/><span>{tool.label}</span></button>)}</section>)}
      </div>
      <div className="sidebar-bottom"><div className="privacy-card"><span className="privacy-icon"><LockKeyhole size={16}/></span><div><strong>{engineMode === 'server' && activeTool.id !== 'stationery-template' ? 'Your server, your rules' : 'Your files stay yours'}</strong><small>{engineMode === 'server' && activeTool.id !== 'stationery-template' ? 'Temporary server processing; job files are removed after delivery.' : 'Processed on this device. Never uploaded.'}</small></div><Check size={14} className="privacy-check"/></div><button className="help-link" onClick={() => document.getElementById('privacy-note')?.scrollIntoView({ behavior: 'smooth' })}><CircleHelp size={16}/> Help & privacy</button><div className="side-footer">PAPERFLOW STUDIO <span>·</span> FREE</div></div>
    </aside>
    <main className="main" id="top">
      <header className="topbar"><div className="crumb"><span>Workspace</span><span className="crumb-slash">/</span><strong>{activeTool.label}</strong></div><div className="top-actions"><span className="secure-pill"><ShieldCheck size={14}/> {activeTool.id === 'stationery-template' ? 'Local in browser' : engineMode === 'server' ? 'Your conversion server' : 'Local in browser'}</span><button className={`engine-trigger ${engineMode === 'server' ? 'engine-on' : ''}`} onClick={() => setServerPanel(open => !open)}><Server size={14}/><span>Engine</span><ChevronDown size={13}/></button><span className="avatar" title="Paperflow workspace" aria-label="Paperflow workspace">P</span>{serverPanel && <div className="engine-panel"><div className="engine-panel-heading"><span className="engine-panel-icon"><Server size={17}/></span><div><strong>Choose your engine</strong><small>Your own server. No conversion API provider.</small></div><button className="engine-close" onClick={() => setServerPanel(false)} aria-label="Close engine settings"><X size={16}/></button></div>{selfHostedBuild ? <small className="key-note">Using this Render service's own engines; no URL or API key is needed. Visual Word uses 300 DPI and is limited to 5 pages on Render Free.</small> : <><label>Self-hosted server URL<input value={serverUrl} onChange={e => { setServerUrl(e.target.value); setServerMessage(''); setServerStatus('unknown'); setServerCapabilities(null); }} placeholder="https://your-server.example (no /api)" spellCheck="false"/></label><label>Server API key <span className="optional-label">optional</span><input type="password" value={apiKey} onChange={e => setApiKey(e.target.value)} placeholder="Only if configured on your server" autoComplete="off"/></label><small className="key-note">The key stays only in this page's memory and is cleared when you refresh or close it.</small></>}<div className={`engine-health ${serverStatus}`}><span/>{serverStatus === 'online' ? 'Self-hosted engines are ready' : serverStatus === 'degraded' ? 'Server responded; some engines are missing' : serverStatus === 'checking' ? 'Checking your server…' : serverStatus === 'offline' ? 'Could not reach this server' : 'Test the connection before switching'}</div>{serverMessage && <div className="engine-message" role="status">{serverMessage}</div>}<div className="engine-panel-actions"><button className="engine-secondary" onClick={testEngine} disabled={serverStatus === 'checking'}>Test connection</button><button className="engine-secondary" onClick={() => saveEngineSettings('browser')}>Use browser</button><button className="engine-save" onClick={() => saveEngineSettings('server')}>Use my server</button></div></div>}</div></header>
      <div className="page-content">
        <section className="welcome"><div><div className="eyebrow"><Sparkles size={14}/> DOCUMENT WORKSPACE</div><h1>Make your files <span>work for you.</span></h1><p>{engineMode === 'server' ? 'Your files are processed by your own self-hosted conversion engines.' : 'Convert, recognize, and organize documents—all right here in your browser.'}</p></div><div className="welcome-art" aria-hidden="true"><div className="art-circle"></div><div className="art-paper"><span className="art-line long"></span><span className="art-line"></span><span className="art-line short"></span><span className="art-stamp"><ScanText size={19}/></span></div><div className="art-spark spark-one">✳</div><div className="art-spark spark-two">✦</div></div></section>
        <section className="workspace-grid">
          <div className="panel convert-panel">
            <div className="panel-heading"><div><span className={`heading-icon ${activeTool.tone}`}><activeTool.icon size={19}/></span><div><h2>{activeTool.label}</h2><p>{activeTool.id === 'word-pdf' && engineMode === 'server' ? 'Rendered by your self-hosted LibreOffice engine; fonts/layout can differ from Microsoft Office.' : activeTool.id === 'word-pdf' ? toolDescriptions[activeTool.id] : activeTool.id === 'pdf-text' && engineMode === 'server' ? 'Reconstruct PDF layout into DOCX with your self-hosted PDF converter.' : toolDescriptions[activeTool.id]}</p></div></div><button className="more-btn" title="More options" aria-label="More conversion options" aria-expanded={toolMenuOpen} onClick={() => setToolMenuOpen(open => !open)}><MoreHorizontal size={20}/></button>{toolMenuOpen && <div className="tool-options-menu" role="menu"><button role="menuitem" disabled={!file || busy} onClick={clearCurrent}>Clear selected file</button><button role="menuitem" onClick={() => { setServerPanel(true); setToolMenuOpen(false); }}>Engine settings</button><button role="menuitem" onClick={() => { document.getElementById('privacy-note')?.scrollIntoView({ behavior: 'smooth' }); setToolMenuOpen(false); }}>Help & privacy</button></div>}</div>
            {activeTool.id === 'stationery-template' && <div className="engine-mode-hint">This tool runs locally. OCR suggests printed body lines to remove; review the highlighted boxes before export. Unchecked handwriting, stamps, seals, logos, watermarks, and other artwork are left in the scanned background.</div>}
            {activeTool.id === 'pdf-visual-docx' && engineMode !== 'server' && <div className="engine-mode-hint">PDFs, supported images, TXT, and MD can run locally with bundled English OCR. DOC/DOCX, spreadsheets, presentations, and other Office files need the self-hosted engine to render their original page setup. Text recognition may need correction.</div>}
            {!file ? <div className={`dropzone ${dragging ? 'drag-over' : ''}`} onDragOver={e => { e.preventDefault(); setDragging(true); }} onDragLeave={() => setDragging(false)} onDrop={onDrop} onClick={() => inputRef.current?.click()} role="button" tabIndex={0} onKeyDown={e => e.key === 'Enter' && inputRef.current?.click()}>
              <input ref={inputRef} type="file" accept={activeTool.id === 'word-pdf' && engineMode === 'browser' ? '.docx' : activeTool.id === 'pdf-visual-docx' && engineMode === 'browser' ? '.pdf,.png,.jpg,.jpeg,.webp,.tif,.tiff,.bmp,.txt,.md' : activeTool.accepts} multiple={activeTool.id === 'image-pdf'} hidden onChange={e => { acceptFiles(e.target.files); e.target.value = ''; }}/><div className="upload-orbit"><Upload size={22}/><span className="orbit-plus">+</span></div><h3>Drop your file here</h3><p>or <button className="browse-link" onClick={e => { e.stopPropagation(); inputRef.current?.click(); }}>browse files</button> from your device</p><span className="file-limit">{activeTool.id === 'word-pdf' && engineMode === 'browser' ? 'DOCX only in browser mode' : activeTool.id === 'pdf-visual-docx' && engineMode === 'browser' ? 'PDF, images, TXT, MD · Office files need server' : activeTool.formats} <i>·</i> UP TO {engineMode === 'server' ? (serverCapabilities?.max_upload_mb || 10) : 80} MB{activeTool.id === 'image-pdf' ? ` · MAX ${engineMode === 'server' ? (serverCapabilities?.max_image_files || 5) : 5} SCANNED IMAGES` : ''}</span>
            </div> : <div className="file-card"><div className={`file-type ${file.type === 'application/pdf' ? 'type-pdf' : file.type.startsWith('image/') ? 'type-image' : 'type-doc'}`}>{file.type === 'application/pdf' ? <FileText size={20}/> : file.type.startsWith('image/') ? <Image size={20}/> : <FileText size={20}/>}</div><div className="file-details"><strong>{file.name}{batchFiles.length > 1 ? ` + ${batchFiles.length - 1} more` : ''}</strong><span>{prettySize(batchFiles.reduce((sum, item) => sum + item.size, 0) || file.size)}{batchFiles.length > 1 ? ` · ${batchFiles.length} images` : ''} <i>·</i> Ready to process</span></div><button className="remove-file" disabled={busy} onClick={clearCurrent} aria-label="Remove file"><X size={17}/></button></div>}
            {error && <div className="error-message"><X size={15}/>{error}</div>}
            {busy && <div className="progress-block"><div className="progress-meta"><span>{activeTool.id.startsWith('ocr') ? 'Recognizing page content…' : 'Working on your file…'}</span><span>{progress}%</span></div><div className="progress-track"><span style={{ width: `${progress}%` }}/></div><small>{engineMode === 'server' ? 'The file is being sent to your configured server over this connection.' : 'Keep this tab open while processing runs locally.'}</small></div>}
            {result && !result.stationeryReview && <div className="result-card"><div className="success-badge"><BadgeCheck size={18}/></div><div className="result-copy"><strong>{result.label}</strong><span>{result.name || 'Your text is ready to edit'}</span></div>{result.blob && <button className="download-button" onClick={() => { downloadBlob(result.blob, result.name); clearCurrent(); }}><ArrowDownToLine size={16}/> Download</button>}</div>}
            {stationeryDraft && result?.stationeryReview && <div className="stationery-review">
              <div className="stationery-review-heading"><strong>Review detected text before cleanup</strong><span>Checked lines are removed; uncheck any text belonging to a stamp, signature, logo, or watermark that you want to keep.</span></div>
              {stationeryDraft.map((page, pageIndex) => <div className="stationery-page-review" key={page.number}>
                <div className="stationery-preview-stage">
                  <div className="stationery-preview-art" style={{ width: `min(100%, ${Math.round(page.width / page.height * 580)}px)` }}>
                    <img src={page.previewUrl} alt={`Scanned stationery page ${page.number}`}/>
                    {page.lines.filter(line => page.removeLineIndexes.has(line.lineIndex)).map(line => <i key={line.lineIndex} className="stationery-remove-box" style={{ left: `${line.left / page.width * 100}%`, top: `${line.top / page.height * 100}%`, width: `${(line.right - line.left) / page.width * 100}%`, height: `${(line.bottom - line.top) / page.height * 100}%` }}/>) }
                  </div>
                </div>
                <div className="stationery-line-list"><strong>Page {page.number} · {page.lines.length} recognized lines</strong>
                  {page.lines.length ? page.lines.map(line => <label key={line.lineIndex} title="Uncheck to keep this printed line in the stationery">
                    <input type="checkbox" checked={page.removeLineIndexes.has(line.lineIndex)} onChange={event => toggleStationeryLine(pageIndex, line.lineIndex, event.target.checked)}/>
                    <span>{line.text}</span>
                  </label>) : <small>No text was detected. This page will be kept as scanned artwork.</small>}
                </div>
              </div>)}
              <div className="stationery-review-actions"><button className="engine-secondary" disabled={busy} onClick={clearCurrent}>Cancel</button><button className="primary-button" disabled={busy} onClick={createStationery}>{busy ? <><span className="button-spinner"/> Preparing</> : <>Create Word template <ArrowRight size={16}/></>}</button></div>
            </div>}
            {result?.items?.length > 0 && <div className="pages-list">{result.items.map(item => <div className="page-output" key={item.name}><Image size={16}/><span>{item.name}</span><button onClick={() => { downloadBlob(item.blob, item.name); const remaining = result.items.filter(output => output.name !== item.name); if (remaining.length) setResult({ ...result, items: remaining, label: `${remaining.length} page${remaining.length === 1 ? '' : 's'} remaining to download` }); else clearCurrent(); }} aria-label={`Download ${item.name}`}><ArrowDownToLine size={15}/></button></div>)}</div>}
            <div className="convert-footer"><div className="local-note"><LockKeyhole size={14}/><span>{engineMode === 'server' && activeTool.id !== 'stationery-template' ? 'Your self-hosted engine' : '100% local processing'}</span></div><button className="primary-button" disabled={!canRun} onClick={run}>{busy ? <><span className="button-spinner"/> Processing</> : <>{activeTool.id === 'stationery-template' ? 'Review stationery' : activeTool.id.startsWith('ocr') ? 'Recognize text' : 'Convert file'} <ArrowRight size={16}/></>}</button></div>
            {(activeTool.id.startsWith('ocr') && (result || ocrText)) && <div className="text-editor"><div className="editor-heading"><div><strong>Recognized text</strong><span>Edit the text below, then export a copy.</span></div><span className="edit-tag">EDITABLE</span></div><textarea value={ocrText} onChange={e => setOcrText(e.target.value)} placeholder="Recognized text will appear here…" aria-label="Recognized editable text"/><div className="export-row"><span>Export text as</span><button onClick={() => exportText('txt')}>.TXT</button><button onClick={() => exportText('docx')}>.DOCX</button><button onClick={() => exportText('pdf')}>.PDF</button></div></div>}
          </div>
          <aside className="right-column"><div className="insight-card"><div className="insight-top"><span className="insight-icon"><ScanText size={18}/></span><span className="recommend-label">GOOD TO KNOW</span></div><h3>Scanned document?</h3><p>A scan is a picture of text. Use OCR to recognize its words, make it searchable, and export editable text.</p><button className="text-action" disabled={busy} onClick={() => selectTool(ALL_TOOLS.find(t => t.id === 'ocr-pdf'))}>Try PDF OCR <ArrowRight size={15}/></button><div className="insight-decoration">Aa</div></div><div className="how-card"><div className="how-title"><span className="how-icon"><ShieldCheck size={16}/></span><strong>{engineMode === 'server' && activeTool.id !== 'stationery-template' ? 'Self-hosted processing' : 'Private by default'}</strong></div><p>{engineMode === 'server' && activeTool.id !== 'stationery-template' ? 'The file is processed in a temporary server job folder, which Paperflow removes after the response is sent.' : 'Your documents never leave this browser. Files are processed locally and are not saved to a server.'}</p><div className="how-foot"><CloudOff size={14}/>{engineMode === 'server' && activeTool.id !== 'stationery-template' ? 'NO THIRD-PARTY CONVERSION API' : 'DOCUMENT NEVER UPLOADED'}</div></div><div className="tip-card"><div className="tip-icon"><Zap size={15}/></div><div><strong>Quick tip</strong><p>For clearer OCR, upload a sharp scan with straight, well-lit pages.</p></div></div></aside>
        </section>
        <section className="tools-section" id="tools"><div className="section-heading"><div><span className="eyebrow">DISCOVER YOUR TOOLS</span><h2>Explore all tools</h2></div><span className="tools-caption">{ALL_TOOLS.length} browser-based tools</span></div><div className="tool-groups">{TOOL_GROUPS.map(group => <div className="tool-group" key={group.title}><h3>{group.title}</h3><div className="tool-cards">{group.tools.map(tool => <button className={`tool-card ${activeTool.id === tool.id ? 'tool-selected' : ''}`} key={tool.id} disabled={busy} onClick={() => selectTool(tool)}><span className={iconClass(tool.tone)}><tool.icon size={18}/></span><strong>{tool.label}</strong><span className="card-arrow"><ArrowRight size={15}/></span>{tool.featured && <i className="feature-dot"/>}</button>)}</div></div>)}</div></section>
        <footer className="page-footer" id="privacy-note"><span>paperflow<span className="brand-period">.</span> <i>Simple tools. Thoughtful privacy.</i></span><span><LockKeyhole size={13}/>{engineMode === 'server' && activeTool.id !== 'stationery-template' ? 'Sent to your configured server only' : 'Your files stay on your device'}</span></footer>
      </div>
    </main>
  </div>;
}
