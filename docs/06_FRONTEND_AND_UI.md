# 06 — Frontend and UI Architecture
## Design System, Pages, Calibration, Onboarding, Accessibility, Privacy

> **Document class: UI design baseline.** The maintained implementation is React/Vite served by the Rust daemon, not the historical Next.js structure described in parts of this document. The UI polls daemon REST endpoints but does not yet expose verified AI/core telemetry. See the [audit report](./GESTUREFLOW_FULL_AUDIT_REPORT.md). Phase 0 documentation review was closed on 2026-10-28.

**Status:** 🔧 IN PROGRESS (UI currently broken — see BUG-004)  
**Last updated:** 2026-10-04  
**Audience:** UI/Frontend Engineers, Designers  
**Related docs:** [02_SYSTEM_ARCHITECTURE](./02_SYSTEM_ARCHITECTURE.md) · [09_ROADMAP_AND_PHASES](./09_ROADMAP_AND_PHASES.md)

---

## 1. Technology Stack

| Technology | Version | Purpose |
|---|---|---|
| Next.js (App Router) | 16.x | UI framework, routing, static export |
| Tailwind CSS | v4 | Design system + utility-first styling |
| TypeScript | 5.x | Type safety across all components |
| Lucide React | latest | Icon system (consistent, minimal) |
| Geist Sans | — | Primary UI typography |
| Geist Mono | — | Data / technical value typography |
| Canvas 2D API | browser native | Gesture illustrations, live tracking overlay |
| Next.js Static Export | — | `next export` → `ui/out/` served by Rust daemon |

**Build command:** `npm run build` (inside `ui/`)  
**Output:** `ui/out/` (static HTML/CSS/JS)  
**Served by:** Rust Axum daemon at `127.0.0.1:8787`

---

## 2. CRITICAL BUG: BUG-004 (Fix Before Anything Else)

**Problem:** `ui/app/globals.css` contains `@import url(...)` statements inside a Tailwind CSS `@layer` block or after other CSS rules. PostCSS processes CSS files by resolving all `@import` statements **first**, before any other rules. Placing `@import` inside a block or after rules is invalid CSS and causes the PostCSS/Tailwind v4 build to fail with a parse error.

**Fix:**
```css
/* WRONG — @import inside a block */
@layer base {
  @import url('https://fonts.googleapis.com/css2?family=Geist:wght@400;500;600&display=swap');
}

/* CORRECT — @import at the very top of the file, before everything */
@import url('https://fonts.googleapis.com/css2?family=Geist:wght@400;500;600&display=swap');

@layer base {
  /* other base styles here */
}
```

Move ALL `@import url(...)` statements to the very first lines of `globals.css`, before any `@layer`, `@theme`, or other CSS declarations.

---

## 3. Design System

GestureFlow's UI uses a dark, minimal, technical aesthetic. The design principle is: the UI exists to serve the gesture system, not to be a showcase. It should feel like a professional tool, not a consumer app.

### 3.1 Colour Palette

```css
/* In globals.css or @theme block */
:root {
  --void:    #0A0A0B;  /* Page background — deepest dark */
  --base:    #0F0F10;  /* Section background */
  --surface: #141415;  /* Card / panel background */
  --overlay: #1E1E1F;  /* Input backgrounds, hover layers */
  --border:  #2A2A2B;  /* Subtle dividers */
  --ink:     #EEECEA;  /* Primary text — warm white */
  --dim:     #9B9896;  /* Secondary text */
  --faint:   #5C5A58;  /* Tertiary text, labels */
  --signal:  #2563EB;  /* Primary accent — cobalt blue */
  --signal-hover: #1D4ED8; /* Accent hover state */
  --ok:      #16A34A;  /* Success — green */
  --warn:    #D97706;  /* Warning — amber */
  --err:     #DC2626;  /* Error — red */
  --err-bg:  #1C1010;  /* Error background tint */
}
```

**Rules:**
- No gradients on UI elements (gradients are used only in decorative hero/canvas areas)
- No emojis in the functional UI
- Do not use shadcn defaults without modification — they don't match the design system
- Minimum text contrast: 4.5:1 against background (WCAG 2.1 AA)

### 3.2 Typography

```css
body {
  font-family: 'Geist Sans', -apple-system, BlinkMacSystemFont, sans-serif;
  font-size: 14px;
  line-height: 1.5;
  color: var(--ink);
  background: var(--void);
}

.mono, code, [data-value] {
  font-family: 'Geist Mono', 'Fira Code', monospace;
}
```

| Style | Usage |
|---|---|
| 12px / dim | Labels, metadata, secondary info |
| 14px / ink | Body text, descriptions |
| 16px / ink / medium | Card titles, UI labels |
| 20px / ink / semibold | Section headings |
| 32px / ink / bold | Page headings |
| Geist Mono | FPS readings, latency values, port numbers, code snippets |

### 3.3 Spacing Scale (8px base)

```
4px   — tight (icon padding)
8px   — small (component internal)
12px  — medium-small (between related elements)
16px  — medium (standard padding)
24px  — medium-large (between sections)
32px  — large (page sections)
48px  — xl (hero spacing)
```

### 3.4 Component Patterns

**Card:**
```css
.card {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 16px;
}
```

**Status badge:**
```css
.badge-ok   { color: var(--ok);   background: rgba(22, 163, 74, 0.1); }
.badge-err  { color: var(--err);  background: rgba(220, 38, 38, 0.1); }
.badge-warn { color: var(--warn); background: rgba(217, 119, 6, 0.1); }
```

---

## 4. Page Structure

### 4.1 Route Map

| Route | File | Status | Purpose |
|---|---|---|---|
| `/` | `app/page.js` | Exists (build broken) | Product landing / hero with gesture illustrations |
| `/gestures` | `app/gestures/page.js` | Exists (build broken) | Gesture lab — interactive demonstrations |
| `/playground` | `app/playground/page.js` | Exists (build broken) | Spatial drag + drop demo |
| `/system` | `app/system/page.js` | Exists (build broken) | Settings panel + system status |
| `/onboarding` | `app/onboarding/page.js` | PLANNED Phase 9 | First-run gesture tutorial |
| `/calibration` | `app/calibration/page.js` | PLANNED Phase 6 | Calibration wizard |

### 4.2 `/` — Landing / Hero

The landing page is the first thing a user sees on installation. It must communicate:
- What GestureFlow does in one sentence
- The 4 primary gestures in visual form
- A single call to action: "Get Started" → `/onboarding`

**Current implementation:** Animated hand canvas with gesture demonstrations. Must add: live status widget showing whether the system is running, quick-start link to onboarding.

### 4.3 `/system` — Settings and Status

The system page provides:
- **Status panel:** Current system state (INACTIVE/ACTIVE/TRACKING), FPS, latency, camera name
- **Configuration panel:** Sensitivity, dominant hand, filter parameters, enabled gestures
- **Action buttons:** Start, Stop, Pause, Open Calibration

**API calls this page makes to the Rust daemon:**
```javascript
// Fetch current config
GET 127.0.0.1:8787/api/config
→ { version, gesture: { sensitivity, ... }, smoother: { min_cutoff, beta }, ... }

// Update config
POST 127.0.0.1:8787/api/config
body: { gesture: { sensitivity: 1.5 } }

// Get status
GET 127.0.0.1:8787/api/status
→ { state: "ACTIVE", fps: 28.4, latency_ms: 62, camera: "Integrated Webcam" }

// Control actions
POST 127.0.0.1:8787/api/action/pause
POST 127.0.0.1:8787/api/action/resume
```

**Known issue:** The current system page has `null` checks but no error state handling for when the daemon is unreachable. Must add: loading states, network error banners, retry logic.

---

## 5. Gesture Lab (`/gestures`)

The gesture lab shows all available gestures with interactive demonstrations.

### 5.1 Illustration Requirements

Each gesture card must show:
1. **Visual pose** — canvas-drawn hand in the gesture shape
2. **Label** — gesture name in monospace
3. **Action** — what this gesture does in the system
4. **Animation** — subtle animation demonstrating the gesture motion

### 5.2 Canvas Implementation Notes

The gesture illustrations use the Canvas 2D API (`TrackingCanvas.jsx`). Current implementation:
- Draws hand skeleton from pre-defined landmark coordinates (NOT from live MediaPipe data)
- Animates with requestAnimationFrame + idle wobble effect
- Each gesture has a hardcoded set of landmark coordinates representing the pose

**Future enhancement (Phase 9 / Onboarding):** The canvas should accept live normalised landmark data from the Python AI layer and render the user's actual hand pose alongside the demonstration pose. This requires:
- A WebSocket connection from the Next.js UI to the Rust daemon
- The Rust daemon forwarding landmark data from Python (via the IPC bus or a separate port)
- This is a privacy consideration — landmarks are acceptable to forward, pixel data is not

### 5.3 No Live Camera in UI

The UI does NOT display a live camera feed. This is a hard privacy boundary. The camera stream never leaves the Python process. Only normalised landmark coordinates (mathematical abstractions, not video) may be transmitted to the UI for visualisation.

---

## 6. Calibration Wizard (`/calibration`) — Phase 6

### 6.1 Wizard Flow

```
Step 1: CAMERA CHECK
  "Hold your hand in front of the camera"
  → Live landmark detection status: [Detected / Not detected]
  → Once detected: estimate active region bounding box
  → "Great! Your hand is detected."
  → [Next]

Step 2: PALM SIZE CALIBRATION
  "Open and close your hand once"
  → System measures average palm_size across 30 frames
  → Sets pinch threshold = palm_size × 0.12
  → "Calibrated to your hand size."
  → [Next]

Step 3: SENSITIVITY CALIBRATION
  "Point to the top-left corner of your screen"
  → System records landmark position P1
  "Now point to the bottom-right corner"
  → System records landmark position P2
  → Compute: sensitivity = screen_size / |P1 - P2| × user_preference_factor
  → [Next]

Step 4: HANDEDNESS
  "Which is your dominant hand?"
  [Left] [Right]
  → Sets handedness flag in config

Step 5: TEST DRIVE
  "Try moving the cursor to the green dot"
  → Interactive cursor target exercise
  → Records success rate for calibration validation
  → [Finish Calibration]

→ Saves to gestureflow.json
→ Redirect to /system
```

### 6.2 Calibration API

The calibration wizard communicates with the Rust daemon:

```javascript
// Start calibration mode
POST /api/calibration/start
→ Daemon signals Python AI to enter calibration data collection mode

// Get calibration sample
GET /api/calibration/sample
→ { palm_size: 0.31, landmark_data: [...] }

// Save calibration result
POST /api/calibration/complete
body: {
  pinch_threshold: 0.12,
  sensitivity: 1.4,
  active_region: { x1: 0.1, y1: 0.05, x2: 0.9, y2: 0.95 },
  handedness: "right"
}
```

---

## 7. Onboarding (`/onboarding`) — Phase 9

The onboarding flow teaches new users the gesture vocabulary through interactive practice.

### 7.1 Onboarding Flow

```
Welcome screen
  "Welcome to GestureFlow. We'll teach you the 6 gestures you need."
  [Start Learning]

For each gesture (6 gestures, 2 minutes total):
  1. WATCH — animated demonstration (3 seconds)
  2. TRY — "Now you try" + live detection feedback
  3. CONFIRM — green flash when gesture correctly held for 1 second
  4. NEXT gesture

Final screen:
  "You're ready! The system is now active."
  [Open System Dashboard] or [Practice More]
```

### 7.2 Onboarding Trigger

On first run (no `gestureflow.json` in `%LOCALAPPDATA%/GestureFlow/`), the UI redirects to `/onboarding` automatically:

```javascript
// In app/layout.js
const config = await fetch('/api/config').catch(() => null);
const isFirstRun = !config || config.version === undefined;
if (isFirstRun) redirect('/onboarding');
```

---

## 8. Accessibility (WCAG 2.1 AA)

The GestureFlow UI must meet WCAG 2.1 Level AA. This is not optional — the product targets accessibility users (Persona A).

### 8.1 Keyboard Navigation

Every interactive element must be reachable and operable via keyboard alone:
- All buttons: focusable with Tab, activatable with Enter/Space
- Modals: focus trapped inside; Escape closes
- Forms: Tab navigates between fields in logical order
- Skip links: provide "Skip to main content" link at page top

### 8.2 Screen Reader Support

```jsx
// Icon-only buttons must have aria-label
<button aria-label="Pause gesture tracking" onClick={handlePause}>
  <PauseIcon />
</button>

// Status indicators must be announced
<div role="status" aria-live="polite" aria-atomic="true">
  System state: {state}
</div>

// Colour-only states must have text equivalent
<span className="badge-ok" role="img" aria-label="System active">●</span>
Active
```

### 8.3 Colour Contrast

All text must meet 4.5:1 contrast ratio:
- `--ink` (#EEECEA) on `--surface` (#141415): ratio = 14.2:1 ✅
- `--dim` (#9B9896) on `--surface` (#141415): ratio = 5.7:1 ✅
- `--signal` (#2563EB) on `--surface` (#141415): ratio = 4.8:1 ✅
- `--faint` (#5C5A58) on `--surface` (#141415): ratio = 3.1:1 ❌ — DO NOT use faint text on body content; use only for decorative labels

### 8.4 Focus Indicators

```css
:focus-visible {
  outline: 2px solid var(--signal);
  outline-offset: 2px;
  border-radius: 4px;
}
```

Do not suppress focus rings with `outline: none` without providing an alternative.

---

## 9. Live System Status (Phase 24)

The `/system` page should show real-time system status. This requires either:
- **Short polling:** `GET /api/status` every 2 seconds (simple, slightly inefficient)
- **WebSocket:** Persistent connection for real-time push updates (preferred for Phase 24)

### 9.1 WebSocket Status Stream

```javascript
// In /system page
const ws = new WebSocket('ws://127.0.0.1:8787/ws/status');
ws.onmessage = (event) => {
  const status = JSON.parse(event.data);
  // { state, fps, latency_ms, camera, gesture_count, session_duration_s }
  setSystemStatus(status);
};
```

The Rust daemon must implement the WebSocket server and push status updates every 500ms.

---

## 10. Performance Considerations for the UI

The UI is served locally — latency is not a concern. However:
- Keep the built bundle under 2MB total (currently acceptable with Next.js static export)
- Do not import heavy charting libraries (Chart.js, D3) for basic metrics — use Canvas 2D directly
- Canvas animations must use `requestAnimationFrame`, not `setInterval`
- Cancel `requestAnimationFrame` and WebSocket connections on component unmount to prevent memory leaks

```javascript
useEffect(() => {
  const frame = requestAnimationFrame(animate);
  return () => cancelAnimationFrame(frame);  // Cleanup on unmount
}, []);
```

---

*Document 06 of 11 — See [00_INDEX.md](./00_INDEX.md) for the full library*

---

## Plan amendment — Hand-first multimodal direction (2026-10-30)

The UI plan now has three clearly separated input surfaces while preserving the existing visual system:

- **Gestures (primary):** live hand pose, gesture controls, calibration and hand-specific safety feedback.
- **Gaze (pointer tracking only):** gaze tracking readiness, calibration quality, smoothing/hold settings, monitor selection, pointer ownership and clear unavailable/lost states. Do not expose wink/blink click settings in the product UI.
- **Voice (important planned modality):** microphone selection/permission, push-to-talk or explicit listening toggle, visible microphone/listening status, supported command examples (initially “click” / “click it”), command accepted/rejected feedback and privacy explanation. Voice is not a generic assistant.

Home/system status must show which source currently owns the pointer (Physical Mouse, Hand or Gaze) and whether voice listening is enabled. Do not show mock command confidence, FPS, gaze accuracy or engine status as real telemetry. If the voice engine is not implemented or microphone access fails, label it unavailable and leave hand/gaze control usable.

A gaze target by itself never clicks. Voice can issue one click only at a fresh, stable target positioned by gaze or hand, after source arbitration and command safety checks. No eye-blink/wink action controls. See [11_MULTIMODAL_INTERACTION_PLAN.md](./11_MULTIMODAL_INTERACTION_PLAN.md).
