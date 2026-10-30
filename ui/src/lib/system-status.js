/**
 * Shared daemon status + config store.
 *
 * One poller for the whole app. The nav's connection chip and the settings page
 * read the same snapshot, so they can never disagree, and only one 4s interval
 * runs no matter how many components subscribe.
 *
 * Built on useSyncExternalStore rather than context: the data is genuinely
 * global, lives outside React, and needs no provider or re-render cascade.
 */

import { useSyncExternalStore } from 'react'
import { ApiError, getConfig, getStatus, saveConfig, sendAction } from './api'
import { configToDraft, diffKeys, draftToPatch, quantize } from './config'

const POLL_MS = 4000

/** @typedef {'loading' | 'online' | 'offline'} Phase */
/** @typedef {'online' | 'offline' | 'unknown'} ServiceState */

const INITIAL = Object.freeze({
  /** Connection to the daemon itself. */
  phase: /** @type {Phase} */ ('loading'),
  /** Last /api/status payload. */
  status: null,
  /** Last /api/config payload, verbatim. */
  config: null,
  /** Editable draft the controls bind to. */
  draft: null,
  /** Draft as last read from / saved to the daemon. */
  baseline: null,
  /** Keys where draft !== baseline. */
  dirtyKeys: [],
  /** Last connection error, or null. */
  error: null,
  /** Epoch ms of the last successful poll. */
  lastSuccessAt: null,
  /** A background refresh is in flight. */
  refreshing: false,
  /** 'idle' | 'saving' | 'saved' | 'error' */
  saveState: 'idle',
  saveError: null,
  /** Which action button is in flight, or null. */
  pendingAction: null,
})

let snapshot = INITIAL
const listeners = new Set()
let timer = null
let inFlight = null

function set(patch) {
  snapshot = Object.freeze({ ...snapshot, ...patch })
  for (const listener of listeners) listener()
}

/**
 * Normalise a service flag into three states.
 *
 * The daemon currently answers `"engine": "unknown"` because the IPC liveness
 * probe is unimplemented. Reporting that as "offline" would be a lie, and
 * reporting it as "online" would be a different lie, so it gets its own state
 * and the UI renders it amber.
 *
 * @returns {ServiceState}
 */
export function serviceState(value) {
  if (value === true || value === 'alive' || value === 'running' || value === 'online') return 'online'
  if (value === false || value === 'dead' || value === 'offline' || value === 'stopped') return 'offline'
  return 'unknown'
}

async function load({ initial = false } = {}) {
  if (inFlight) return inFlight

  if (!initial) set({ refreshing: true })

  inFlight = (async () => {
    try {
      // allSettled, not all: a reachable daemon that 404s one endpoint is still
      // reachable, and should not be reported as "offline".
      const [statusRes, configRes] = await Promise.allSettled([getStatus(), getConfig()])

      if (statusRes.status === 'rejected') throw statusRes.reason

      const config = configRes.status === 'fulfilled' ? configRes.value : null

      const patch = {
        phase: /** @type {Phase} */ ('online'),
        status: statusRes.value,
        error: null,
        lastSuccessAt: Date.now(),
        refreshing: false,
      }

      if (config) {
        patch.config = config
        const baseline = configToDraft(config)

        if (snapshot.dirtyKeys.length === 0) {
          // Nothing pending: track the daemon exactly.
          patch.baseline = baseline
          patch.draft = baseline
        } else {
          // Unsaved edits win — never clobber them with a background poll.
          // Re-diff against the fresh baseline so a value the daemon changed to
          // match the draft stops reporting as dirty.
          patch.baseline = baseline
          patch.dirtyKeys = diffKeys(baseline, snapshot.draft)
        }
      }

      set(patch)
    } catch (err) {
      set({
        phase: /** @type {Phase} */ ('offline'),
        error: err instanceof ApiError ? err : new ApiError(String(err?.message ?? err)),
        refreshing: false,
      })
    } finally {
      inFlight = null
    }
  })()

  return inFlight
}

function subscribe(listener) {
  listeners.add(listener)

  if (!timer) {
    load({ initial: true })
    timer = setInterval(() => {
      // A hidden tab does not need a status poll; the next visible tick catches up.
      if (typeof document === 'undefined' || !document.hidden) load()
    }, POLL_MS)
  }

  return () => {
    listeners.delete(listener)
    if (listeners.size === 0 && timer) {
      clearInterval(timer)
      timer = null
    }
  }
}

const getSnapshot = () => snapshot
const getServerSnapshot = () => INITIAL

/** Read the live daemon status + config draft. */
export function useSystemStatus() {
  return useSyncExternalStore(subscribe, getSnapshot, getServerSnapshot)
}

/** Force an immediate poll (used by the Retry button). */
export function refresh() {
  return load()
}

/** Update one editable config key in the draft. */
export function setDraftValue(key, value) {
  if (!snapshot.draft) return
  const draft = { ...snapshot.draft, [key]: quantize(key, value) }
  set({
    draft,
    dirtyKeys: diffKeys(snapshot.baseline, draft),
    // Editing after a save should not leave a stale "Saved" confirmation up.
    saveState: snapshot.saveState === 'saved' ? 'idle' : snapshot.saveState,
  })
}

/** Apply several keys at once (used by the smoother presets). */
export function setDraftValues(values) {
  if (!snapshot.draft) return
  const draft = { ...snapshot.draft }
  for (const [key, value] of Object.entries(values)) draft[key] = quantize(key, value)
  set({
    draft,
    dirtyKeys: diffKeys(snapshot.baseline, draft),
    saveState: snapshot.saveState === 'saved' ? 'idle' : snapshot.saveState,
  })
}

/** Throw away unsaved edits. */
export function discardDraft() {
  if (!snapshot.baseline) return
  set({ draft: snapshot.baseline, dirtyKeys: [], saveState: 'idle', saveError: null })
}

/** Persist only the changed keys, then re-read the authoritative config. */
export async function saveDraft() {
  const keys = snapshot.dirtyKeys
  if (!snapshot.draft || keys.length === 0 || snapshot.saveState === 'saving') return

  set({ saveState: 'saving', saveError: null })

  try {
    await saveConfig(draftToPatch(snapshot.draft, keys))
    const config = await getConfig()
    const baseline = configToDraft(config)
    set({
      config,
      baseline,
      draft: baseline,
      dirtyKeys: [],
      saveState: 'saved',
      saveError: null,
      lastSuccessAt: Date.now(),
    })
    setTimeout(() => {
      if (snapshot.saveState === 'saved') set({ saveState: 'idle' })
    }, 2400)
  } catch (err) {
    set({
      saveState: 'error',
      saveError: err instanceof ApiError ? err : new ApiError(String(err?.message ?? err)),
    })
  }
}

/** Trigger pause / resume on the engine. */
export async function runAction(action) {
  set({ pendingAction: action })
  try {
    await sendAction(action)
    await load()
  } catch (err) {
    set({ error: err instanceof ApiError ? err : new ApiError(String(err?.message ?? err)) })
  } finally {
    set({ pendingAction: null })
  }
}
