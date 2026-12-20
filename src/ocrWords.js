// Tesseract.js 6 returns words nested under blocks → paragraphs → lines.
// Keep support for flat word arrays as older versions and some mocks use them.
export function flattenOcrWords(data) {
  if (Array.isArray(data?.words) && data.words.length) return data.words;
  const words = [];
  for (const block of data?.blocks || []) {
    for (const paragraph of block.paragraphs || []) {
      for (const line of paragraph.lines || []) {
        for (const word of line.words || []) words.push(word);
      }
    }
  }
  return words;
}
