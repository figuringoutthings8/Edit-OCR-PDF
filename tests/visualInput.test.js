import test from 'node:test';
import assert from 'node:assert/strict';
import { browserVisualInputError, isBrowserVisualInput } from '../src/visualInput.js';

test('recognizes only the document types supported by local visual Word conversion', () => {
  for (const file of ['scan.PDF', 'photo.jpeg', 'photo.TIFF', 'letter.txt', 'notes.MD']) {
    assert.equal(isBrowserVisualInput(file), true, file);
  }
  for (const file of ['letter.docx', 'letter.odt', 'slides.pptx', 'table.xlsx', 'unknown.bin', '']) {
    assert.equal(isBrowserVisualInput(file), false, file);
  }
});

test('explains how to use an Office document when browser conversion cannot preserve its layout', () => {
  const error = browserVisualInputError('letter.DOCX');
  assert.match(error.message, /cannot render DOCX or other Office files/i);
  assert.match(error.message, /Engine settings/i);
  assert.match(error.message, /test the connection/i);
  assert.match(error.message, /PDF, image, TXT, or MD/i);
});
