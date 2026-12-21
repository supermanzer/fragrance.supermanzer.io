// Pure helpers shared by the recommendations A-Z page and the search field.

// Mirrors the server's slug fold (accents stripped, apostrophes dropped, punctuation ignored)
// so the bucket agrees with the name_slug ordering. Digits and symbols-only names go to "#";
// letters the fold cannot reduce to A-Z (for example "Ø") keep their own uppercase letter.
export function letterKey(name: string): string {
  const folded = name
    .normalize('NFKD')
    .replace(/[\u0300-\u036f]/g, '')
    .toLowerCase()
    .replace(/['\u2018\u2019\u02bc`\u00b4]/g, '')
  const match = folded.match(/[\p{L}\p{N}]/u)
  if (!match || /\p{N}/u.test(match[0])) return '#'
  return match[0].toUpperCase()
}

export interface LetterGroup<T> {
  letter: string
  // Unique per group, safe for DOM ids and v-for keys even if a letter recurs non-adjacently.
  id: string
  items: T[]
}

// Consecutive items with the same key share a group; server order is preserved.
export function groupByLetter<T extends { name: string }>(items: readonly T[]): LetterGroup<T>[] {
  const groups: LetterGroup<T>[] = []
  const seen = new Map<string, number>()
  for (const item of items) {
    const letter = letterKey(item.name)
    const last = groups[groups.length - 1]
    if (last && last.letter === letter) {
      last.items.push(item)
    } else {
      const count = (seen.get(letter) ?? 0) + 1
      seen.set(letter, count)
      const base = `letter-${letter === '#' ? 'other' : letter}`
      groups.push({ letter, id: count === 1 ? base : `${base}-${count}`, items: [item] })
    }
  }
  return groups
}

// "14 Nov 2026"
export function formatRunDateShort(iso: string): string {
  return new Date(iso).toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' })
}

// "14 November 2026"
export function formatRunDateLong(iso: string): string {
  return new Date(iso).toLocaleDateString('en-GB', { day: 'numeric', month: 'long', year: 'numeric' })
}

// "Nov 2026"
export function formatMonthYear(iso: string): string {
  return new Date(iso).toLocaleDateString('en-GB', { month: 'short', year: 'numeric' })
}

export function prefersReducedMotion(): boolean {
  return import.meta.client && window.matchMedia('(prefers-reduced-motion: reduce)').matches
}
