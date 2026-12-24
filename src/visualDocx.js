import { flattenOcrWordsWithLines } from './ocrWords.js';
import { enhanceLowContrastOcrPixels } from './ocrEnhance.js';
import { inpaintMaskedPage, loadOpenCv } from './ocrInpaint.js';

function median(values) {
  if (!values.length) return 255;
  values.sort((a, b) => a - b);
  return values[Math.floor(values.length / 2)];
}

function lowerInkQuantile(values) {
  if (!values.length) return 255;
  values.sort((a, b) => a - b);
  return values[Math.floor((values.length - 1) * 0.15)];
}

// PDF.js scale-one viewport dimensions are expressed in PDF user units (normally points),
// even though the canvas backing store is in physical pixels.

function correctNarrowWordBoxes(words) {
  const ordered = [...words].sort((a, b) => a.bbox.x0 - b.bbox.x0);
  if (ordered.length < 2) return ordered;
  const lineHeight = Math.max(1, median(ordered.map(word => word.bbox.y1 - word.bbox.y0)));
  const minimumGap = Math.max(10, lineHeight * 0.12);
  const gapThreshold = Math.max(18, lineHeight * 0.55);
  const corrected = [ordered[0]];
  for (const word of ordered.slice(1)) {
    const previous = corrected[corrected.length - 1];
    const gap = word.bbox.x0 - previous.bbox.x1;
    const expectedWidth = estimatedTextWidthEm(word.text.trim()) * lineHeight + lineHeight * 0.08;
    const observedWidth = word.bbox.x1 - word.bbox.x0;
    if (/\p{L}{3,}/u.test(word.text) && gap > gapThreshold && observedWidth < expectedWidth * 0.72) {
      const leftLimit = previous.bbox.x1 + minimumGap;
      const x0 = Math.max(leftLimit, word.bbox.x1 - expectedWidth);
      if (x0 < word.bbox.x0) word.bbox = { ...word.bbox, x0 };
    }
    corrected.push(word);
  }
  return corrected;
}

export function scoreOcrWordQuality(words) {
  let weightedConfidence = 0; let characterCount = 0;
  for (const word of words || []) {
    const value = String(word.text || '').replace(/[^\p{L}\p{N}]/gu, '');
    const confidence = Number(word.confidence);
    if (!value || !Number.isFinite(confidence) || confidence < 0 || confidence > 100) continue;
    weightedConfidence += confidence * value.length;
    characterCount += value.length;
  }
  return characterCount ? weightedConfidence / characterCount : 0;
}

export function fitPageToWordLimits(widthPt, heightPt) {
  const scale = Math.min(1, (22 * 72) / Math.max(widthPt, heightPt));
  return [widthPt * scale, heightPt * scale];
}

export function pdfViewportUnitsToPoints(pixels) {
  return pixels;
}

export function estimatedTextWidthEm(text) {
  let units = 0;
  for (const char of text) {
    if (/\s/u.test(char)) units += 0.30;
    else if (/[ilI.,:;!'|`¡¦]/u.test(char)) units += 0.30;
    else if (/[MW@%&]/u.test(char)) units += 0.82;
    else if (/\p{Lu}/u.test(char)) units += 0.66;
    else if (/\p{N}/u.test(char)) units += 0.56;
    else units += 0.54;
  }
  return Math.max(units, 1);
}

export function fitOcrLineFont(words, renderScale) {
  if (!words.length) return 8;
  const left = Math.min(...words.map(word => word.left));
  const top = Math.min(...words.map(word => word.top));
  const right = Math.max(...words.map(word => word.right));
  const bottom = Math.max(...words.map(word => word.bottom));
  const text = words.map(word => word.text).join(' ');
  const widthPt = pdfViewportUnitsToPoints((right - left) / renderScale);
  const heightPt = pdfViewportUnitsToPoints((bottom - top) / renderScale);
  // Tesseract word boxes bound visible glyphs, not a full em box; scaling that ink height
  // by 0.76 (as if it included leading) made ordinary body text roughly one size too small.
  return Math.max(0.5, Math.min(24, heightPt * 1.05, widthPt / estimatedTextWidthEm(text) * 1.0));
}

export function enforceMinimumOcrWordGaps(words, fittedWords, pageWidthPt) {
  const fitted = fittedWords.map(box => ({ ...box }));
  const order = words.map((word, index) => index).sort((a, b) => words[a].left - words[b].left);
  for (let position = 1; position < order.length; position++) {
    const previousIndex = order[position - 1];
    const currentIndex = order[position];
    const previousWord = words[previousIndex];
    const currentWord = words[currentIndex];
    if (!/[\p{L}\p{N}]/u.test(previousWord.text) || !/^[\p{L}\p{N}]/u.test(currentWord.text)) continue;
    const previous = fitted[previousIndex];
    const current = fitted[currentIndex];
    const advance = Math.min(estimatedTextWidthEm(previousWord.text) * previous.fontSize, Math.max(0, previous.width - 0.5));
    const minimumGap = Math.min(previous.fontSize, current.fontSize) * 0.3;
    const delta = Math.max(0, previous.x + advance + minimumGap - current.x);
    if (!delta) continue;
    const available = Math.max(0, Math.min(...order.slice(position).map(index => pageWidthPt - fitted[index].x - fitted[index].width)));
    const shift = Math.min(delta, available);
    for (const index of order.slice(position)) fitted[index].x += shift;
  }
  return fitted;
}

export function normalizeJustifiedLayout(boxes, fittedByBox, pageWidthPt, canvasWidth, canvasHeight) {
  const grouped = new Map();
  for (const box of boxes) {
    const line = grouped.get(box.lineIndex) || [];
    line.push(box);
    grouped.set(box.lineIndex, line);
  }
  const bodyLines = [...grouped].map(([lineIndex, words]) => {
    words.sort((a, b) => a.left - b.left);
    const left = Math.min(...words.map(word => fittedByBox.get(word)?.x ?? Infinity));
    const right = Math.max(...words.map(word => {
      const fitted = fittedByBox.get(word);
      return fitted ? fitted.x + fitted.width : -Infinity;
    }));
    const top = Math.min(...words.map(word => word.top));
    const bottom = Math.max(...words.map(word => word.bottom));
    const text = words.map(word => word.text).join(' ');
    const centeredTitle = top < canvasHeight * 0.5 && words.length <= 10
      && right - left < pageWidthPt * 0.65
      && Math.abs((left + right) / 2 - pageWidthPt / 2) < pageWidthPt * 0.1;
    return { lineIndex, words, left, right, top, bottom, text, centeredTitle };
  }).filter(line => !line.words.some(word => word.headerMetadata)
    && line.top >= canvasHeight * 0.22 && line.bottom <= canvasHeight * 0.85
    && line.words.length >= 2 && !(line.top > canvasHeight * 0.68 && line.words.length < 4)
    && !line.centeredTitle);
  const longBodyLines = bodyLines.filter(line => line.words.length >= 4);
  if (longBodyLines.length < 2) return;

  const quantile = (values, fraction) => {
    const sorted = [...values].sort((a, b) => a - b);
    return sorted[Math.min(sorted.length - 1, Math.ceil((sorted.length - 1) * fraction))];
  };
  const bodyLeft = median(longBodyLines.map(line => line.left));
  const bodyRight = quantile(longBodyLines.map(line => line.right), 0.9);
  const bodyWidth = bodyRight - bodyLeft;
  if (!Number.isFinite(bodyWidth) || bodyWidth <= pageWidthPt * 0.2) return;

  // Learn a small first-line indentation only when the document consistently uses one;
  // otherwise normalize paragraph starts to the source page's detected body margin.
  const linesByParagraph = new Map();
  bodyLines.forEach(line => {
    const paragraph = linesByParagraph.get(line.words[0].paragraphIndex) || [];
    paragraph.push(line);
    linesByParagraph.set(line.words[0].paragraphIndex, paragraph);
  });
  const observedIndents = [];
  for (const paragraph of linesByParagraph.values()) {
    paragraph.sort((a, b) => a.top - b.top);
    if (paragraph.length < 2) continue;
    const interiorLeft = median(paragraph.slice(1).map(line => line.left));
    const indent = paragraph[0].left - interiorLeft;
    if (indent > 2 && indent < pageWidthPt * 0.08) observedIndents.push(indent);
  }
  const firstLineIndent = observedIndents.length >= 2 ? median(observedIndents) : 0;

  for (const paragraph of linesByParagraph.values()) {
    paragraph.sort((a, b) => a.top - b.top);
    paragraph.forEach((line, linePosition) => {
      const targetLeft = bodyLeft + (linePosition === 0 ? firstLineIndent : 0);
      const sourceWidth = line.right - line.left;
      const isFullLine = line.words.length >= 4 && sourceWidth >= bodyWidth * 0.72;
      const fitted = line.words.map(word => fittedByBox.get(word));
      const naturalWidths = line.words.map((word, index) => {
        const fit = fitted[index];
        return Math.max(1, Math.min(fit.width, estimatedTextWidthEm(word.text) * fit.fontSize + 0.5));
      });
      const totalWordWidth = naturalWidths.reduce((sum, width) => sum + width, 0);
      const gap = line.words.length > 1 ? (bodyRight - targetLeft - totalWordWidth) / (line.words.length - 1) : -1;
      if (isFullLine && gap >= 0 && gap <= Math.max(...fitted.map(item => item.fontSize)) * 2.5) {
        let x = targetLeft;
        fitted.forEach((item, index) => {
          item.x = x;
          item.width = naturalWidths[index];
          x += naturalWidths[index] + gap;
        });
      } else {
        const shift = targetLeft - line.left;
        fitted.forEach(item => { item.x += shift; });
      }
    });
  }

  // Normalize inconsistent OCR row spacing without changing page artwork or font sizes.
  const verticalLines = bodyLines.map(line => {
    const fitted = line.words.map(word => fittedByBox.get(word));
    const baseline = median(fitted.map(item => item.y + item.fontSize * 0.82));
    return { ...line, baseline, fitted };
  }).sort((a, b) => a.baseline - b.baseline);
  const gaps = verticalLines.slice(1).map((line, index) => line.baseline - verticalLines[index].baseline).filter(gap => gap > 0);
  if (gaps.length) {
    const sortedGaps = [...gaps].sort((a, b) => a - b);
    const middleGap = sortedGaps.length % 2
      ? sortedGaps[Math.floor(sortedGaps.length / 2)]
      : (sortedGaps[sortedGaps.length / 2 - 1] + sortedGaps[sortedGaps.length / 2]) / 2;
    const regularGaps = sortedGaps.filter(gap => gap <= middleGap * 1.6);
    const lineSpacing = regularGaps.length % 2
      ? regularGaps[Math.floor(regularGaps.length / 2)]
      : regularGaps.length
        ? (regularGaps[regularGaps.length / 2 - 1] + regularGaps[regularGaps.length / 2]) / 2
        : middleGap;
    let previousBaseline = verticalLines[0].baseline;
    for (let index = 1; index < verticalLines.length; index++) {
      const line = verticalLines[index];
      const originalGap = line.baseline - verticalLines[index - 1].baseline;
      const desiredGap = lineSpacing * (originalGap > lineSpacing * 1.6 ? 1.45 : 1);
      const nextBaseline = previousBaseline + desiredGap;
      const shift = nextBaseline - line.baseline;
      line.fitted.forEach(item => { item.y += shift; });
      previousBaseline = nextBaseline;
    }
  }
}

export function fitParagraphFontCaps(lineFontCaps, paragraphByLine) {
  const sizesByParagraph = new Map();
  for (const [lineIndex, fontSize] of lineFontCaps) {
    const paragraphIndex = paragraphByLine.get(lineIndex) ?? `line-${lineIndex}`;
    const sizes = sizesByParagraph.get(paragraphIndex) || [];
    sizes.push(fontSize);
    sizesByParagraph.set(paragraphIndex, sizes);
  }
  const paragraphCaps = new Map([...sizesByParagraph].map(([paragraphIndex, sizes]) => [paragraphIndex, median(sizes)]));
  return new Map([...lineFontCaps].map(([lineIndex, fontSize]) => {
    const paragraphIndex = paragraphByLine.get(lineIndex) ?? `line-${lineIndex}`;
    return [lineIndex, Math.min(fontSize, paragraphCaps.get(paragraphIndex))];
  }));
}

export function fitOcrWordBox(box, renderScale, pageScale, pageWidthPt, pageHeightPt, lineFontSizeCap = null, baselineY = null, headerYOffsetPt = 0) {
  const x = Math.min(Math.max(0, pdfViewportUnitsToPoints(box.left / renderScale) * pageScale), Math.max(0, pageWidthPt - 1));
  let y = Math.min(Math.max(0, pdfViewportUnitsToPoints(box.top / renderScale) * pageScale), Math.max(0, pageHeightPt - 1));
  const sourceWidth = Math.max(1, pdfViewportUnitsToPoints((box.right - box.left) / renderScale));
  const sourceHeight = Math.max(1, pdfViewportUnitsToPoints((box.bottom - box.top) / renderScale));
  const fontLimit = lineFontSizeCap == null
    ? Math.min(sourceHeight * 0.76, sourceWidth / estimatedTextWidthEm(box.text) * 1.0)
    : lineFontSizeCap;
  const fontSize = Math.max(0.5, Math.min(Math.min(24, fontLimit) * pageScale, pageHeightPt / 1.4));
  if (Number.isFinite(baselineY)) {
    const baselinePt = pdfViewportUnitsToPoints(baselineY / renderScale) * pageScale;
    // Anchor every word on a Tesseract row to the same baseline rather than aligning
    // mixed-case words by their differing ink-box tops.
    y = Math.min(Math.max(0, baselinePt - fontSize * 0.82 - headerYOffsetPt), Math.max(0, pageHeightPt - 1));
  } else if (headerYOffsetPt) {
    y = Math.max(0, y - headerYOffsetPt);
  }
  const naturalTextWidth = estimatedTextWidthEm(box.text) * fontSize + 0.5 * pageScale;
  const width = Math.max(1, Math.min(pageWidthPt - x, Math.max(sourceWidth * pageScale, naturalTextWidth)));
  const height = Math.min(pageHeightPt, Math.max(sourceHeight * pageScale + 2 * pageScale, fontSize * 1.4));
  y = Math.min(y, Math.max(0, pageHeightPt - height));
  return { x, y, width, height, fontSize };
}

const DATE_LINE_RE = /(?:\b\d{1,2}[./-]\d{1,2}[./-]\d{2,4}\b|\b\d{4}[./-]\d{1,2}[./-]\d{1,2}\b|\b(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b.*\b\d{1,4}\b|\b\d{1,4}\b.*\b(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b)/i;
const HEADER_METADATA_RE = /\b(?:ref(?:erence)?|date)\b/i;

function hasChromaticInkInBox(pixels, width, height, box) {
  const left = Math.max(0, Math.floor(box.x0)); const top = Math.max(0, Math.floor(box.y0));
  const right = Math.min(width, Math.ceil(box.x1)); const bottom = Math.min(height, Math.ceil(box.y1));
  let colored = 0; let sampled = 0;
  for (let y = top; y < bottom; y++) for (let x = left; x < right; x++) {
    const i = (y * width + x) * 4;
    const max = Math.max(pixels[i], pixels[i + 1], pixels[i + 2]);
    const min = Math.min(pixels[i], pixels[i + 1], pixels[i + 2]);
    sampled++;
    if (max - min >= 34 && max - min > max * 0.16) colored++;
  }
  return sampled > 0 && colored >= 3 && colored / sampled >= 0.005;
}

function hasProtectedArtwork(pixels, width, height, box) {
  const x0 = Math.max(0, Math.floor(box.x0)); const y0 = Math.max(0, Math.floor(box.y0));
  const x1 = Math.min(width, Math.ceil(box.x1)); const y1 = Math.min(height, Math.ceil(box.y1));
  const left = Math.max(0, x0 - 6); const top = Math.max(0, y0 - 6);
  const right = Math.min(width, x1 + 6); const bottom = Math.min(height, y1 + 6);
  let colored = 0; let sampled = 0; let ringNeutral = 0; let darkRingNeutral = 0;
  for (let y = top; y < bottom; y++) for (let x = left; x < right; x++) {
    const i = (y * width + x) * 4;
    const max = Math.max(pixels[i], pixels[i + 1], pixels[i + 2]);
    const min = Math.min(pixels[i], pixels[i + 1], pixels[i + 2]);
    const chroma = max - min; sampled++;
    if (chroma >= 34 && chroma > max * 0.16) colored++;
    const inBoxOrInkFringe = x >= x0 - 1 && x < x1 + 1 && y >= y0 - 1 && y < y1 + 1;
    const gray = (pixels[i] + pixels[i + 1] + pixels[i + 2]) / 3;
    if (!inBoxOrInkFringe && chroma <= 28) {
      ringNeutral++;
      if (gray <= 100) darkRingNeutral++;
    }
  }
  // Paper grain and scan shadows create wide grayscale ranges around nearly every word.
  // Only a concentrated near-black ring signal is strong enough to indicate nearby pen ink.
  const darkInkNearby = darkRingNeutral >= Math.max(24, Math.ceil(ringNeutral * 0.015));
  return (sampled > 0 && colored >= 3 && colored / sampled >= 0.005) || darkInkNearby;
}

export function cleanOcrGlyphs(canvas, words, { cv } = {}) {
  const context = canvas.getContext('2d', { willReadFrequently: true });
  const { width, height } = canvas;
  const image = context.getImageData(0, 0, width, height);
  const original = new Uint8ClampedArray(image.data);
  const inpaintMask = cv ? new Uint8Array(width * height) : null;
  // Keep a lower-confidence OCR pool so clear short words between reliable body words
  // (for example, a short word in a centered heading) are not silently left as raster art.
  const candidates = words.filter(word => word.text?.trim() && (Number(word.confidence) || 0) >= 45 && word.bbox)
    .map(word => ({ ...word, bbox: { ...word.bbox } }));
  const rows = [];
  const rowsById = new Map();
  const inferredRows = [];
  for (const word of candidates) {
    const wordHeight = word.bbox.y1 - word.bbox.y0;
    let row;
    if (word.__visualLineId != null) {
      row = rowsById.get(word.__visualLineId);
      if (!row) {
        row = { words: [], lineId: word.__visualLineId, paragraphId: word.__visualParagraphId, baseline: word.__visualBaseline };
        rowsById.set(word.__visualLineId, row);
        rows.push(row);
      }
    } else {
      const center = (word.bbox.y0 + word.bbox.y1) / 2;
      row = inferredRows.find(item => Math.abs(item.center - center) <= Math.max(item.height, wordHeight) * 0.65);
      if (!row) {
        row = { center, height: wordHeight, words: [], paragraphId: word.__visualParagraphId };
        inferredRows.push(row);
        rows.push(row);
      }
    }
    row.words.push(word);
    if (row.lineId == null) {
      row.center = row.words.reduce((sum, item) => sum + (item.bbox.y0 + item.bbox.y1) / 2, 0) / row.words.length;
      row.height = Math.max(row.height || 0, wordHeight);
    }
  }
  const artworkProtectedWords = new Set();
  const preservedHeadingWords = new Set();
  const suppressedWords = new Set();
  rows.forEach(row => {
    const x0 = Math.min(...row.words.map(word => word.bbox.x0));
    const y0 = Math.min(...row.words.map(word => word.bbox.y0));
    const x1 = Math.max(...row.words.map(word => word.bbox.x1));
    const y1 = Math.max(...row.words.map(word => word.bbox.y1));
    const headingText = row.words.map(word => word.__visualText ?? word.text).join(' ').trim();
    const normalizedHeadingText = headingText.replace(/[^\p{L}\p{N}\s]/gu, ' ').replace(/\s+/g, ' ').trim();
    // This common salutation is usually styled (often underlined) as artwork. Keep the source
    // pixels rather than replacing a well-recognized heading with a generic OCR font.
    const conventionalLetterHeading = /^To Whom It May Concern$/.test(normalizedHeadingText);
    const looksLikeCenteredHeading = conventionalLetterHeading;
    if (looksLikeCenteredHeading) row.words.forEach(word => preservedHeadingWords.add(word));
    if (hasProtectedArtwork(original, width, height, { x0, y0, x1, y1 })) {
      row.words.forEach(word => artworkProtectedWords.add(word));
    }
  });
  rows.forEach(row => {
    const orderedWords = row.words.sort((a, b) => a.bbox.x0 - b.bbox.x0);
    const strongWords = orderedWords.filter(word => (Number(word.confidence) || 0) >= 75);
    const strongAlphaWords = strongWords.filter(word => /\p{L}/u.test(word.text));
    const lineTop = Math.min(...orderedWords.map(word => word.bbox.y0));
    const lineBottom = Math.max(...orderedWords.map(word => word.bbox.y1));
    const bodyLine = lineTop >= height * 0.16 && lineBottom <= height * 0.85;
    const contextualWords = new Set(orderedWords.filter((word, index) => {
      const confidence = Number(word.confidence) || 0;
      const token = word.text?.trim() || '';
      if (!bodyLine || confidence < 50 || confidence >= 75 || token.length > 3 || !/\p{L}/u.test(token)) return false;
      return strongAlphaWords.length >= 3
        && orderedWords.slice(0, index).some(previous => (Number(previous.confidence) || 0) >= 75 && previous.bbox.x1 <= word.bbox.x0)
        && orderedWords.slice(index + 1).some(next => (Number(next.confidence) || 0) >= 75 && next.bbox.x0 >= word.bbox.x1);
    }));
    row.words = correctNarrowWordBoxes(orderedWords.filter(word => (Number(word.confidence) || 0) >= 75 || contextualWords.has(word)));
    const words = row.words;
    if (!words.length) return;
    const alphaWordCount = words.filter(word => /\p{L}/u.test(word.text)).length;
    const first = words[0]; const nextText = words[1]?.text?.trim() || '';
    const firstWidth = first ? first.bbox.x1 - first.bbox.x0 : 0;
    const firstHeight = first ? Math.max(1, first.bbox.y1 - first.bbox.y0) : 1;
    const sentenceOpening = /^(?:This|The|A|An|These|Those|It|We|He|She|My|In|When|There|Our)$/u.test(nextText);
    if (words.length >= 3 && first.text?.trim() === '|' && sentenceOpening
        && firstWidth <= firstHeight * 0.5) {
      // A scan speck or faint rule is often misread as a standalone bar before a paragraph.
      // Do not turn it into a visible leading I when the next token begins a new sentence.
      suppressedWords.add(first);
      words.shift();
    } else if (words.length >= 3 && first.text?.trim() === '|' && /^[a-z]/u.test(nextText)
        && alphaWordCount >= 3 && firstWidth <= firstHeight * 0.5) {
      first.__visualText = 'I';
    }
    const text = words.map(word => word.__visualText ?? word.text).join(' ');
    row.isBold = text.length >= 6 && text.toUpperCase() === text && /\p{L}/u.test(text);
  });
  const dateWords = new Set(rows.filter(row => DATE_LINE_RE.test(row.words.map(word => word.__visualText ?? word.text).join(' '))).flatMap(row => row.words));
  const headerMetadataWords = new Set(rows.filter(row => {
    const top = Math.min(...row.words.map(word => word.bbox.y0));
    const text = row.words.map(word => word.__visualText ?? word.text).join(' ');
    return top <= height * 0.22 && HEADER_METADATA_RE.test(text);
  }).flatMap(row => row.words));
  const lineIndexByWord = new Map();
  const paragraphIndexByWord = new Map();
  const paragraphIndices = new Map();
  const baselineByWord = new Map();
  const boldByWord = new Map();
  rows.forEach((row, index) => {
    const paragraphId = row.paragraphId ?? `unidentified-line-${index}`;
    if (!paragraphIndices.has(paragraphId)) paragraphIndices.set(paragraphId, paragraphIndices.size);
    row.words.forEach(word => {
      lineIndexByWord.set(word, index);
      paragraphIndexByWord.set(word, paragraphIndices.get(paragraphId));
      boldByWord.set(word, row.isBold);
      const baseline = row.baseline;
      if (baseline && baseline.x1 !== baseline.x0) {
        const centerX = (word.bbox.x0 + word.bbox.x1) / 2;
        const ratio = Math.max(0, Math.min(1, (centerX - baseline.x0) / (baseline.x1 - baseline.x0)));
        baselineByWord.set(word, baseline.y0 + (baseline.y1 - baseline.y0) * ratio);
      }
    });
  });
  const headerRows = rows.filter(row => {
    const top = Math.min(...row.words.map(word => word.bbox.y0));
    const text = row.words.map(word => word.__visualText ?? word.text).join(' ');
    return top <= height * 0.22 && (HEADER_METADATA_RE.test(text) || DATE_LINE_RE.test(text));
  });
  if (headerRows.length > 1) {
    const centers = headerRows.map(row => median(row.words.map(word => (word.bbox.y0 + word.bbox.y1) / 2)));
    const heights = headerRows.flatMap(row => row.words.map(word => word.bbox.y1 - word.bbox.y0));
    if (Math.max(...centers) - Math.min(...centers) <= Math.max(24, median(heights) * 0.75)) {
      const headerBaselineSamples = headerRows.flatMap(row => row.words.map(word => baselineByWord.get(word) ?? word.bbox.y1));
      const sharedHeaderBaseline = median(headerBaselineSamples);
      headerRows.forEach(row => row.words.forEach(word => baselineByWord.set(word, sharedHeaderBaseline)));
    }
  }
  // Leave the header image intact except for accurately labeled date/reference words.
  // The lower signature/footer band and body-adjacent artwork remain source pixels.
  const accepted = candidates.filter(word => {
    if (suppressedWords.has(word) || preservedHeadingWords.has(word)) return false;
    const isHeaderMetadata = headerMetadataWords.has(word)
      || (dateWords.has(word) && word.bbox.y0 <= height * 0.22);
    if (isHeaderMetadata && word.bbox.y0 <= height * 0.22) {
      return !hasChromaticInkInBox(original, width, height, word.bbox);
    }
    return word.bbox.y0 >= height * 0.22 && word.bbox.y1 <= height * 0.85
      && !artworkProtectedWords.has(word);
  });
  const positioned = [];
  for (const word of accepted) {
    const { x0, y0, x1, y1 } = word.bbox;
    const left = Math.max(0, Math.floor(x0)); const top = Math.max(0, Math.floor(y0));
    const right = Math.min(width, Math.ceil(x1)); const bottom = Math.min(height, Math.ceil(y1));
    const headerMetadata = headerMetadataWords.has(word) || (dateWords.has(word) && y0 <= height * 0.22);
    if (right <= left || bottom <= top) continue;
    const border = [[], [], []]; const pad = 4;
    for (let y = Math.max(0, top - pad); y < Math.min(height, bottom + pad); y++) {
      for (let x = Math.max(0, left - pad); x < Math.min(width, right + pad); x++) {
        if (x >= left && x < right && y >= top && y < bottom) continue;
        const i = (y * width + x) * 4;
        if (original[i + 3] < 200) continue;
        for (let c = 0; c < 3; c++) border[c].push(original[i + c]);
      }
    }
    const background = border.map(median);
    const regionLeft = Math.max(0, left - 1); const regionTop = Math.max(0, top - 1);
    const regionRight = Math.min(width, right + 1); const regionBottom = Math.min(height, bottom + 1);
    const regionWidth = regionRight - regionLeft; const regionHeight = regionBottom - regionTop;
    const inkDeltas = [[], [], []];
    for (let y = regionTop; y < regionBottom; y++) for (let x = regionLeft; x < regionRight; x++) {
      const i = (y * width + x) * 4;
      if (original[i + 3] < 200) continue;
      const delta = [background[0] - original[i], background[1] - original[i + 1], background[2] - original[i + 2]];
      if (Math.max(...delta.map(Math.abs)) > 100) for (let c = 0; c < 3; c++) inkDeltas[c].push(delta[c]);
    }
    if (!inkDeltas[0].length) {
      let fallbackColor = '202020';
      if (inpaintMask && Math.max(...background) - Math.min(...background) <= 28) {
        const faintInk = [[], [], []];
        const faintPixels = [];
        for (let y = top; y < bottom; y++) for (let x = left; x < right; x++) {
          const offset = (y * width + x) * 4;
          const pixel = [original[offset], original[offset + 1], original[offset + 2]];
          const chroma = Math.max(...pixel) - Math.min(...pixel);
          const darkness = (background[0] + background[1] + background[2] - pixel[0] - pixel[1] - pixel[2]) / 3;
          if (chroma > 28 || darkness < 14) continue;
          faintPixels.push(y * width + x);
          pixel.forEach((value, channel) => faintInk[channel].push(value));
        }
        const boxArea = Math.max(1, (right - left) * (bottom - top));
        if (faintPixels.length >= 3 && faintPixels.length <= boxArea * 0.55) {
          faintPixels.forEach(pixel => { inpaintMask[pixel] = 255; });
          fallbackColor = faintInk.map(channel => Math.round(lowerInkQuantile(channel)).toString(16).padStart(2, '0')).join('').toUpperCase();
        }
      }
      positioned.push({ text: (word.__visualText ?? word.text).trim(), left, top, right, bottom, color: fallbackColor, lineIndex: lineIndexByWord.get(word) ?? positioned.length, paragraphIndex: paragraphIndexByWord.get(word) ?? positioned.length, baselineY: baselineByWord.get(word), headerMetadata, bold: boldByWord.get(word) ?? false });
      continue;
    }
    const inkVector = inkDeltas.map(median);
    const inkLength = Math.hypot(...inkVector);
    if (inkLength < 1) {
      positioned.push({ text: (word.__visualText ?? word.text).trim(), left, top, right, bottom, color: '202020', lineIndex: lineIndexByWord.get(word) ?? positioned.length, paragraphIndex: paragraphIndexByWord.get(word) ?? positioned.length, baselineY: baselineByWord.get(word), headerMetadata, bold: boldByWord.get(word) ?? false });
      continue;
    }
    const direction = inkVector.map(value => value / inkLength);
    const candidate = new Uint8Array(regionWidth * regionHeight); const visited = new Uint8Array(regionWidth * regionHeight); const queue = [];
    for (let y = regionTop; y < regionBottom; y++) for (let x = regionLeft; x < regionRight; x++) {
      const i = (y * width + x) * 4; const local = (y - regionTop) * regionWidth + x - regionLeft;
      if (original[i + 3] < 200) continue;
      const delta = [background[0] - original[i], background[1] - original[i + 1], background[2] - original[i + 2]];
      const contrast = Math.max(...delta.map(Math.abs));
      const projection = delta.reduce((sum, value, c) => sum + value * direction[c], 0);
      const perpendicular = Math.sqrt(delta.reduce((sum, value, c) => sum + (value - projection * direction[c]) ** 2, 0));
      // Include faint antialias fringes so the replacement text does not sit beside a ghost of the scan.
      // Keep chromatic artwork safe through the ink-direction test and connected-component seeding.
      const aligned = projection > 7 && perpendicular <= Math.max(18, projection * 0.55);
      if (contrast > 7 && aligned) candidate[local] = 1;
      if (contrast > 100 && aligned) { visited[local] = 1; queue.push(local); }
    }
    for (let head = 0; head < queue.length; head++) {
      const index = queue[head]; const x = index % regionWidth; const y = Math.floor(index / regionWidth);
      for (let dy = -1; dy <= 1; dy++) for (let dx = -1; dx <= 1; dx++) {
        const nx = x + dx; const ny = y + dy;
        if (nx < 0 || nx >= regionWidth || ny < 0 || ny >= regionHeight) continue;
        const next = ny * regionWidth + nx;
        if (!visited[next] && candidate[next]) { visited[next] = 1; queue.push(next); }
      }
    }
    // Pull in a limited low-contrast halo only inside the OCR glyph box. This catches
    // antialias remnants that form a visible shadow, without expanding into neighboring artwork.
    const strongGlyphs = new Uint8Array(visited);
    for (let y = top; y < bottom; y++) for (let x = left; x < right; x++) {
      const local = (y - regionTop) * regionWidth + x - regionLeft;
      if (strongGlyphs[local]) continue;
      let touchesGlyph = false;
      for (let dy = -3; dy <= 3 && !touchesGlyph; dy++) for (let dx = -3; dx <= 3; dx++) {
        if (Math.max(Math.abs(dx), Math.abs(dy)) > 3 || (!dx && !dy)) continue;
        const nx = x + dx - regionLeft; const ny = y + dy - regionTop;
        if (nx >= 0 && nx < regionWidth && ny >= 0 && ny < regionHeight && strongGlyphs[ny * regionWidth + nx]) { touchesGlyph = true; break; }
      }
      if (!touchesGlyph) continue;
      const i = (y * width + x) * 4;
      if (original[i + 3] < 200) continue;
      const pixelChroma = Math.max(original[i], original[i + 1], original[i + 2]) - Math.min(original[i], original[i + 1], original[i + 2]);
      const backgroundChroma = Math.max(...background) - Math.min(...background);
      if (pixelChroma > 28 || backgroundChroma > 28) continue;
      const delta = [background[0] - original[i], background[1] - original[i + 1], background[2] - original[i + 2]];
      const projection = delta.reduce((sum, value, c) => sum + value * direction[c], 0);
      const perpendicular = Math.sqrt(delta.reduce((sum, value, c) => sum + (value - projection * direction[c]) ** 2, 0));
      if (Math.abs(projection) > 2 && perpendicular <= Math.max(30, Math.abs(projection) * 0.8)) visited[local] = 1;
    }
    const ink = [[], [], []]; const strongInk = [[], [], []];
    for (let index = 0; index < visited.length; index++) if (visited[index]) {
      const x = regionLeft + index % regionWidth; const y = regionTop + Math.floor(index / regionWidth); const i = (y * width + x) * 4;
      const delta = [background[0] - original[i], background[1] - original[i + 1], background[2] - original[i + 2]];
      const projection = delta.reduce((sum, value, c) => sum + value * direction[c], 0);
      for (let c = 0; c < 3; c++) {
        ink[c].push(original[i + c]);
        if (projection > 18) strongInk[c].push(original[i + c]);
      }
      if (inpaintMask) {
        inpaintMask[y * width + x] = 255;
        continue;
      }
      const localBackground = [[], [], []];
      for (let dy = -4; dy <= 4; dy++) for (let dx = -4; dx <= 4; dx++) {
        const nx = x + dx - regionLeft; const ny = y + dy - regionTop;
        if (nx < 0 || nx >= regionWidth || ny < 0 || ny >= regionHeight) continue;
        const neighbor = ny * regionWidth + nx;
        if (visited[neighbor] || candidate[neighbor]) continue;
        const ni = ((regionTop + ny) * width + regionLeft + nx) * 4;
        if (original[ni + 3] < 200) continue;
        for (let c = 0; c < 3; c++) localBackground[c].push(original[ni + c]);
      }
      for (let c = 0; c < 3; c++) image.data[i + c] = localBackground[c].length ? median(localBackground[c]) : background[c];
    }
    // Use confidently darker OCR-core pixels for the replacement color. Including every
    // antialias/background fringe in the median made text on faded scans nearly invisible.
    const colorInk = strongInk[0].length ? strongInk : ink;
    const color = colorInk[0].length ? colorInk.map(channel => Math.round(lowerInkQuantile(channel)).toString(16).padStart(2, '0')).join('').toUpperCase() : '202020';
    positioned.push({ text: (word.__visualText ?? word.text).trim(), left, top, right, bottom, color: color || '202020', lineIndex: lineIndexByWord.get(word) ?? positioned.length, paragraphIndex: paragraphIndexByWord.get(word) ?? positioned.length, baselineY: baselineByWord.get(word), headerMetadata, bold: boldByWord.get(word) ?? false });
  }
  if (cv && inpaintMask.some(value => value > 0)) {
    image.data.set(inpaintMaskedPage(cv, width, height, original, inpaintMask, 3));
  }
  context.putImageData(image, 0, 0);
  return positioned;
}

// Inject rendering/OCR dependencies so the exact DOCX assembly can be integration-tested,
// while the browser supplies its local PDF.js renderer and bundled Tesseract worker.
export async function makePositionedPdfDocx(file, onProgress, {
  pdfDocument, getOcrWorker, createCanvas = () => document.createElement('canvas'),
  normalizeBodyLayout = false, returnPdf = false,
} = {}) {
  if (typeof pdfDocument !== 'function' || typeof getOcrWorker !== 'function') {
    throw new Error('The local PDF renderer or OCR worker is not available. Reload the app and try again.');
  }
  const { Document, ImageRun, Packer, Paragraph, SectionType, Textbox, TextRun,
    HorizontalPositionRelativeFrom, VerticalPositionRelativeFrom, TextWrappingType } = await import('docx');
  const pdfOutput = returnPdf ? await import('pdf-lib').then(({ PDFDocument }) => PDFDocument.create()) : null;
  const pdfFonts = returnPdf ? await import('pdf-lib').then(async ({ StandardFonts, rgb }) => ({
    regular: await pdfOutput.embedFont(StandardFonts.Helvetica),
    bold: await pdfOutput.embedFont(StandardFonts.HelveticaBold), rgb,
  })) : null;
  const pdf = await pdfDocument(file);
  if (pdf.numPages > 20) throw new Error('Visual Word export is limited to 20 pages in browser mode. Use a shorter PDF.');
  // Always clean the source glyph pixels before placing editable OCR text; otherwise the
  // visual (non-normalized) export can retain gray glyph halos under its replacement text.
  const cv = await loadOpenCv();
  const sections = [];
  let activePage = 1;
  let renderedPixels = 0;
  const pixelBudget = 45_000_000;
  const worker = await getOcrWorker(message => {
    if (message.status === 'recognizing text') onProgress(Math.round(((activePage - 1) + message.progress) / pdf.numPages * 90));
  });
  try {
    for (let index = 1; index <= pdf.numPages; index++) {
      activePage = index;
      const page = await pdf.getPage(index);
      const baseViewport = page.getViewport({ scale: 1 });
      const remainingPixels = pixelBudget - renderedPixels;
      // PDF.js scale-one viewport units are PDF points; target 200 image pixels per 72-point inch.
      const scale = Math.min(200 / 72, Math.sqrt(12_000_000 / (baseViewport.width * baseViewport.height)), Math.sqrt(remainingPixels / (baseViewport.width * baseViewport.height)));
      if (!Number.isFinite(scale) || scale < 1) throw new Error('This PDF is too large for in-browser visual Word export. Try fewer pages or use the self-hosted engine.');
      const viewport = page.getViewport({ scale });
      const canvas = createCanvas();
      canvas.width = Math.ceil(viewport.width); canvas.height = Math.ceil(viewport.height);
      renderedPixels += canvas.width * canvas.height;
      const context = canvas.getContext('2d', { willReadFrequently: true });
      await page.render({ canvasContext: context, viewport }).promise;
      const sourcePixels = context.getImageData(0, 0, canvas.width, canvas.height);
      const enhancedPixels = enhanceLowContrastOcrPixels(sourcePixels);
      let data;
      try {
        ({ data } = await worker.recognize(canvas, {}, { text: true, blocks: true }));
        const sourceWords = flattenOcrWordsWithLines(data);
        if (enhancedPixels && scoreOcrWordQuality(sourceWords) < 85) {
          const ocrPixels = context.createImageData(canvas.width, canvas.height);
          ocrPixels.data.set(enhancedPixels);
          context.putImageData(ocrPixels, 0, 0);
          const enhancedResult = await worker.recognize(canvas, {}, { text: true, blocks: true });
          const enhancedWords = flattenOcrWordsWithLines(enhancedResult.data);
          if (scoreOcrWordQuality(enhancedWords) > scoreOcrWordQuality(sourceWords) + 1) data = enhancedResult.data;
        }
      } finally {
        // Keep the original photo for artwork, color sampling, and selective glyph cleanup.
        if (enhancedPixels) context.putImageData(sourcePixels, 0, 0);
      }
      const boxes = cleanOcrGlyphs(canvas, flattenOcrWordsWithLines(data), { cv });
      const png = await new Promise((resolve, reject) => canvas.toBlob(blob => blob ? resolve(blob) : reject(new Error(`Could not render PDF page ${index} for Word export.`)), 'image/png'));
      const imageBytes = new Uint8Array(await png.arrayBuffer());
      canvas.width = 0; canvas.height = 0;
      const sourcePageWidthPt = pdfViewportUnitsToPoints(baseViewport.width);
      const sourcePageHeightPt = pdfViewportUnitsToPoints(baseViewport.height);
      const [pageWidthPt, pageHeightPt] = fitPageToWordLimits(sourcePageWidthPt, sourcePageHeightPt);
      // This ratio is only the uniform Word-size cap; PDF.js viewport units are already points.
      const pageScale = pageWidthPt / sourcePageWidthPt;
      const wordsByLine = new Map();
      boxes.forEach(box => {
        const words = wordsByLine.get(box.lineIndex) || [];
        words.push(box);
        wordsByLine.set(box.lineIndex, words);
      });
      const lineFontCaps = new Map([...wordsByLine].map(([lineIndex, words]) => [
        lineIndex, fitOcrLineFont(words, scale),
      ]));
      const paragraphByLine = new Map([...wordsByLine].map(([lineIndex, words]) => [lineIndex, words[0].paragraphIndex]));
      const paragraphAdjustedFontCaps = fitParagraphFontCaps(lineFontCaps, paragraphByLine);
      const fittedByBox = new Map();
      for (const [lineIndex, words] of wordsByLine) {
        const fitted = words.map(box => fitOcrWordBox(
          box, scale, pageScale, pageWidthPt, pageHeightPt, paragraphAdjustedFontCaps.get(lineIndex),
          box.baselineY, box.headerMetadata ? 8 : 0,
        ));
        const spaced = enforceMinimumOcrWordGaps(words, fitted, pageWidthPt);
        words.forEach((box, wordIndex) => fittedByBox.set(box, spaced[wordIndex]));
      }
      if (normalizeBodyLayout) {
        normalizeJustifiedLayout(boxes, fittedByBox, pageWidthPt, Math.ceil(viewport.width), Math.ceil(viewport.height));
      }
      if (pdfOutput) {
        const page = pdfOutput.addPage([pageWidthPt, pageHeightPt]);
        const image = await pdfOutput.embedPng(imageBytes);
        page.drawImage(image, { x: 0, y: 0, width: pageWidthPt, height: pageHeightPt });
        boxes.forEach(box => {
          const fitted = fittedByBox.get(box);
          const [red, green, blue] = box.color.match(/.{2}/g).map(channel => parseInt(channel, 16) / 255);
          page.drawText(box.text, {
            x: fitted.x, y: pageHeightPt - fitted.y - fitted.fontSize * 0.82,
            size: fitted.fontSize, font: box.bold ? pdfFonts.bold : pdfFonts.regular,
            color: pdfFonts.rgb(red, green, blue), maxWidth: Math.max(1, fitted.width),
          });
        });
      }
      const children = [new ImageRun({
        data: imageBytes, type: 'png', transformation: { width: pageWidthPt * 96 / 72, height: pageHeightPt * 96 / 72 },
        floating: {
          horizontalPosition: { relative: HorizontalPositionRelativeFrom.PAGE, offset: 0 },
          verticalPosition: { relative: VerticalPositionRelativeFrom.PAGE, offset: 0 },
          behindDocument: true, allowOverlap: true, zIndex: 0,
          wrap: { type: TextWrappingType.NONE }, margins: { left: 0, right: 0, top: 0, bottom: 0 },
        },
      })];
      boxes.forEach((box, boxIndex) => {
        const fitted = fittedByBox.get(box);
        children.push(new Textbox({
          style: {
            position: 'absolute', left: `${fitted.x.toFixed(2)}pt`, top: `${fitted.y.toFixed(2)}pt`,
            width: `${fitted.width.toFixed(2)}pt`, height: `${fitted.height.toFixed(2)}pt`,
            positionHorizontal: 'absolute', positionHorizontalRelative: 'page',
            positionVertical: 'absolute', positionVerticalRelative: 'page',
            wrapStyle: 'none', zIndex: 10 + boxIndex,
          },
          children: [new Paragraph({ children: [new TextRun({
            text: box.text, font: 'Arial', size: Math.round(fitted.fontSize * 2), color: box.color, bold: box.bold,
          })], spacing: { before: 0, after: 0 } })],
        }));
      });
      sections.push({
        properties: { page: {
          size: { width: Math.round(pageWidthPt * 20), height: Math.round(pageHeightPt * 20) },
          margin: { top: 0, bottom: 0, left: 0, right: 0, header: 0, footer: 0 },
        } },
        children: [new Paragraph({ children, spacing: { before: 0, after: 0 } })],
      });
      onProgress(Math.round(index / pdf.numPages * 90));
    }
  } finally { await worker.terminate(); }
  const doc = new Document({ sections: sections.map((section, index) => ({
    ...section,
    properties: { ...section.properties, ...(index ? { type: SectionType.NEXT_PAGE } : {}) },
  })) });
  onProgress(96);
  const docxBlob = await Packer.toBlob(doc);
  if (!pdfOutput) return docxBlob;
  const pdfBytes = await pdfOutput.save();
  return { docxBlob, pdfBlob: new Blob([pdfBytes], { type: 'application/pdf' }) };
}
