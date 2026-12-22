export function isConversionServerLimitError(message) {
  return /\bconversion exceeded the \d+-second server limit\b/i.test(String(message ?? ''));
}
