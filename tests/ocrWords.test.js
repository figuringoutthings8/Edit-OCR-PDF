import test from 'node:test';
import assert from 'node:assert/strict';
import { flattenOcrWords } from '../src/ocrWords.js';

test('reads Tesseract.js 6 words nested under blocks, paragraphs, and lines', () => {
  const word = { text: 'editable', confidence: 96, bbox: { x0: 12, y0: 20, x1: 80, y1: 40 } };
  const actual = flattenOcrWords({ blocks: [{ paragraphs: [{ lines: [{ words: [word] }] }] }] });
  assert.deepEqual(actual, [word]);
});

test('keeps compatibility with flat word results', () => {
  const words = [{ text: 'legacy', confidence: 90, bbox: { x0: 0, y0: 0, x1: 10, y1: 10 } }];
  assert.deepEqual(flattenOcrWords({ words }), words);
});

test('returns an empty array for empty or absent OCR structure', () => {
  assert.deepEqual(flattenOcrWords({}), []);
  assert.deepEqual(flattenOcrWords(null), []);
});
