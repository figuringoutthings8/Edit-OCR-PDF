import test from 'node:test';
import assert from 'node:assert/strict';
import { unzipSync } from 'fflate';
import { cleanOcrGlyphs, fitOcrLineFont, fitParagraphFontCaps, fitPageToWordLimits, makePositionedPdfDocx, pdfViewportPixelsToPoints } from '../src/visualDocx.js';

const onePixelPng = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/RZsAAAAASUVORK5CYII=', 'base64');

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
      getImageData: () => ({ data: this.pixels }),
      putImageData: image => { this.pixels = image.data; },
    };
  }
  toBlob(callback) { callback(new Blob([onePixelPng], { type: 'image/png' })); }
}

test('sizes OCR from visible glyph height instead of shrinking it as if it included line leading', () => {
  const fontSize = fitOcrLineFont([{ left: 0, top: 0, right: 800, bottom: 20, text: 'OK' }], 1);
  assert.ok(Math.abs(fontSize - 15.75) < 1e-9);
});

test('slightly increases body font size to match the scanned source text', () => {
  const pxPerPtAtRender = (200 / 72);
  const fontSize = fitOcrLineFont([{
    left: 0, top: 0, right: 470.94 * pxPerPtAtRender,
    bottom: 11.77 * pxPerPtAtRender,
    text: 'This is to certify that Mr. Prabesh Kuikel, worked as a waiter and senior waiter in our company for four',
  }], 200 / 96);
  assert.ok(fontSize >= 9.4 && fontSize <= 9.6);
});

test('prevents one tall OCR line from inflating the whole paragraph font size', () => {
  const fitted = fitParagraphFontCaps(
    new Map([[0, 9], [1, 10], [2, 12], [3, 7]]),
    new Map([[0, 'body'], [1, 'body'], [2, 'body'], [3, 'heading']]),
  );
  assert.deepEqual([...fitted], [[0, 9], [1, 10], [2, 10], [3, 7]]);
});

test('converts PDF.js scale-one viewport CSS pixels to physical PDF points', () => {
  assert.equal(pdfViewportPixelsToPoints(96), 72);
  assert.equal(pdfViewportPixelsToPoints(816), 612);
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

test('keeps logo/footer artwork while making horizontal letterhead and body text editable', () => {
  const canvas = new MockCanvas(); canvas.width = 100; canvas.height = 100;
  const editable = cleanOcrGlyphs(canvas, [
    { text: 'Logo', confidence: 99, __visualLineId: 'logo', bbox: { x0: 2, y0: 5, x1: 12, y1: 14 } },
    { text: 'Hotel', confidence: 99, __visualLineId: 'letterhead', bbox: { x0: 20, y0: 5, x1: 45, y1: 14 } },
    { text: 'View', confidence: 99, __visualLineId: 'letterhead', bbox: { x0: 48, y0: 5, x1: 72, y1: 14 } },
    { text: 'Nepal', confidence: 99, __visualLineId: 'letterhead', bbox: { x0: 75, y0: 5, x1: 98, y1: 14 } },
    { text: '5', confidence: 99, bbox: { x0: 10, y0: 24, x1: 16, y1: 32 } },
    { text: 'January', confidence: 99, bbox: { x0: 18, y0: 24, x1: 44, y1: 32 } },
    { text: '2025', confidence: 99, bbox: { x0: 46, y0: 24, x1: 64, y1: 32 } },
    { text: 'Body text', confidence: 99, bbox: { x0: 10, y0: 35, x1: 60, y1: 44 } },
    { text: 'Footer', confidence: 99, bbox: { x0: 10, y0: 96, x1: 60, y1: 99 } },
  ]);
  assert.deepEqual(editable.map(word => word.text), ['Hotel', 'View', 'Nepal', '5', 'January', '2025', 'Body text']);
});

test('prefers Tesseract line membership over ink-box vertical-center clustering', () => {
  const canvas = new MockCanvas(); canvas.width = 400; canvas.height = 400;
  const words = cleanOcrGlyphs(canvas, [
    { text: 'Tall', confidence: 99, __visualLineId: 'block:para:line1', __visualParagraphId: 'block:para', bbox: { x0: 67, y0: 100, x1: 91, y1: 118 } },
    { text: 'letters', confidence: 99, __visualLineId: 'block:para:line1', __visualParagraphId: 'block:para', bbox: { x0: 96, y0: 106, x1: 132, y1: 116 } },
    { text: 'Next', confidence: 99, __visualLineId: 'block:para:line2', __visualParagraphId: 'block:para', bbox: { x0: 67, y0: 140, x1: 95, y1: 156 } },
  ]);
  assert.equal(words[0].lineIndex, words[1].lineIndex);
  assert.notEqual(words[0].lineIndex, words[2].lineIndex);
  assert.equal(words[0].paragraphIndex, words[2].paragraphIndex);
});

test('corrects an isolated OCR vertical bar to the pronoun I in prose context', () => {
  const canvas = new MockCanvas(); canvas.width = 400; canvas.height = 400;
  const words = ['|', 'highly', 'recommend', 'him'].map((text, index) => ({
    text, confidence: 99, __visualLineId: 'prose-line', __visualParagraphId: 'prose-paragraph',
    bbox: { x0: 20 + index * 50, y0: 100, x1: 24 + index * 50, y1: 116 },
  }));
  const positioned = cleanOcrGlyphs(canvas, words);
  assert.equal(positioned[0].text, 'I');
  assert.deepEqual(positioned.slice(1).map(word => word.text), ['highly', 'recommend', 'him']);
});

test('applies heading bold consistently to every word without adding an underline', () => {
  const canvas = new MockCanvas(); canvas.width = 400; canvas.height = 400;
  const words = ['TO', 'WHOM', 'IT', 'MAY', 'CONCERN'].map((text, index) => ({
    text, confidence: 99, __visualLineId: 'heading-line', __visualParagraphId: 'heading-paragraph',
    bbox: { x0: 20 + index * 50, y0: 100, x1: 60 + index * 50, y1: 116 },
  }));
  const positioned = cleanOcrGlyphs(canvas, words);
  assert.deepEqual(positioned.map(word => word.bold), [true, true, true, true, true]);
});

test('groups OCR words by line so their sizes stay consistent when text reflows', () => {
  const canvas = new MockCanvas(); canvas.width = 400; canvas.height = 400;
  const words = cleanOcrGlyphs(canvas, [
    { text: 'This', confidence: 99, bbox: { x0: 67, y0: 100, x1: 88, y1: 116 } },
    { text: 'is', confidence: 99, bbox: { x0: 91, y0: 101, x1: 100, y1: 115 } },
    { text: 'next', confidence: 99, bbox: { x0: 67, y0: 130, x1: 90, y1: 146 } },
  ]);
  assert.equal(words[0].lineIndex, words[1].lineIndex);
  assert.notEqual(words[0].lineIndex, words[2].lineIndex);
  const firstLine = words.filter(word => word.lineIndex === words[0].lineIndex);
  assert.equal(firstLine.length, 2);
  assert.ok(fitOcrLineFont(firstLine, 0.75) > 0);
  assert.ok(fitOcrLineFont(words.filter(word => word.lineIndex === words[2].lineIndex), 0.75) > 0);
});

test('removes antialiased original glyph pixels to prevent a shadow after OCR text is edited', () => {
  const canvas = new MockCanvas(); canvas.width = 100; canvas.height = 100;
  const setPixel = (x, y, rgb) => canvas.pixels.set([...rgb, 255], (y * canvas.width + x) * 4);
  for (let x = 15; x <= 40; x++) setPixel(x, 45, [240, 150, 90]); // colored watermark crossing the OCR box
  for (let y = 40; y < 50; y++) for (let x = 20; x < 30; x++) setPixel(x, y, [0, 0, 0]);
  setPixel(19, 45, [160, 160, 160]); // antialiased edge from the original printed glyph
  setPixel(18, 45, [170, 170, 170]); // outside the minimal cleanup fringe

  cleanOcrGlyphs(canvas, [{ text: 'Body', confidence: 99, bbox: { x0: 20, y0: 40, x1: 30, y1: 50 } }]);
  const pixelAt = (x, y) => Array.from(canvas.pixels.slice((y * canvas.width + x) * 4, (y * canvas.width + x) * 4 + 3));
  assert.deepEqual(pixelAt(19, 45), [255, 255, 255]);
  assert.deepEqual(pixelAt(30, 45), [240, 150, 90]);
  assert.deepEqual(pixelAt(18, 45), [170, 170, 170]);
});

test('creates a valid page-artwork DOCX with editable flowing OCR paragraphs', async () => {
  let terminated = false;
  const fakePdf = {
    numPages: 1,
    async getPage() {
      return {
        getViewport: ({ scale }) => ({ width: 816 * scale, height: 1056 * scale }),
        render: () => ({ promise: Promise.resolve() }),
      };
    },
  };
  const worker = {
    async recognize(_canvas, _options, output) {
      assert.equal(output.blocks, true);
      return { data: { blocks: [{ paragraphs: [{ lines: [
        { words: [{ text: 'Editable', confidence: 98, bbox: { x0: 80, y0: 600, x1: 220, y1: 640 } }] },
        { words: [{ text: 'copy', confidence: 98, bbox: { x0: 80, y0: 680, x1: 160, y1: 720 } }] },
      ] }] }] } };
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
  assert.match(xml, /copy/);
  const textBoxContent = xml.match(/<w:txbxContent>([\s\S]*?)<\/w:txbxContent>/)?.[1] || '';
  assert.equal((textBoxContent.match(/<w:p>/g) || []).length, 2);
  assert.equal((xml.match(/<v:shape/g) || []).length, 1);
  assert.match(xml, /<w:pgSz[^>]+w="12240"[^>]+h="15840"/);
  assert.match(xml, /<wp:extent cx="7772400" cy="10058400"\/>/);
});
