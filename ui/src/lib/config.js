// File: ui/src/lib/config.js
/**
 * Config metadata for the GestureFlow settings UI.
 *
 * The daemon's `POST /api/config` handler accepts a fixed set of FLAT keys
 * (sensitivity, camera_index, enable_scroll, enable_media_keys, min_cutoff,
 * beta) while `GET /api/config` returns a NESTED AppConfig. Everything the UI
 * knows about that mapping lives here so screens stay declarative.
 *
 * Keys with no PATCH endpoint (wake_gesture, dead_zone, autostart, show_debug)
 * are rendered read-only from the raw config rather than presenting a control
 * that silently does nothing.
 */

/** Slider bounds, defaults, hints, and display formatting, keyed by PATCH key. */
export const CONFIG_FIELDS = {
  sensitivity: {
    label: 'Pointer Speed (Sensitivity)',
    shortLabel: 'Sensitivity',
    hint: 'Controls how far the cursor travels across the screen per hand movement.',
    unit: '×',
    decimals: 1,
    min: 0.2,
    max: 4.0,
    step: 0.1,
    defaultValue: 1.0,
    format: (v) => `${Number(v).toFixed(1)}×`,
  },
  min_cutoff: {
    label: 'Rest Stability (Min Cutoff)',
    shortLabel: 'Min Cutoff',
    hint: 'Lower values filter out fine hand tremor when holding the cursor still over small buttons.',
    unit: 'Hz',
    decimals: 2,
    min: 0.1,
    max: 5.0,
    step: 0.05,
    defaultValue: 1.0,
    format: (v) => `${Number(v).toFixed(2)} Hz`,
  },
  beta: {
    label: 'Motion Responsiveness (Beta β)',
    shortLabel: 'Beta (β)',
    hint: 'Higher values reduce lag when moving your hand quickly across the screen.',
    unit: '',
    decimals: 4,
    min: 0.0001,
    max: 0.05,
    step: 0.0001,
    defaultValue: 0.007,
    format: (v) => Number(v).toFixed(4),
  },
}

/** Human-readable metadata for all editable PATCH keys (used by SaveBar diff pills). */
export const FIELD_META = {
  sensitivity: {
    label: 'Pointer Speed',
    format: (v) => `${Number(v).toFixed(1)}×`,
  },
  min_cutoff: {
    label: 'Rest Stability',
    format: (v) => `${Number(v).toFixed(2)} Hz`,
  },
  beta: {
    label: 'Responsiveness (β)',
    format: (v) => Number(v).toFixed(4),
  },
  enable_scroll: {
    label: 'Two-Finger Scroll',
    format: (v) => (v ? 'On' : 'Off'),
  },
  enable_media_keys: {
    label: 'Media Shortcuts',
    format: (v) => (v ? 'On' : 'Off'),
  },
  camera_index: {
    label: 'Camera Device',
    format: (v) => `Camera #${v}`,
  },
}

export const EDITABLE_KEYS = [
  'sensitivity',
  'min_cutoff',
  'beta',
  'enable_scroll',
  'enable_media_keys',
  'camera_index',
]

/** Fallback values, matching `AppConfig::default()` in daemon/src/config.rs. */
export const FALLBACK_CONFIG = {
  sensitivity: 1.0,
  min_cutoff: 1.0,
  beta: 0.007,
  enable_scroll: true,
  enable_media_keys: true,
  camera_index: 0,
}

/** The 1€ filter pairs min_cutoff with beta; presets keep them coherent. */
export const SMOOTHER_PRESETS = [
  {
    value: 'precision',
    label: 'Precision',
    summary: 'Maximum tremor damping for hitting small UI icons and text',
    min_cutoff: 0.5,
    beta: 0.003,
  },
  {
    value: 'balanced',
    label: 'Balanced',
    summary: 'Recommended everyday balance between steady aim and low lag',
    min_cutoff: 1.0,
    beta: 0.007,
  },
  {
    value: 'gaming',
    label: 'Dynamic',
    summary: 'Faster acceleration ramp with moderate stabilization at rest',
    min_cutoff: 1.5,
    beta: 0.01,
  },
  {
    value: 'responsive',
    label: 'Direct',
    summary: 'Minimal smoothing for instant, raw 1:1 hand tracking',
    min_cutoff: 2.0,
    beta: 0.015,
  },
]

/**
 * f32 round-trip guard.
 *
 * The daemon stores f32, so an input of 1.2 comes back as 1.2000000476837158.
 * Quantising on read keeps the "has the user changed this?" comparison exact —
 * without it the save bar would report unsaved changes forever.
 */
function round(value, decimals) {
  return typeof value === 'number' && Number.isFinite(value)
    ? Number(value.toFixed(decimals))
    : value
}

/** Nested AppConfig → flat editable draft. */
export function configToDraft(config) {
  const draft = { ...FALLBACK_CONFIG }
  if (!config) return draft

  if (config.gesture) {
    draft.sensitivity = round(
      config.gesture.sensitivity ?? FALLBACK_CONFIG.sensitivity,
      CONFIG_FIELDS.sensitivity.decimals,
    )
    if (typeof config.gesture.enable_scroll === 'boolean') {
      draft.enable_scroll = config.gesture.enable_scroll
    }
    if (typeof config.gesture.enable_media_keys === 'boolean') {
      draft.enable_media_keys = config.gesture.enable_media_keys
    }
  }
  if (config.smoother) {
    draft.min_cutoff = round(
      config.smoother.min_cutoff ?? FALLBACK_CONFIG.min_cutoff,
      CONFIG_FIELDS.min_cutoff.decimals,
    )
    draft.beta = round(
      config.smoother.beta ?? FALLBACK_CONFIG.beta,
      CONFIG_FIELDS.beta.decimals,
    )
  }
  if (typeof config.camera_index === 'number') {
    draft.camera_index = config.camera_index
  }

  return draft
}

/**
 * Quantise a value to the precision its field is displayed with.
 */
export function quantize(key, value) {
  const field = CONFIG_FIELDS[key]
  if (!field || typeof value !== 'number') return value
  return round(value, field.decimals)
}

/** Keys whose value differs between the saved baseline and the draft. */
export function diffKeys(baseline, draft) {
  if (!baseline || !draft) return []
  return EDITABLE_KEYS.filter((key) => baseline[key] !== draft[key])
}

/** Build the partial PATCH body from the dirty keys only. */
export function draftToPatch(draft, keys) {
  const patch = {}
  for (const key of keys) patch[key] = draft[key]
  return patch
}

/**
 * Which smoother preset (if any) matches the current values, so the segmented
 * control reflects the real filter state rather than a remembered label.
 */
export function matchPreset(draft) {
  if (!draft) return null
  return (
    SMOOTHER_PRESETS.find(
      (p) =>
        round(p.min_cutoff, 2) === round(draft.min_cutoff, 2) &&
        round(p.beta, 4) === round(draft.beta, 4),
    )?.value ?? null
  )
}