import test from 'node:test';
import assert from 'node:assert/strict';
import { unzipSync } from 'fflate';
import { loadOpenCv } from '../src/ocrInpaint.js';
import { cleanOcrGlyphs, fitOcrLineFont, fitOcrWordBox, fitParagraphFontCaps, enforceMinimumOcrWordGaps, fitPageToWordLimits, makePositionedPdfDocx, normalizeJustifiedLayout, pdfViewportUnitsToPoints, scoreOcrWordQuality } from '../src/visualDocx.js';

const onePixelPng = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/RZsAAAAASUVORK5CYII=', 'base64');

test('scores OCR confidence by recognized characters, ignoring invalid confidence and punctuation', () => {
  assert.equal(scoreOcrWordQuality([
    { text: 'To', confidence: 90 }, { text: 'Whom', confidence: 80 },
    { text: '!!!', confidence: 100 }, { text: 'noise', confidence: -1 },
  ]), 83.33333333333333);
  assert.equal(scoreOcrWordQuality([{ text: '---', confidence: 90 }]), 0);
});

class MockCanvas {
  constructor() { this.resize(1, 1); }
  set width(value) { this._width = value; this.resize(value, this._height || 1); }
  get width() { return this._width; }
  set height(value) { this._height = value; this.resize(this._width || 1, value); }
  get height() { return this._height; }
  resize(width, height) {
    this._width = width; this._height = height;
    this.pixels = new Uint8ClampedArray(width * height * 4);
    for (let i = 0; i < this.pixels.length; i += 4) this.pixels.set([255, 255, 255, 255], i);
  }
  getContext() {
    return {
      getImageData: () => ({ data: this.pixels, width: this.width, height: this.height }),
      createImageData: (width, height) => ({ data: new Uint8ClampedArray(width * height * 4) }),
      putImageData: image => { this.pixels = image.data; },
    };
  }
  toBlob(callback) { callback(new Blob([onePixelPng], { type: 'image/png' })); }
}

test('fits editable OCR words to their source glyph bounds instead of expanding into page margins', () => {
  const renderScale = 200 / 72;
  const pageScale = 1;
  const box = { left: 67.34 * renderScale, top: 215.45 * renderScale,
    right: 87.79 * renderScale, bottom: 227.22 * renderScale, text: 'This' };
  const fitted = fitOcrWordBox(box, renderScale, pageScale, 592, 826);
  assert.ok(fitted.fontSize >= 8 && fitted.fontSize <= 9.5);
  assert.ok(fitted.x + fitted.width <= 592);
  assert.ok(Math.abs(fitted.x - 67.34) < 0.1);
  assert.ok(Math.abs(fitted.width - (87.79 - 67.34)) < 0.1);
  const scaled = fitOcrWordBox(box, renderScale, 0.5, 296, 413);
  assert.ok(Math.abs(scaled.x - fitted.x * 0.5) < 0.1);
  assert.ok(Math.abs(scaled.fontSize - fitted.fontSize * 0.5) < 0.1);
});

test('preserves a recognized letter greeting as original artwork instead of replacing its styling with OCR text', () => {
  const canvas = new MockCanvas(); canvas.width = 700; canvas.height = 1000;
  for (let y = 300; y < 326; y++) for (let x = 225; x < 475; x++) {
    canvas.pixels.set([80, 80, 80, 255], (y * canvas.width + x) * 4);
  }
  const original = new Uint8ClampedArray(canvas.pixels);
  const tokens = [';', 'To', 'Whom', 'It', 'May', 'Concern'];
  const words = tokens.map((text, index) => ({
    text, confidence: 98, __visualLineId: 'greeting', __visualParagraphId: 'body',
    bbox: { x0: 225 + index * 40, y0: 300, x1: 260 + index * 40, y1: 326 },
  }));
  assert.deepEqual(cleanOcrGlyphs(canvas, words), []);
  assert.deepEqual(canvas.pixels, original);
});

test('removes very faint grayscale source glyphs from the background before replacing OCR text', async () => {
  const cv = await loadOpenCv();
  const canvas = new MockCanvas(); canvas.width = 120; canvas.height = 120;
  // A washed-out scanned word: no pixel reaches the normal strong-ink threshold.
  for (const [x, y] of [[42, 54], [43, 54], [44, 54], [42, 55], [44, 55], [42, 56], [43, 56], [44, 56]]) {
    canvas.pixels.set([238, 238, 238, 255], (y * canvas.width + x) * 4);
  }
  const positioned = cleanOcrGlyphs(canvas, [{
    text: 'faint', confidence: 95, __visualLineId: 'faint-line', bbox: { x0: 40, y0: 50, x1: 50, y1: 60 },
  }], { cv });
  assert.equal(positioned.length, 1);
  assert.equal(positioned[0].text, 'faint');
  const glyphPixel = (55 * canvas.width + 43) * 4;
  assert.ok(canvas.pixels[glyphPixel] > 238, 'the faint source glyph is inpainted, not left as a gray shadow');
});

test('removes a neutral-gray antialias shadow just outside a clipped word box', async () => {
  const cv = await loadOpenCv();
  const canvas = new MockCanvas(); canvas.width = 100; canvas.height = 100;
  for (let y = 50; y <= 55; y++) for (let x = 42; x <= 43; x++) {
    canvas.pixels.set([25, 25, 25, 255], (y * canvas.width + x) * 4);
  }
  for (let y = 51; y <= 54; y++) canvas.pixels.set([237, 237, 237, 255], (y * canvas.width + 41) * 4);
  const positioned = cleanOcrGlyphs(canvas, [{
    text: 'Body', confidence: 98, __visualLineId: 'shadow-line',
    bbox: { x0: 42, y0: 48, x1: 47, y1: 57 },
  }], { cv });
  assert.equal(positioned.length, 1);
  const shadowOffset = (52 * canvas.width + 41) * 4;
  assert.ok(canvas.pixels[shadowOffset] > 237, 'the clipped source shadow is inpainted');
  const untouchedOffset = (52 * canvas.width + 35) * 4;
  assert.equal(canvas.pixels[untouchedOffset], 255, 'nearby untouched paper remains unchanged');
});

test('keeps only the date and Ref. No. editable while preserving the header stamp and rules', () => {
  const canvas = new MockCanvas(); canvas.width = 700; canvas.height = 1000;
  for (let x = 20; x < 680; x++) {
    canvas.pixels.set([80, 80, 80, 255], (180 * canvas.width + x) * 4);
    canvas.pixels.set([80, 80, 80, 255], (260 * canvas.width + x) * 4);
  }
  for (let y = 195; y < 235; y++) for (let x = 280; x < 340; x++) {
    canvas.pixels.set([190, 25, 35, 255], (y * canvas.width + x) * 4);
  }
  const headerWords = [
    { text: 'Ref.', confidence: 95, __visualLineId: 'ref', bbox: { x0: 40, y0: 200, x1: 80, y1: 240 } },
    { text: 'No.', confidence: 95, __visualLineId: 'ref', bbox: { x0: 85, y0: 200, x1: 120, y1: 240 } },
    { text: '001/2026', confidence: 95, __visualLineId: 'ref', bbox: { x0: 125, y0: 200, x1: 240, y1: 240 } },
    { text: 'Date:', confidence: 95, __visualLineId: 'date', bbox: { x0: 400, y0: 200, x1: 450, y1: 240 } },
    { text: '06/08/2023', confidence: 95, __visualLineId: 'date', bbox: { x0: 455, y0: 200, x1: 580, y1: 240 } },
  ];
  for (const word of headerWords) {
    for (let y = word.bbox.y0 + 8; y < word.bbox.y1 - 8; y++) {
      for (let x = word.bbox.x0 + 8; x < word.bbox.x1 - 8; x++) {
        canvas.pixels.set([20, 20, 20, 255], (y * canvas.width + x) * 4);
      }
    }
  }
  const positioned = cleanOcrGlyphs(canvas, headerWords);
  assert.deepEqual(positioned.map(word => word.text), ['Ref.', 'No.', '001/2026', 'Date:', '06/08/2023']);
  assert.ok(positioned.every(word => word.headerMetadata));
  assert.equal(new Set(positioned.map(word => word.baselineY)).size, 1);
  assert.deepEqual(Array.from(canvas.pixels.slice((210 * canvas.width + 310) * 4, (210 * canvas.width + 310) * 4 + 3)), [190, 25, 35]);
  assert.deepEqual(Array.from(canvas.pixels.slice((180 * canvas.width + 500) * 4, (180 * canvas.width + 500) * 4 + 3)), [80, 80, 80]);
  assert.deepEqual(Array.from(canvas.pixels.slice((260 * canvas.width + 500) * 4, (260 * canvas.width + 500) * 4 + 3)), [80, 80, 80]);
});

test('expands a narrow OCR word box left when OCR clips leading printed glyphs', () => {
  const canvas = new MockCanvas(); canvas.width = 700; canvas.height = 1000;
  const setPixel = (x, y, rgb) => canvas.pixels.set([...rgb, 255], (y * canvas.width + x) * 4);
  for (let y = 600; y <= 644; y++) for (let x = 190; x <= 333; x++) setPixel(x, y, [0, 0, 0]);
  for (let y = 608; y <= 635; y++) for (let x = 350; x <= 477; x++) setPixel(x, y, [0, 0, 0]);
  for (let y = 600; y <= 644; y++) for (let x = 490; x <= 650; x++) setPixel(x, y, [0, 0, 0]);
  const positioned = cleanOcrGlyphs(canvas, [
    { text: '(Kishan', confidence: 95, __visualLineId: 'signature-name', bbox: { x0: 190, y0: 600, x1: 333, y1: 645 } },
    { text: 'Kumar', confidence: 93, __visualLineId: 'signature-name', bbox: { x0: 402, y0: 608, x1: 477, y1: 635 } },
    { text: 'Keshari)', confidence: 91, __visualLineId: 'signature-name', bbox: { x0: 490, y0: 600, x1: 650, y1: 644 } },
  ]);
  const word = positioned.find(entry => entry.text === 'Kumar');
  assert.ok(word.left <= 350);
  assert.ok(Math.min(...canvas.pixels.slice((620 * canvas.width + 360) * 4, (620 * canvas.width + 361) * 4)) > 150);
});

test('sizes OCR from visible glyph height instead of shrinking it as if it included line leading', () => {
  const fontSize = fitOcrLineFont([{ left: 0, top: 0, right: 800, bottom: 20, text: 'OK' }], 1);
  assert.ok(Math.abs(fontSize - 21) < 1e-9);
});

test('slightly increases body font size to match the scanned source text', () => {
  const pxPerPtAtRender = (200 / 72);
  const fontSize = fitOcrLineFont([{
    left: 0, top: 0, right: 470.94 * pxPerPtAtRender,
    bottom: 11.77 * pxPerPtAtRender,
    text: 'This is to certify that Mr. Prabesh Kuikel, worked as a waiter and senior waiter in our company for four',
  }], 200 / 72);
  assert.ok(fontSize >= 9.4 && fontSize <= 9.6);
});

test('adds a word-space when OCR boxes would make adjacent text collide', () => {
  const words = [
    { left: 100, right: 102, text: 'a' },
    { left: 105.4, right: 150, text: 'commitment' },
  ];
  const fitted = enforceMinimumOcrWordGaps(words, [
    { x: 100, y: 0, width: 5.7, height: 12, fontSize: 9.5 },
    { x: 105.4, y: 0, width: 50, height: 12, fontSize: 9.5 },
  ], 200);
  const gap = fitted[1].x - (fitted[0].x + Math.min(0.54 * fitted[0].fontSize, fitted[0].width - 0.5));
  assert.ok(gap >= 2.85 && gap < 3.1);
});

test('prevents one tall OCR line from inflating the whole paragraph font size', () => {
  const fitted = fitParagraphFontCaps(
    new Map([[0, 9], [1, 10], [2, 12], [3, 7]]),
    new Map([[0, 'body'], [1, 'body'], [2, 'body'], [3, 'heading']]),
  );
  assert.deepEqual([...fitted], [[0, 9], [1, 10], [2, 10], [3, 7]]);
});

test('clamps OCR textboxes to all page edges', () => {
  const fitted = fitOcrWordBox({ left: 600, top: 128, right: 900, bottom: 150, text: 'Overflow' }, 1, 1, 500, 100, 60, 150);
  assert.ok(fitted.x >= 0 && fitted.y >= 0);
  assert.ok(fitted.x + fitted.width <= 500);
  assert.ok(fitted.y + fitted.height <= 100);
});

test('uses a shared OCR line baseline for mixed-height words', () => {
  const tall = fitOcrWordBox({ left: 10, top: 20, right: 40, bottom: 40, text: 'Tall' }, 1, 1, 300, 300, 8.5, 45);
  const short = fitOcrWordBox({ left: 45, top: 26, right: 70, bottom: 40, text: 'short' }, 1, 1, 300, 300, 8.5, 45);
  assert.equal(tall.fontSize, short.fontSize);
  assert.equal(tall.y, short.y);
});

test('retains PDF.js scale-one viewport dimensions as PDF points', () => {
  assert.equal(pdfViewportUnitsToPoints(595), 595);
  assert.equal(pdfViewportUnitsToPoints(842), 842);
});

test('fits portrait, landscape, and oversized pages uniformly without changing edge-padding proportions', () => {
  const cases = [[600, 800], [1200, 500], [2200, 1000], [1000, 2500]];
  const fitted = cases.map(([width, height]) => fitPageToWordLimits(width, height));
  assert.deepEqual(fitted[0], [600, 800]);
  assert.deepEqual(fitted[1], [1200, 500]);
  for (let i = 2; i < cases.length; i++) {
    assert.ok(Math.abs(Math.max(...fitted[i]) - 22 * 72) < 1e-9);
    assert.ok(Math.abs(fitted[i][0] / fitted[i][1] - cases[i][0] / cases[i][1]) < 1e-12);
  }
});

test('keeps header and footer OCR as page artwork while retaining body OCR as editable text', () => {
  const canvas = new MockCanvas(); canvas.width = 100; canvas.height = 100;
  const editable = cleanOcrGlyphs(canvas, [
    { text: 'Letterhead', confidence: 99, bbox: { x0: 10, y0: 5, x1: 60, y1: 14 } },
    { text: 'Ref.', confidence: 99, __visualLineId: 'header-ref', bbox: { x0: 10, y0: 17, x1: 22, y1: 22 } },
    { text: 'No.', confidence: 99, __visualLineId: 'header-ref', bbox: { x0: 24, y0: 17, x1: 38, y1: 22 } },
    { text: '001/2026', confidence: 99, __visualLineId: 'header-ref', bbox: { x0: 40, y0: 17, x1: 80, y1: 22 } },
    { text: '5', confidence: 99, bbox: { x0: 10, y0: 17, x1: 16, y1: 22 } },
    { text: 'January', confidence: 99, bbox: { x0: 18, y0: 17, x1: 44, y1: 22 } },
    { text: '2025', confidence: 99, bbox: { x0: 46, y0: 17, x1: 64, y1: 22 } },
    { text: 'Body start', confidence: 99, bbox: { x0: 10, y0: 23, x1: 60, y1: 29 } },
    { text: 'Body text', confidence: 99, bbox: { x0: 10, y0: 35, x1: 60, y1: 44 } },
    { text: 'Body end', confidence: 99, bbox: { x0: 10, y0: 78, x1: 60, y1: 83 } },
    { text: 'Footer banner', confidence: 99, bbox: { x0: 10, y0: 84, x1: 60, y1: 90 } },
    { text: 'Footer', confidence: 99, bbox: { x0: 10, y0: 96, x1: 60, y1: 99 } },
  ]);
  assert.deepEqual(editable.map(word => word.text), [
    'Ref.', 'No.', '001/2026', '5', 'January', '2025', 'Body start', 'Body text', 'Body end',
  ]);
});

test('retains a short medium-confidence body word between reliable OCR words for editing', () => {
  const canvas = new MockCanvas(); canvas.width = 400; canvas.height = 200;
  const entries = [
    ['A', 96], ['written', 95], ['notice', 95], ['is', 55], ['required', 96], ['here', 96],
  ].map(([text, confidence], index) => ({
    text, confidence, __visualLineId: 'body-line', __visualParagraphId: 'body-paragraph',
    bbox: { x0: 20 + index * 45, y0: 80, x1: 50 + index * 45, y1: 97 },
  }));
  const positioned = cleanOcrGlyphs(canvas, entries);
  assert.deepEqual(positioned.map(word => word.text), ['A', 'written', 'notice', 'is', 'required', 'here']);
});

test('prefers Tesseract line membership over ink-box vertical-center clustering', () => {
  const canvas = new MockCanvas(); canvas.width = 400; canvas.height = 400;
  const words = cleanOcrGlyphs(canvas, [
    { text: 'Tall', confidence: 99, __visualLineId: 'block:para:line1', __visualParagraphId: 'block:para', bbox: { x0: 67, y0: 140, x1: 91, y1: 158 } },
    { text: 'letters', confidence: 99, __visualLineId: 'block:para:line1', __visualParagraphId: 'block:para', bbox: { x0: 96, y0: 146, x1: 132, y1: 156 } },
    { text: 'Next', confidence: 99, __visualLineId: 'block:para:line2', __visualParagraphId: 'block:para', bbox: { x0: 67, y0: 180, x1: 95, y1: 196 } },
  ]);
  assert.equal(words[0].lineIndex, words[1].lineIndex);
  assert.notEqual(words[0].lineIndex, words[2].lineIndex);
  assert.equal(words[0].paragraphIndex, words[2].paragraphIndex);
});

test('corrects an isolated OCR vertical bar to the pronoun I in prose context', () => {
  const canvas = new MockCanvas(); canvas.width = 400; canvas.height = 400;
  const words = ['|', 'highly', 'recommend', 'him'].map((text, index) => ({
    text, confidence: 99, __visualLineId: 'prose-line', __visualParagraphId: 'prose-paragraph',
    bbox: { x0: 20 + index * 50, y0: 140, x1: 24 + index * 50, y1: 156 },
  }));
  const positioned = cleanOcrGlyphs(canvas, words);
  assert.equal(positioned[0].text, 'I');
  assert.deepEqual(positioned.slice(1).map(word => word.text), ['highly', 'recommend', 'him']);
});

test('drops a scan speck misread as a leading vertical bar before a sentence', () => {
  const canvas = new MockCanvas(); canvas.width = 400; canvas.height = 400;
  const words = ['|', 'This', 'certificate', 'has', 'been', 'issued'].map((text, index) => ({
    text, confidence: 96, __visualLineId: 'paragraph-line', __visualParagraphId: 'paragraph',
    bbox: { x0: 20 + index * 45, y0: 140, x1: 25 + index * 45, y1: 156 },
  }));
  const positioned = cleanOcrGlyphs(canvas, words);
  assert.equal(positioned.some(word => word.text === '|' || word.text === 'I'), false);
  assert.equal(positioned[0].text, 'This');
});

test('applies heading bold consistently to every word without adding an underline', () => {
  const canvas = new MockCanvas(); canvas.width = 400; canvas.height = 400;
  const words = ['TO', 'WHOM', 'IT', 'MAY', 'CONCERN'].map((text, index) => ({
    text, confidence: 99, __visualLineId: 'heading-line', __visualParagraphId: 'heading-paragraph',
    bbox: { x0: 20 + index * 50, y0: 140, x1: 60 + index * 50, y1: 156 },
  }));
  const positioned = cleanOcrGlyphs(canvas, words);
  assert.deepEqual(positioned.map(word => word.bold), [true, true, true, true, true]);
});

test('groups OCR words by line for consistent type sizing while preserving line-specific positions', () => {
  const canvas = new MockCanvas(); canvas.width = 400; canvas.height = 400;
  const words = cleanOcrGlyphs(canvas, [
    { text: 'This', confidence: 99, bbox: { x0: 67, y0: 140, x1: 88, y1: 156 } },
    { text: 'is', confidence: 99, bbox: { x0: 91, y0: 141, x1: 100, y1: 155 } },
    { text: 'next', confidence: 99, bbox: { x0: 67, y0: 170, x1: 90, y1: 186 } },
  ]);
  assert.equal(words[0].lineIndex, words[1].lineIndex);
  assert.notEqual(words[0].lineIndex, words[2].lineIndex);
  const fittedThis = fitOcrWordBox(words[0], 0.75, 1, 300, 300, 8.5);
  const fittedIs = fitOcrWordBox(words[1], 0.75, 1, 300, 300, 8.5);
  assert.equal(fittedThis.fontSize, 8.5);
  assert.equal(fittedIs.fontSize, 8.5);
  assert.notEqual(fittedThis.x, fittedIs.x);
});

test('keeps nearby light grayscale watermark artwork while still making scanned body text editable', () => {
  const canvas = new MockCanvas(); canvas.width = 100; canvas.height = 100;
  const setPixel = (x, y, rgb) => canvas.pixels.set([...rgb, 255], (y * canvas.width + x) * 4);
  for (let x = 15; x <= 40; x++) setPixel(x, 45, [220, 220, 220]);
  for (let y = 40; y < 50; y++) for (let x = 20; x < 30; x++) setPixel(x, y, [0, 0, 0]);
  const positioned = cleanOcrGlyphs(canvas, [{ text: 'Body', confidence: 99, bbox: { x0: 20, y0: 40, x1: 30, y1: 50 } }]);
  assert.deepEqual(positioned.map(word => word.text), ['Body']);
  assert.equal(canvas.pixels[(45 * canvas.width + 17) * 4], 220);
  assert.equal(canvas.pixels[(45 * canvas.width + 38) * 4], 220);
});

test('normalizes OCR body margins, justifies full lines, leaves final lines ragged, and evens leading', () => {
  const makeWord = (text, left, lineIndex, paragraphIndex, top) => ({
    text, left, top, right: left + 30, bottom: top + 12, lineIndex, paragraphIndex,
    headerMetadata: false, baselineY: top + 10,
  });
  const first = ['The', 'first', 'paragraph', 'continues'].map((text, index) => makeWord(text, 60 + index * 80, 1, 1, 300));
  const second = ['A', 'short', 'final', 'line'].map((text, index) => makeWord(text, 60 + index * 34, 2, 1, 330));
  const last = ['Short', 'final', 'line', 'here'].map((text, index) => makeWord(text, 60 + index * 34, 3, 1, 400));
  const boxes = [...first, ...second, ...last];
  const fitted = new Map(boxes.map(word => [word, { x: word.left, y: word.top, width: 30, height: 14, fontSize: 10 }]));
  normalizeJustifiedLayout(boxes, fitted, 500, 600, 1000);
  assert.equal(fitted.get(first[0]).x, 60);
  assert.equal(Math.round(fitted.get(first[3]).x + fitted.get(first[3]).width), 330);
  assert.equal(fitted.get(second[0]).x, 60);
  assert.ok(Math.abs((fitted.get(second[0]).y - fitted.get(first[0]).y) - 50) < 1);
  assert.ok(Math.abs((fitted.get(last[0]).y - fitted.get(second[0]).y) - 50) < 1);
});

test('retains a repeated first-line paragraph indent while justifying visual OCR lines', () => {
  const lines = [];
  for (const [lineIndex, paragraphIndex, top, left] of [
    [1, 1, 300, 80], [2, 1, 330, 60], [3, 2, 500, 80], [4, 2, 530, 60],
  ]) {
    lines.push(['The', 'body', 'line', 'continues'].map((text, index) => ({
      text, left: left + index * 40, top, right: left + index * 40 + 20, bottom: top + 12,
      lineIndex, paragraphIndex, headerMetadata: false, baselineY: top + 10,
    })));
  }
  const boxes = lines.flat();
  const fitted = new Map(boxes.map(word => [word, {
    x: word.left * 500 / 600, y: word.top * 842 / 1000,
    width: 20 * 500 / 600, height: 12 * 842 / 1000, fontSize: 10,
  }]));
  normalizeJustifiedLayout(boxes, fitted, 500, 600, 1000);
  for (const [firstLine, nextLine] of [[lines[0], lines[1]], [lines[2], lines[3]]]) {
    assert.ok(fitted.get(firstLine[0]).x - fitted.get(nextLine[0]).x >= 10);
  }
});

test('keeps body OCR editable against wide grayscale scan shading', () => {
  const canvas = new MockCanvas(); canvas.width = 120; canvas.height = 100;
  for (let y = 0; y < canvas.height; y++) for (let x = 0; x < canvas.width; x++) {
    const shade = 205 + ((x * 7 + y * 3) % 50);
    canvas.pixels.set([shade, shade, shade, 255], (y * canvas.width + x) * 4);
  }
  const positioned = cleanOcrGlyphs(canvas, [{ text: 'certified body text', confidence: 99, bbox: { x0: 15, y0: 35, x1: 105, y1: 48 } }]);
  assert.deepEqual(positioned.map(word => word.text), ['certified body text']);
});

test('still protects near-black pen artwork immediately beside an OCR line', () => {
  const canvas = new MockCanvas(); canvas.width = 100; canvas.height = 100;
  for (let x = 14; x < 38; x++) canvas.pixels.set([35, 35, 35, 255], (39 * canvas.width + x) * 4);
  const positioned = cleanOcrGlyphs(canvas, [{ text: 'Body', confidence: 99, bbox: { x0: 20, y0: 45, x1: 32, y1: 55 } }]);
  assert.deepEqual(positioned, []);
});

test('does not clean OCR boxes overlapping a colored stamp or add replacement text', () => {
  const canvas = new MockCanvas(); canvas.width = 100; canvas.height = 100;
  for (let y = 40; y < 60; y++) for (let x = 20; x < 50; x++) {
    canvas.pixels.set([190, 25, 35, 255], (y * canvas.width + x) * 4);
  }
  for (let y = 45; y < 55; y++) for (let x = 27; x < 38; x++) {
    canvas.pixels.set([0, 0, 0, 255], (y * canvas.width + x) * 4);
  }
  const original = new Uint8ClampedArray(canvas.pixels);
  const positioned = cleanOcrGlyphs(canvas, [{
    text: 'STAMP', confidence: 99, bbox: { x0: 20, y0: 40, x1: 50, y1: 60 },
  }]);
  assert.deepEqual(positioned, []);
  assert.deepEqual(canvas.pixels, original);
});

test('cleans a faint antialias fringe inside a high-confidence OCR glyph box', () => {
  const canvas = new MockCanvas(); canvas.width = 100; canvas.height = 100;
  for (let i = 0; i < canvas.pixels.length; i += 4) canvas.pixels.set([150, 150, 150, 255], i);
  for (let y = 42; y < 49; y++) for (let x = 25; x < 31; x++) {
    canvas.pixels.set([0, 0, 0, 255], (y * canvas.width + x) * 4);
  }
  canvas.pixels.set([160, 160, 160, 255], (45 * canvas.width + 22) * 4);

  cleanOcrGlyphs(canvas, [{ text: 'title', confidence: 99, bbox: { x0: 20, y0: 40, x1: 35, y1: 50 } }]);

  const i = (45 * canvas.width + 24) * 4;
  assert.deepEqual(Array.from(canvas.pixels.slice(i, i + 3)), [150, 150, 150]);
});

test('retries contrast enhancement only when raw OCR confidence is low and keeps the better text', async () => {
  let canvas; let calls = 0;
  const fakePdf = {
    numPages: 1,
    async getPage() {
      return {
        getViewport: () => ({ width: 100, height: 100 }),
        render: () => {
          for (let i = 0; i < canvas.pixels.length; i += 4) {
            const value = i < canvas.pixels.length / 10 ? 130 : 170;
            canvas.pixels.set([value, value, value, 255], i);
          }
          return { promise: Promise.resolve() };
        },
      };
    },
  };
  const worker = {
    async recognize() {
      calls++;
      const text = calls === 1 ? 'wrod' : 'word';
      const confidence = calls === 1 ? 62 : 96;
      return { data: { words: [{ text, confidence, bbox: { x0: 30, y0: 100, x1: 70, y1: 120 } }] } };
    },
    async terminate() {},
  };
  const blob = await makePositionedPdfDocx({ name: 'faded.pdf' }, () => {}, {
    pdfDocument: async () => fakePdf,
    getOcrWorker: async () => worker,
    createCanvas: () => (canvas = new MockCanvas()),
  });
  assert.equal(calls, 2);
  const archive = unzipSync(new Uint8Array(await blob.arrayBuffer()));
  const xml = new TextDecoder().decode(archive['word/document.xml']);
  assert.match(xml, /word/);
  assert.doesNotMatch(xml, /wrod/);
});

test('creates a valid page-artwork DOCX with positioned editable OCR text', async () => {
  let terminated = false;
  const fakePdf = {
    numPages: 1,
    async getPage() {
      return {
        getViewport: ({ scale }) => ({ width: 612 * scale, height: 792 * scale }),
        render: () => ({ promise: Promise.resolve() }),
      };
    },
  };
  const worker = {
    async recognize(_canvas, _options, output) {
      assert.equal(output.blocks, true);
      return { data: { blocks: [{ paragraphs: [{ lines: [{ words: [{
        text: 'Editable', confidence: 98, bbox: { x0: 80, y0: 800, x1: 420, y1: 920 },
      }] }] }] }] } };
    },
    async terminate() { terminated = true; },
  };
  const blob = await makePositionedPdfDocx({ name: 'test.pdf' }, () => {}, {
    pdfDocument: async () => fakePdf,
    getOcrWorker: async () => worker,
    createCanvas: () => new MockCanvas(),
  });
  assert.equal(blob.type, 'application/vnd.openxmlformats-officedocument.wordprocessingml.document');
  assert.ok(blob.size > 1000);
  assert.equal(terminated, true);
  const archive = unzipSync(new Uint8Array(await blob.arrayBuffer()));
  const xml = new TextDecoder().decode(archive['word/document.xml']);
  assert.match(xml, /<wp:anchor/);
  assert.match(xml, /<w:txbxContent>/);
  assert.match(xml, /<v:textbox style="mso-fit-shape-to-text:t;">/);
  assert.match(xml, /Editable/);
  assert.match(xml, /<w:pgSz[^>]+w="12240"[^>]+h="15840"/);
  assert.match(xml, /<wp:extent cx="7772400" cy="10058400"\/>/);
});

test('returns a separate artwork-preserving PDF alongside the justified DOCX', async () => {
  const fakePdf = {
    numPages: 1,
    async getPage() {
      return {
        getViewport: ({ scale }) => ({ width: 100 * scale, height: 100 * scale }),
        render: () => ({ promise: Promise.resolve() }),
      };
    },
  };
  const worker = {
    async recognize() {
      return { data: { blocks: [{ paragraphs: [{ lines: [{ words: [{
        text: 'Editable', confidence: 98, bbox: { x0: 40, y0: 40, x1: 120, y1: 80 },
      }] }] }] }] } };
    },
    async terminate() {},
  };
  const result = await makePositionedPdfDocx({ name: 'letter.pdf' }, () => {}, {
    pdfDocument: async () => fakePdf, getOcrWorker: async () => worker,
    createCanvas: () => new MockCanvas(), normalizeBodyLayout: true, returnPdf: true,
  });
  assert.equal(result.docxBlob.type, 'application/vnd.openxmlformats-officedocument.wordprocessingml.document');
  assert.equal(result.pdfBlob.type, 'application/pdf');
  assert.ok(result.docxBlob.size > 1000);
  assert.equal(new TextDecoder().decode(new Uint8Array(await result.pdfBlob.arrayBuffer()).slice(0, 5)), '%PDF-');
});
