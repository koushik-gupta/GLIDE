/**
 * Fuzzy search scorer for the command palette.
 *
 * Tiny, no dependency. Matches: prefix > substring > in-order subsequence.
 */
export function score(q, text) {
  q = q.toLowerCase()
  text = text.toLowerCase()
  if (!q) return 1
  if (text.startsWith(q)) return 100 - text.length
  const i = text.indexOf(q)
  if (i >= 0) return 60 - i
  let qi = 0, s = 0, last = -2
  for (let t = 0; t < text.length && qi < q.length; t++) {
    if (text[t] === q[qi]) {
      s += last === t - 1 ? 3 : 1
      last = t
      qi++
    }
  }
  return qi === q.length ? s : 0
}
