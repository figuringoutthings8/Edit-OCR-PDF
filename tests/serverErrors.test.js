import test from 'node:test';
import assert from 'node:assert/strict';
import { isConversionServerLimitError } from '../src/serverErrors.js';

test('recognizes the backend job-timeout response for local visual-DOCX fallback', () => {
  assert.equal(isConversionServerLimitError('Conversion exceeded the 180-second server limit.'), true);
  assert.equal(isConversionServerLimitError('conversion exceeded the 90-second server limit'), true);
});

test('does not classify unrelated server errors as conversion timeouts', () => {
  assert.equal(isConversionServerLimitError('The server returned HTTP 422.'), false);
  assert.equal(isConversionServerLimitError('Conversion exceeded this file size limit.'), false);
  assert.equal(isConversionServerLimitError(null), false);
});
