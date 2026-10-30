/**
 * Client for the Rust daemon's settings API (see daemon/src/ipc/api_server.rs).
 *
 * `VITE_API_URL` is empty by default, which is also the shipped configuration:
 * the window is a WebView2 view of the daemon's own assets, so relative paths
 * resolve to the daemon itself and there is no cross-origin request to make.
 * The variable exists only for pointing the dev server at a running daemon.
 *
 * These helpers THROW an ApiError on failure. The previous version returned
 * `null`, which collapsed "daemon not running", "HTTP 404" and "timeout" into
 * one silent undefined value — the settings page then rendered a healthy-looking
 * shell over a dead backend. Callers can now tell the failure kinds apart.
 *
 * Requests are always `no-store`: the daemon rewrites its config file, and a
 * cached status response would report a state that no longer exists.
 */

export const API_BASE = (import.meta.env.VITE_API_URL ?? '').replace(/\/+$/, '')

/** Default budget for a local loopback call. Anything slower is "unreachable". */
const DEFAULT_TIMEOUT_MS = 2500

export class ApiError extends Error {
  /**
   * @param {string} message
   * @param {{ kind?: 'network' | 'timeout' | 'http', status?: number | null }} [meta]
   */
  constructor(message, { kind = 'network', status = null } = {}) {
    super(message)
    this.name = 'ApiError'
    this.kind = kind
    this.status = status
  }

  /** Human-readable explanation for the UI. Never includes a stack trace. */
  get reason() {
    if (this.kind === 'timeout') return 'The daemon did not respond in time.'
    if (this.kind === 'http') {
      if (this.status === 404) return 'The daemon is running but this endpoint is missing.'
      if (this.status >= 500) return 'The daemon returned a server error.'
      return `The daemon rejected the request (HTTP ${this.status}).`
    }
    return 'No daemon is listening on the settings API port.'
  }
}

async function request(path, { method = 'GET', body, timeoutMs = DEFAULT_TIMEOUT_MS } = {}) {
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), timeoutMs)

  try {
    const res = await fetch(`${API_BASE}${path}`, {
      method,
      headers: body === undefined ? undefined : { 'Content-Type': 'application/json' },
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: controller.signal,
      cache: 'no-store',
    })

    if (!res.ok) {
      throw new ApiError(`${method} ${path} failed with HTTP ${res.status}`, {
        kind: 'http',
        status: res.status,
      })
    }

    if (res.status === 204) return null
    return await res.json()
  } catch (err) {
    if (err instanceof ApiError) throw err
    if (err?.name === 'AbortError') {
      throw new ApiError(`${method} ${path} timed out after ${timeoutMs}ms`, { kind: 'timeout' })
    }
    throw new ApiError(`${method} ${path}: ${err?.message ?? 'request failed'}`, { kind: 'network' })
  } finally {
    clearTimeout(timer)
  }
}

/** GET /api/config — full AppConfig as serialised by the daemon. */
export function getConfig() {
  return request('/api/config')
}

/** GET /api/status — daemon/engine/ai-layer liveness. */
export function getStatus() {
  return request('/api/status')
}

/**
 * POST /api/config — partial update.
 * Only the flat keys handled by `update_config` have any effect; anything else
 * is silently ignored by the daemon.
 */
export function saveConfig(patch) {
  return request('/api/config', { method: 'POST', body: patch })
}

/** POST /api/action/{pause|resume}. */
export function sendAction(action) {
  return request(`/api/action/${action}`, { method: 'POST' })
}
