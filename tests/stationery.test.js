import test from 'node:test';
import assert from 'node:assert/strict';
import { unzipSync } from 'fflate';
import { groupStationeryLines, makeStationeryDocx } from '../src/stationery.js';

const onePixelPng = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/RZsAAAAASUVORK5CYII=', 'base64');

test('groups OCR words by line and only suggests removal for central body rows', () => {
  const lines = groupStationeryLines([
    { text: 'Hotel', lineIndex: 0, bbox: { x0: 20, y0: 8, x1: 50, y1: 20 } },
    { text: 'View', lineIndex: 0, bbox: { x0: 54, y0: 8, x1: 80, y1: 20 } },
    { text: 'Please', lineIndex: 1, bbox: { x0: 25, y0: 220, x1: 70, y1: 240 } },
    { text: 'approve', lineIndex: 1, bbox: { x0: 74, y0: 220, x1: 130, y1: 240 } },
    { text: 'Signature', lineIndex: 2, bbox: { x0: 60, y0: 965, x1: 130, y1: 990 } },
  ], 1000);
  assert.equal(lines.length, 3);
  assert.equal(lines[0].text, 'Hotel View');
  assert.equal(lines[0].suggestedRemove, false);
  assert.equal(lines[1].text, 'Please approve');
  assert.equal(lines[1].suggestedRemove, true);
  assert.equal(lines[2].suggestedRemove, false);
});

test('builds a Word stationery layer as one full-page image behind text', async () => {
  const blob = await makeStationeryDocx([{
    cleanedImage: new Blob([onePixelPng], { type: 'image/png' }),
    pageWidthPt: 592,
    pageHeightPt: 826,
  }]);
  const archive = unzipSync(new Uint8Array(await blob.arrayBuffer()));
  const xml = new TextDecoder().decode(archive['word/document.xml']);
  assert.match(xml, /<wp:anchor[^>]+behindDoc="1"/);
  assert.match(xml, /<wp:positionH relativeFrom="page"><wp:posOffset>0<\/wp:posOffset><\/wp:positionH>/);
  assert.match(xml, /<w:pgSz[^>]+w="11840"[^>]+h="16520"/);
  assert.equal((xml.match(/<wp:anchor/g) || []).length, 1);
});
