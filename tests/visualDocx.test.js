import test from 'node:test';
import assert from 'node:assert/strict';
import { unzipSync } from 'fflate';
import { cleanOcrGlyphs, fitPageToWordLimits, makePositionedPdfDocx, pdfViewportPixelsToPoints } from '../src/visualDocx.js';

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

test('keeps confidently recognized header, body, and footer OCR editable without fixed bands', () => {
  const canvas = new MockCanvas(); canvas.width = 100; canvas.height = 100;
  const editable = cleanOcrGlyphs(canvas, [
    { text: 'Letterhead', confidence: 99, bbox: { x0: 10, y0: 5, x1: 60, y1: 14 } },
    { text: '5', confidence: 99, bbox: { x0: 10, y0: 24, x1: 16, y1: 32 } },
    { text: 'January', confidence: 99, bbox: { x0: 18, y0: 24, x1: 44, y1: 32 } },
    { text: '2025', confidence: 99, bbox: { x0: 46, y0: 24, x1: 64, y1: 32 } },
    { text: 'Body text', confidence: 99, bbox: { x0: 10, y0: 35, x1: 60, y1: 44 } },
    { text: 'Footer', confidence: 99, bbox: { x0: 10, y0: 96, x1: 60, y1: 99 } },
  ]);
  assert.deepEqual(editable.map(word => word.text), ['Letterhead', '5', 'January', '2025', 'Body text', 'Footer']);
});

test('removes antialiased original glyph pixels to prevent a shadow after OCR text is edited', () => {
  const canvas = new MockCanvas(); canvas.width = 100; canvas.height = 100;
  const setPixel = (x, y, rgb) => canvas.pixels.set([...rgb, 255], (y * canvas.width + x) * 4);
  for (let y = 40; y < 50; y++) for (let x = 20; x < 30; x++) setPixel(x, y, [0, 0, 0]);
  setPixel(19, 45, [160, 160, 160]); // antialiased edge from the original printed glyph
  setPixel(18, 45, [170, 170, 170]); // outside the minimal cleanup fringe

  cleanOcrGlyphs(canvas, [{ text: 'Body', confidence: 99, bbox: { x0: 20, y0: 40, x1: 30, y1: 50 } }]);
  const pixelAt = (x, y) => Array.from(canvas.pixels.slice((y * canvas.width + x) * 4, (y * canvas.width + x) * 4 + 3));
  assert.deepEqual(pixelAt(19, 45), [255, 255, 255]);
  assert.deepEqual(pixelAt(18, 45), [170, 170, 170]);
});

test('preserves a pale colored watermark crossing through an OCR text box', () => {
  const canvas = new MockCanvas(); canvas.width = 100; canvas.height = 100;
  const setPixel = (x, y, rgb) => canvas.pixels.set([...rgb, 255], (y * canvas.width + x) * 4);
  for (let y = 40; y < 55; y++) for (let x = 20; x < 80; x++) setPixel(x, y, [20, 20, 20]);
  // Pale orange watermark is deliberately inside the OCR word box.
  setPixel(48, 47, [232, 178, 132]);

  cleanOcrGlyphs(canvas, [{ text: 'Body', confidence: 99, bbox: { x0: 20, y0: 40, x1: 80, y1: 55 } }]);
  const pixelAt = (x, y) => Array.from(canvas.pixels.slice((y * canvas.width + x) * 4, (y * canvas.width + x) * 4 + 3));
  assert.deepEqual(pixelAt(48, 47), [232, 178, 132]);
  assert.deepEqual(pixelAt(30, 45), [255, 255, 255]);
});

test('creates a valid page-artwork DOCX with positioned editable OCR text', async () => {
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
      return { data: { blocks: [{ paragraphs: [{ lines: [{ words: [{
        text: 'Editable', confidence: 98, bbox: { x0: 80, y0: 600, x1: 420, y1: 720 },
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
  assert.match(xml, /Editable/);
  assert.match(xml, /<w:pgSz[^>]+w="12240"[^>]+h="15840"/);
  assert.match(xml, /<wp:extent cx="7772400" cy="10058400"\/>/);
});
