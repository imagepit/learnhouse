/**
 * The file name in a `Content-Disposition` header. `filename*` (RFC 8187)
 * carries Japanese names; `filename` is the plain ASCII stand-in beside it.
 */
export function downloadName(header: string | null, fallback: string): string {
  const value = header ?? ''
  const encoded = value.match(/filename\*=UTF-8''([^;\s]+)/i)?.[1]
  if (encoded) {
    try {
      return decodeURIComponent(encoded)
    } catch {
      // Broken percent-encoding: use the plain name.
    }
  }
  return value.match(/filename="([^"]+)"/i)?.[1] ?? fallback
}
