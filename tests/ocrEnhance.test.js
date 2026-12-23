import test from 'node:test';
import assert from 'node:assert/strict';
import { enhanceLowContrastOcrPixels } from '../src/ocrEnhance.js';

function imageDataFromColors(width, height, background, foreground) {
  const data = new Uint8ClampedArray(width * height * 4);
  for (let i = 0; i < width * height; i++) {
    const color = i < width * height / 10 ? foreground : background;
    data.set([...color, 255], i * 4);
  }
  return { data, width, height };
}

test('stretches only the OCR copy of a low-contrast page without moving pixels', () => {
  const source = imageDataFromColors(20, 20, [170, 170, 170], [130, 130, 130]);
  const before = new Uint8ClampedArray(source.data);
  const enhanced = enhanceLowContrastOcrPixels(source);

  assert.ok(enhanced);
  assert.deepEqual(source.data, before);
  assert.deepEqual([...enhanced.slice(0, 4)], [0, 0, 0, 255]);
  assert.deepEqual([...enhanced.slice(-4)], [255, 255, 255, 255]);
});

test('leaves a high-contrast page unchanged to protect faint artwork', () => {
  const source = imageDataFromColors(20, 20, [255, 255, 255], [0, 0, 0]);
  assert.equal(enhanceLowContrastOcrPixels(source), null);
});

test('does not turn a near-uniform page into black pixels', () => {
  const source = imageDataFromColors(20, 20, [245, 245, 245], [239, 239, 239]);
  assert.equal(enhanceLowContrastOcrPixels(source), null);
});
