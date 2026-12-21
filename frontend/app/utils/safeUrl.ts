// Only http(s) URLs may become an href; anything else (javascript:, data:) is dropped.
export function safeHttpUrl(url: string | null | undefined): string | null {
  if (!url) return null
  return /^https?:\/\//i.test(url.trim()) ? url.trim() : null
}
