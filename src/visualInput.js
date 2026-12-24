const LOCAL_VISUAL_EXTENSIONS = new Set([
  'pdf', 'png', 'jpg', 'jpeg', 'webp', 'tif', 'tiff', 'bmp', 'txt', 'md',
]);

export function isBrowserVisualInput(filename) {
  const extension = String(filename ?? '').trim().toLowerCase().split('.').pop();
  return LOCAL_VISUAL_EXTENSIONS.has(extension);
}

export function browserVisualInputError(filename) {
  const extension = String(filename ?? '').trim().toLowerCase().split('.').pop();
  const documentType = ['doc', 'docx', 'odt', 'rtf', 'ppt', 'pptx', 'odp', 'xls', 'xlsx', 'ods', 'csv'].includes(extension);
  if (documentType) {
    return new Error('Browser mode cannot render DOCX or other Office files while preserving their original page layout. Open Engine settings, configure your self-hosted server URL, test the connection, then choose “Use my server.” For local processing, upload a PDF, image, TXT, or MD file.');
  }
  return new Error('This file type is not supported for local visual Word conversion. Upload a PDF, image, TXT, or MD file, or use a self-hosted conversion engine.');
}
