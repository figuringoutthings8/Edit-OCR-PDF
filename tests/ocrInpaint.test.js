import test from 'node:test';
import assert from 'node:assert/strict';
import { inpaintMaskedPage, loadOpenCv } from '../src/ocrInpaint.js';

test('OpenCV inpainting removes OCR ink and its antialias halo without flattening nearby page pixels', async () => {
  const cv = await loadOpenCv();
  const width = 32; const height = 32;
  const source = new Uint8ClampedArray(width * height * 4);
  for (let y = 0; y < height; y++) for (let x = 0; x < width; x++) {
    const i = (y * width + x) * 4;
    source.set([220 - x, 224 - y, 230 - Math.floor((x + y) / 4), 255], i);
  }
  const mask = new Uint8Array(width * height);
  for (let y = 8; y <= 23; y++) {
    for (let x = 15; x <= 16; x++) {
      const i = (y * width + x) * 4;
      source.set([65, 65, 65, 255], i);
      mask[y * width + x] = 255;
    }
    for (const x of [14, 17]) {
      const i = (y * width + x) * 4;
      source.set([150, 150, 150, 255], i);
    }
  }
  const untouchedOffset = (12 * width + 12) * 4;
  const untouchedBefore = Array.from(source.slice(untouchedOffset, untouchedOffset + 4));
  const cleaned = inpaintMaskedPage(cv, width, height, source, mask, 3);
  const glyphOffset = (12 * width + 15) * 4;
  const haloOffset = (12 * width + 14) * 4;
  assert.ok(cleaned[glyphOffset] > 160, 'the dark source glyph is inpainted');
  assert.ok(cleaned[haloOffset] > 160, 'the neighboring gray antialias shadow is inpainted');
  assert.deepEqual(Array.from(cleaned.slice(untouchedOffset, untouchedOffset + 4)), untouchedBefore);
});
