import { flattenOcrWordsWithLines } from './ocrWords.js';

const pixelsToPoints = pixels => pixels * 72 / 96;

export function groupStationeryLines(words, imageHeight) {
  const grouped = new Map();
  for (const word of words) {
    const lineIndex = word.lineIndex ?? `word-${grouped.size}`;
    const line = grouped.get(lineIndex) || { lineIndex, words: [], text: '', top: Infinity, bottom: 0, left: Infinity, right: 0 };
    line.words.push(word);
    line.top = Math.min(line.top, word.bbox.y0);
    line.bottom = Math.max(line.bottom, word.bbox.y1);
    line.left = Math.min(line.left, word.bbox.x0);
    line.right = Math.max(line.right, word.bbox.x1);
    grouped.set(lineIndex, line);
  }
  return [...grouped.values()].map(line => ({
    ...line,
    words: line.words.sort((a, b) => a.bbox.x0 - b.bbox.x0),
    text: line.words.map(word => word.text).join(' '),
    // Body text is the initial removal suggestion only. Users review these checks because OCR
    // cannot reliably distinguish typed copy from a stamp, seal, or handwriting in every scan.
    suggestedRemove: line.top >= imageHeight * 0.16 && line.bottom <= imageHeight * 0.94,
  })).sort((a, b) => a.top - b.top || a.left - b.left);
}

const renderImageFile = async (file, dpi) => {
  const bitmap = await createImageBitmap(file);
  const scale = Math.min(1, Math.sqrt(20_000_000 / (bitmap.width * bitmap.height)));
  const canvas = document.createElement('canvas');
  canvas.width = Math.max(1, Math.round(bitmap.width * scale));
  canvas.height = Math.max(1, Math.round(bitmap.height * scale));
  canvas.getContext('2d', { willReadFrequently: true }).drawImage(bitmap, 0, 0, canvas.width, canvas.height);
  bitmap.close();
  return { canvas, pageWidthPt: canvas.width * 72 / (dpi[0] * scale), pageHeightPt: canvas.height * 72 / (dpi[1] * scale) };
};

const canvasBlob = (canvas, type = 'image/png') => new Promise((resolve, reject) => {
  canvas.toBlob(blob => blob ? resolve(blob) : reject(new Error('Could not prepare the stationery image.')), type);
});

export async function prepareStationeryDraft(file, { pdfDocument, getOcrWorker, imageDpi = async () => [300, 300], onProgress = () => {} }) {
  const pages = [];
  const pdf = file.type === 'application/pdf' || file.name.toLowerCase().endsWith('.pdf') ? await pdfDocument(file) : null;
  if (pdf && pdf.numPages > 20) throw new Error('Stationery extraction is limited to 20 pages per file.');
  const dpi = pdf ? null : await imageDpi(file);
  let totalPixels = 0;
  let worker = null;
  try {
    worker = await getOcrWorker(message => {
      if (message.status === 'recognizing text') onProgress(Math.round(((pages.length + message.progress) / (pdf?.numPages || 1)) * 85));
    });
    const pageCount = pdf?.numPages || 1;
    for (let index = 0; index < pageCount; index++) {
      let canvas; let pageWidthPt; let pageHeightPt;
      if (pdf) {
        const page = await pdf.getPage(index + 1);
        const viewport = page.getViewport({ scale: 1 });
        const scale = Math.min(300 / 96, Math.sqrt(20_000_000 / (viewport.width * viewport.height)), Math.sqrt((60_000_000 - totalPixels) / (viewport.width * viewport.height)));
        if (!Number.isFinite(scale) || scale < 1) throw new Error('This file is too large to preserve at print quality. Try fewer pages or smaller scans.');
        canvas = document.createElement('canvas');
        const renderViewport = page.getViewport({ scale });
        totalPixels += Math.ceil(renderViewport.width) * Math.ceil(renderViewport.height);
        canvas.width = Math.ceil(renderViewport.width); canvas.height = Math.ceil(renderViewport.height);
        await page.render({ canvasContext: canvas.getContext('2d', { willReadFrequently: true }), viewport: renderViewport }).promise;
        pageWidthPt = pixelsToPoints(viewport.width);
        pageHeightPt = pixelsToPoints(viewport.height);
      } else {
        ({ canvas, pageWidthPt, pageHeightPt } = await renderImageFile(file, dpi));
      }
      const { data } = await worker.recognize(canvas, {}, { text: true, blocks: true });
      const words = flattenOcrWordsWithLines(data).filter(word => word.bbox && word.text?.trim() && (Number(word.confidence) || 0) >= 75);
      pages.push({
        number: index + 1,
        width: canvas.width,
        height: canvas.height,
        pageWidthPt,
        pageHeightPt,
        sourceImage: await canvasBlob(canvas),
        words,
        lines: groupStationeryLines(words, canvas.height),
      });
      canvas.width = 0; canvas.height = 0;
      onProgress(Math.round((index + 1) / pageCount * 85));
    }
  } finally {
    await worker?.terminate();
  }
  return pages;
}

export async function cleanStationeryPage(page, removeLineIndexes, cleanOcrGlyphs) {
  const bitmap = await createImageBitmap(page.sourceImage);
  const canvas = document.createElement('canvas');
  canvas.width = page.width; canvas.height = page.height;
  canvas.getContext('2d', { willReadFrequently: true }).drawImage(bitmap, 0, 0);
  bitmap.close();
  const eraseWords = page.words.filter(word => removeLineIndexes.has(word.lineIndex));
  cleanOcrGlyphs(canvas, eraseWords, { forceInclude: true });
  const cleaned = await canvasBlob(canvas);
  canvas.width = 0; canvas.height = 0;
  return cleaned;
}

export async function makeStationeryDocx(pages) {
  const { Document, ImageRun, Packer, Paragraph, SectionType, HorizontalPositionRelativeFrom,
    VerticalPositionRelativeFrom, TextWrappingType } = await import('docx');
  const sections = [];
  for (const [index, page] of pages.entries()) {
    const sizeScale = Math.min(1, 22 * 72 / Math.max(page.pageWidthPt, page.pageHeightPt));
    const pageWidthPt = page.pageWidthPt * sizeScale;
    const pageHeightPt = page.pageHeightPt * sizeScale;
    const imageBytes = new Uint8Array(await page.cleanedImage.arrayBuffer());
    const imageRun = new ImageRun({
      data: imageBytes, type: 'png',
      transformation: {
        width: pageWidthPt * 96 / 72,
        height: pageHeightPt * 96 / 72,
      },
      floating: {
        horizontalPosition: { relative: HorizontalPositionRelativeFrom.PAGE, offset: 0 },
        verticalPosition: { relative: VerticalPositionRelativeFrom.PAGE, offset: 0 },
        behindDocument: true, allowOverlap: true, zIndex: 0,
        wrap: { type: TextWrappingType.NONE }, margins: { left: 0, right: 0, top: 0, bottom: 0 },
      },
    });
    sections.push({
      properties: {
        ...(index ? { type: SectionType.NEXT_PAGE } : {}),
        page: {
          size: { width: Math.round(pageWidthPt * 20), height: Math.round(pageHeightPt * 20) },
          margin: { top: 0, bottom: 0, left: 0, right: 0, header: 0, footer: 0 },
        },
      },
      children: [new Paragraph({ children: [imageRun], spacing: { before: 0, after: 0 } })],
    });
  }
  return Packer.toBlob(new Document({ sections }));
}
