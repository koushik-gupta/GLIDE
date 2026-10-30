// File: ui/src/lib/gestures.js
/**
 * The gesture catalogue, as configuration tells it.
 *
 * Two facts drive the shape of this list:
 *
 *   1. Only two gestures have a config switch (`enable_scroll`,
 *      `enable_media_keys`). The rest are recognised unconditionally — the
 *      classifier has no on/off per pose. So `configKey` is null for them and
 *      the UI shows a state, never a toggle it cannot honour.
 *   2. Two of the six are not implemented. They are listed because the
 *      landmark data supports them, and marked Planned rather than hidden:
 *      a roadmap item the user can see is worth more than a surprise later.
 */

/** Which config key gates a gesture, or null if it is always recognised. */
export const GESTURES = [
  {
    id: 'point',
    name: 'Point',
    action: 'Move cursor',
    configKey: null,
    state: 'shipped',
    rule: 'Index extended, others curled. Fingertip drives the cursor; the reach is relative, so the hand can be repositioned without the pointer jumping.',
  },
  {
    id: 'pinch',
    name: 'Pinch',
    action: 'Click and drag',
    configKey: null,
    state: 'shipped',
    rule: 'Thumb tip 4 meets index tip 8. Contact fires a left click; holding contact keeps the button down.',
  },
  {
    id: 'grab',
    name: 'Grab',
    action: 'Clutch / suppress',
    configKey: null,
    state: 'shipped',
    rule: 'All five fingers close. While the grip holds, cursor movement is suppressed so the arm can rest.',
  },
  {
    id: 'scroll',
    name: 'Two-finger scroll',
    action: 'Smooth scroll',
    configKey: 'enable_scroll',
    state: 'shipped',
    rule: 'Index and middle extended and parallel. Vertical travel sets scroll velocity, so a slow drag scrolls a little.',
  },
  {
    id: 'media',
    name: 'Media keys',
    action: 'Play / pause',
    configKey: 'enable_media_keys',
    state: 'shipped',
    rule: 'Three fingers down, then up, mapped to the system media transport key.',
  },
  {
    id: 'zoom',
    name: 'Pinch spread',
    action: 'Zoom',
    configKey: null,
    state: 'planned',
    rule: 'Both hands pinching, moved apart. Needs dual-hand tracking, which the current build has disabled.',
  },
  {
    id: 'fist',
    name: 'Fist',
    action: 'Context menu',
    configKey: null,
    state: 'planned',
    rule: 'Fingers fully folded so the knuckles define the grip. Waiting on the safety engine rules.',
  },
]

/** Gestures that a config key can turn off. */
export const SWITCHABLE = GESTURES.filter((g) => g.configKey !== null)

/** How many gestures are actually armed, given a config draft. */
export function enabledCount(draft) {
  if (!draft) return 0
  return GESTURES.filter((g) => g.configKey === null || draft[g.configKey] !== false).length
}

/**
 * Operating-mode presets.
 *
 * Each writes a whole correlated group: sensitivity, and the 1€ filter's
 * cutoff and speed coefficient.
 */
export const MODES = [
  {
    id: 'windows',
    label: 'Windows',
    detail: '0.4× · gentle',
    sensitivity: 0.4,
    min_cutoff: 0.3,
    beta: 0.0015,
  },
  {
    id: 'silent',
    label: 'Silent',
    detail: '0.6× · precision',
    sensitivity: 0.6,
    min_cutoff: 0.5,
    beta: 0.003,
  },
  {
    id: 'balanced',
    label: 'Balanced',
    detail: '1.0× · default',
    sensitivity: 1.0,
    min_cutoff: 1.0,
    beta: 0.007,
  },
  {
    id: 'turbo',
    label: 'Turbo',
    detail: '2.4× · responsive',
    sensitivity: 2.4,
    min_cutoff: 2.0,
    beta: 0.018,
  },
  {
    id: 'custom',
    label: 'Manual',
    detail: 'custom tuning',
    values: null,
  },
]

/** Which preset the current draft matches, or 'custom'. */
export function matchMode(draft) {
  if (!draft) return 'custom'
  const hit = MODES.find(
    (mode) =>
      mode.values !== null &&
      Math.abs(mode.sensitivity - draft.sensitivity) < 1e-6 &&
      Math.abs(mode.min_cutoff - draft.min_cutoff) < 1e-6 &&
      Math.abs(mode.beta - draft.beta) < 1e-6,
  )
  return hit?.id ?? 'custom'
}

/** The values a preset writes, without its presentation keys. */
export function modeValues(mode) {
  if (!mode || mode.values === null) return null
  return {
    sensitivity: mode.sensitivity,
    min_cutoff: mode.min_cutoff,
    beta: mode.beta,
  }
}