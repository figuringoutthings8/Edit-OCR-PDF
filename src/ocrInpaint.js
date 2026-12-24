let openCvPromise;

export async function loadOpenCv() {
  if (!openCvPromise) {
    openCvPromise = import('@techstark/opencv-js').then(async module => {
      let cv = module.default ?? module;
      if (cv instanceof Promise) cv = await cv;
      if (!cv.Mat) {
        await new Promise((resolve, reject) => {
          const timer = setTimeout(() => reject(new Error('OpenCV.js did not initialize.')), 30_000);
          cv.onRuntimeInitialized = () => { clearTimeout(timer); resolve(); };
          cv.onAbort = () => { clearTimeout(timer); reject(new Error('OpenCV.js failed to initialize.')); };
        });
      }
      if (typeof cv.inpaint !== 'function') throw new Error('This OpenCV.js build does not include image inpainting.');
      return cv;
    }).catch(error => {
      openCvPromise = null;
      throw error;
    });
  }
  return openCvPromise;
}

/** Remove OCR glyphs from an RGBA page using OpenCV's Telea inpainting, not flat fill. */
export function inpaintMaskedPage(cv, width, height, sourcePixels, maskPixels, radius = 3) {
  let left = width; let top = height; let right = -1; let bottom = -1;
  for (let y = 0; y < height; y++) for (let x = 0; x < width; x++) {
    if (!maskPixels[y * width + x]) continue;
    left = Math.min(left, x); top = Math.min(top, y);
    right = Math.max(right, x); bottom = Math.max(bottom, y);
  }
  if (right < left || bottom < top) return new Uint8ClampedArray(sourcePixels);

  // Process only the OCR-covered region plus context. A full-page RGBA inpaint can use
  // hundreds of megabytes on a high-resolution scan; cropping keeps browser jobs bounded.
  const margin = Math.max(5, Math.ceil(radius + 2));
  left = Math.max(0, left - margin); top = Math.max(0, top - margin);
  right = Math.min(width - 1, right + margin); bottom = Math.min(height - 1, bottom + margin);
  const roiWidth = right - left + 1; const roiHeight = bottom - top + 1;
  const rgba = new cv.Mat(roiHeight, roiWidth, cv.CV_8UC4);
  const rgb = new cv.Mat();
  const mask = new cv.Mat(roiHeight, roiWidth, cv.CV_8UC1);
  const expandedMask = new cv.Mat();
  const kernel = cv.getStructuringElement(cv.MORPH_ELLIPSE, new cv.Size(3, 3));
  const cleanRgb = new cv.Mat();
  const cleanRgba = new cv.Mat();
  try {
    for (let y = 0; y < roiHeight; y++) {
      const sourceStart = ((top + y) * width + left) * 4;
      const sourceEnd = sourceStart + roiWidth * 4;
      rgba.data.set(sourcePixels.subarray(sourceStart, sourceEnd), y * roiWidth * 4);
      mask.data.set(maskPixels.subarray((top + y) * width + left, (top + y) * width + right + 1), y * roiWidth);
    }
    cv.cvtColor(rgba, rgb, cv.COLOR_RGBA2RGB);
    // A one-pixel expansion catches gray antialias fringes that otherwise read as a shadow.
    cv.dilate(mask, expandedMask, kernel, new cv.Point(-1, -1), 1);
    cv.inpaint(rgb, expandedMask, cleanRgb, radius, cv.INPAINT_TELEA);
    cv.cvtColor(cleanRgb, cleanRgba, cv.COLOR_RGB2RGBA);
    const output = new Uint8ClampedArray(sourcePixels);
    for (let y = 0; y < roiHeight; y++) {
      const targetStart = ((top + y) * width + left) * 4;
      output.set(cleanRgba.data.subarray(y * roiWidth * 4, (y + 1) * roiWidth * 4), targetStart);
    }
    return output;
  } finally {
    rgba.delete(); rgb.delete(); mask.delete(); expandedMask.delete(); kernel.delete();
    cleanRgb.delete(); cleanRgba.delete();
  }
}
