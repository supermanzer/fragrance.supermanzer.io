export type Verdict = 'likely' | 'maybe' | 'unlikely'
export type Overlap = 'high' | 'medium' | 'low'

const VERDICT_LABELS: Record<Verdict, string> = {
  likely: 'You would likely enjoy this',
  maybe: 'You might enjoy this',
  unlikely: 'This is probably not for you',
}

const VERDICT_CHIPS: Record<Verdict, string> = {
  likely: 'Likely',
  maybe: 'Maybe',
  unlikely: 'Unlikely',
}

const VERDICT_COLORS: Record<Verdict, string> = {
  likely: 'success',
  maybe: 'warning',
  unlikely: 'grey-darken-1',
}

const VERDICT_ICONS: Record<Verdict, string> = {
  likely: 'mdi-thumb-up-outline',
  maybe: 'mdi-help-circle-outline',
  unlikely: 'mdi-thumb-down-outline',
}

const OVERLAP_LABELS: Record<Overlap, string> = {
  high: 'High overlap',
  medium: 'Some overlap',
  low: 'Slight overlap',
}

const OVERLAP_COLORS: Record<Overlap, string> = {
  high: 'warning',
  medium: 'default',
  low: 'default',
}

export function verdictLabel(verdict: Verdict): string {
  return VERDICT_LABELS[verdict]
}

export function verdictChipLabel(verdict: Verdict): string {
  return VERDICT_CHIPS[verdict]
}

export function verdictColor(verdict: Verdict): string {
  return VERDICT_COLORS[verdict]
}

export function verdictIcon(verdict: Verdict): string {
  return VERDICT_ICONS[verdict]
}

export function overlapLabel(overlap: Overlap): string {
  return OVERLAP_LABELS[overlap]
}

export function overlapColor(overlap: Overlap): string {
  return OVERLAP_COLORS[overlap]
}

// Returns the URL only when it is plain http(s); anything else (javascript:, data:, ...)
// is dropped so it can never become an href.
export function safeHttpUrl(url: string | null | undefined): string | null {
  if (!url) return null
  const trimmed = url.trim()
  if (!/^https?:\/\//i.test(trimmed)) return null
  try {
    return new URL(trimmed).href
  } catch {
    return null
  }
}

// Host for display when the URL is not safe to link, or as link text.
export function urlHost(url: string | null | undefined): string {
  if (!url) return ''
  try {
    return new URL(url).host
  } catch {
    return ''
  }
}
