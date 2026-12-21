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

// Visual DOCX must retain Tesseract's actual row/paragraph grouping: inferring rows only
// from each word's ink box can split mixed-case lines into single-word rows and shrink fonts.
export function flattenOcrWordsWithLines(data) {
  if (Array.isArray(data?.words) && data.words.length) {
    return data.words.map(word => {
      const lineId = word.line_num ?? word.line;
      const paragraphId = word.par_num ?? word.paragraph_num;
      return {
        ...word,
        ...(lineId != null ? { __visualLineId: `${word.block_num ?? ''}:${paragraphId ?? ''}:${lineId}` } : {}),
        ...(paragraphId != null ? { __visualParagraphId: `${word.block_num ?? ''}:${paragraphId}` } : {}),
      };
    });
  }
  const words = [];
  (data?.blocks || []).forEach((block, blockIndex) => {
    (block.paragraphs || []).forEach((paragraph, paragraphIndex) => {
      (paragraph.lines || []).forEach((line, lineIndex) => {
        const paragraphId = `${blockIndex}:${paragraphIndex}`;
        const lineId = `${paragraphId}:${lineIndex}`;
        const baseline = line.baseline && [line.baseline.x0, line.baseline.y0, line.baseline.x1, line.baseline.y1].every(Number.isFinite)
          ? { x0: line.baseline.x0, y0: line.baseline.y0, x1: line.baseline.x1, y1: line.baseline.y1 }
          : null;
        (line.words || []).forEach(word => words.push({
          ...word, __visualLineId: lineId, __visualParagraphId: paragraphId,
          ...(baseline ? { __visualBaseline: baseline } : {}),
        }));
      });
    });
  });
  return words;
}
