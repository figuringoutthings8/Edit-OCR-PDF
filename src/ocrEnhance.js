// Prepare a coordinate-preserving grayscale OCR view for low-contrast photographed pages.
// The source artwork is never modified; callers use this pixel buffer only during OCR.
export function enhanceLowContrastOcrPixels(imageData) {
  const { data, width, height } = imageData || {};
  if (!data || !width || !height || data.length < width * height * 4) return null;

  const histogram = new Uint32Array(256);
  const pixels = width * height;
  for (let i = 0; i < pixels; i++) {
    const offset = i * 4;
    const luminance = Math.max(0, Math.min(255, Math.round(
      data[offset] * 0.2126 + data[offset + 1] * 0.7152 + data[offset + 2] * 0.0722,
    )));
    histogram[luminance]++;
  }

  const percentile = fraction => {
    const target = Math.floor((pixels - 1) * fraction);
    let sum = 0;
    for (let level = 0; level < histogram.length; level++) {
      sum += histogram[level];
      if (sum > target) return level;
    }
    return 255;
  };
  const low = percentile(0.01);
  const high = percentile(0.99);
  // Leave already high-contrast pages untouched. Aggressive normalization can erase pale
  // stamps and watermarks; the transformed pixels are strictly an OCR input, not page art.
  const contrastRange = high - low;
  if (contrastRange < 20 || contrastRange >= 205) return null;

  const range = contrastRange;
  const enhanced = new Uint8ClampedArray(data.length);
  for (let i = 0; i < pixels; i++) {
    const offset = i * 4;
    const luminance = data[offset] * 0.2126 + data[offset + 1] * 0.7152 + data[offset + 2] * 0.0722;
    const value = Math.max(0, Math.min(255, Math.round((luminance - low) * 255 / range)));
    enhanced[offset] = value;
    enhanced[offset + 1] = value;
    enhanced[offset + 2] = value;
    enhanced[offset + 3] = data[offset + 3];
  }
  return enhanced;
}
