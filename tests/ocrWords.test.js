import test from 'node:test';
import assert from 'node:assert/strict';
import { flattenOcrWords, flattenOcrWordsWithLines } from '../src/ocrWords.js';

test('reads Tesseract.js 6 words nested under blocks, paragraphs, and lines', () => {
  const word = { text: 'editable', confidence: 96, bbox: { x0: 12, y0: 20, x1: 80, y1: 40 } };
  const actual = flattenOcrWords({ blocks: [{ paragraphs: [{ lines: [{ words: [word] }] }] }] });
  assert.deepEqual(actual, [word]);
});

test('retains OCR line and paragraph ids for visual layout sizing', () => {
  const first = { text: 'Long', confidence: 96, bbox: { x0: 10, y0: 20, x1: 40, y1: 40 } };
  const second = { text: 'line', confidence: 96, bbox: { x0: 45, y0: 21, x1: 70, y1: 39 } };
  const next = { text: 'Next', confidence: 96, bbox: { x0: 10, y0: 60, x1: 40, y1: 80 } };
  const words = flattenOcrWordsWithLines({ blocks: [{ paragraphs: [{ lines: [
    { baseline: { x0: 0, y0: 39, x1: 100, y1: 41 }, words: [first, second] },
    { baseline: { x0: 0, y0: 79, x1: 100, y1: 81 }, words: [next] },
  ] }] }] });
  assert.deepEqual(words.map(word => word.text), ['Long', 'line', 'Next']);
  assert.equal(words[0].__visualLineId, words[1].__visualLineId);
  assert.notEqual(words[0].__visualLineId, words[2].__visualLineId);
  assert.equal(words[0].__visualParagraphId, words[2].__visualParagraphId);
  assert.deepEqual(words[0].__visualBaseline, { x0: 0, y0: 39, x1: 100, y1: 41 });

  const flat = flattenOcrWordsWithLines({ words: [
    { text: 'Same', block_num: 1, par_num: 2, line_num: 3 },
    { text: 'row', block_num: 1, par_num: 2, line_num: 3 },
    { text: 'Other', block_num: 1, par_num: 3, line_num: 4 },
  ] });
  assert.equal(flat[0].__visualLineId, flat[1].__visualLineId);
  assert.notEqual(flat[0].__visualLineId, flat[2].__visualLineId);
  assert.notEqual(flat[0].__visualParagraphId, flat[2].__visualParagraphId);
});

test('keeps compatibility with flat word results', () => {
  const words = [{ text: 'legacy', confidence: 90, bbox: { x0: 0, y0: 0, x1: 10, y1: 10 } }];
  assert.deepEqual(flattenOcrWords({ words }), words);
});

test('returns an empty array for empty or absent OCR structure', () => {
  assert.deepEqual(flattenOcrWords({}), []);
  assert.deepEqual(flattenOcrWords(null), []);
});
