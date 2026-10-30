/**
 * Join class names, dropping falsy values.
 *
 * Kept deliberately tiny instead of pulling in clsx/tailwind-merge: the
 * primitives in components/ui own their base classes, so callers only ever
 * append, never fight an existing class.
 */
export function cx(...parts) {
  return parts.flat(Infinity).filter(Boolean).join(' ')
}
