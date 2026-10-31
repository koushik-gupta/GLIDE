# GestureFlow App — UI Architecture & Build Guide ("Aurora Glass")

**Audience:** any coding AI that must build the GestureFlow settings/control app from scratch, with only this file, the Python engine repo (`ai/src/*`), and screenshots of the approved mockup.
**Companions:** `GESTUREFLOW_FIX_INSTRUCTIONS.md` and `GESTUREFLOW_CODE_SNIPPETS.md` describe engine fixes (pose gating, scroll, gaze). This file only describes the **app around the engine**. Where the app needs an engine feature from those files, it is marked `ENGINE+`.

**Status tags on code blocks**
* `[spec]` = design contract, implement exactly.
* `[css-mockup]` = CSS taken from the approved mockup (a published HTML canvas). Visual result was **not** rendered/verified by the author; check against screenshots.
* `[untested]` = written from API knowledge, never executed. Verify against current docs before trusting.
* `[syntax-checked]` = parses (Python `ast`, JSON `json.loads`), not run.

**Mockup note:** the approved visuals live in a private claude.ai canvas that other AIs cannot open. **The user must export screenshots** (Home, Gestures, Eyes, Command palette at 1120×720) and give them to the implementing AI. This document is written to stay buildable without them, but screenshots are the visual source of truth. All numbers in the mockup (94 px, bars, "6 gestures") are **placeholders**, not measurements.

---

## 0. Rules for the implementing AI

1. **Build in the milestone order of section 14.** Do not start a milestone before the previous one's acceptance list passes.
2. **Never invent engine behaviour.** The engine is the Python repo. If a setting has no engine hook yet, ship the UI control disabled with a "needs engine update" tag and add it to the open-questions list.
3. **UI must never slow the engine.** Telemetry is throttled, the UI is a separate process, and it can crash or close without affecting cursor control.
4. **Everything is data-driven** (section 4). Do not hand-write a settings page per module. Hand-written code is only the visual shell and bespoke widgets.
5. **Report honestly** which parts you could not run (Windows, camera, Tauri build). Never say "works" for code only run against the mock engine.
6. Ask the user (section 16) instead of guessing product decisions.

---

## 1. Product intent and design principles

GestureFlow is a touchless mouse (eyes aim, hand refines/acts). The app is a **control center + settings**, not the thing that moves the cursor.

| Principle | Consequence in the UI |
|---|---|
| Colour is meaning | **cyan→violet = eyes**, **amber→pink = hand**, **mint = healthy/OK**, **pink→amber gradient = brand / primary action**, red-pink = danger. Never use these for decoration. |
| Always show *why* | Live recognition (current pose, armed/blocked) is first-class. The user must see why a click did or did not fire. |
| Eye-friendly targets | Interactive targets ≥ 48 px high, whole rows clickable, generous gaps. The app may be operated with the product itself. |
| Extensible by default | New capability (voice, macros...) = one new module folder. No core edits except adding it to a list of icons if needed. |
| Calm motion | Micro-animations are feedback (hover, toggle, state change) or ambient (aurora, orb). Nothing blocks input. Everything respects reduced-motion. |
| Safe by default | Optional palm swipe ships **off**. Wink/blink action features are excluded from the current product scope and must not be exposed as controls. Pause/emergency stop is always one click or one hotkey away. |

Visual material: **frosted glass over a slow aurora**, soft-embossed switches (neumorphic knob), glowing gradient accents, pill and asymmetric-radius shapes. No flat grey cards, no hard borders.

---

## 2. System architecture

```
┌──────────────────────────── Windows machine ────────────────────────────┐
│                                                                          │
│  Shell (Tauri 2)            UI (React + TS, in WebView2)                 │
│  • windows: main,           • screens, design system, command palette    │
│    overlay, calibration     • state: engine store, settings store, ui    │
│  • tray, global hotkey      • talks ONLY via WebSocket                   │
│  • spawns/stops engine                 ▲                                 │
│            │                           │ JSON over ws://127.0.0.1:PORT   │
│            ▼                           ▼  (token-authenticated)          │
│  Engine (Python, existing repo)  ◄── ui_bridge.py (thread) ──►  queue    │
│  HybridOrchestrator.step_frame()  ← applies patches at frame boundary    │
│  camera → MediaPipe → gestures/gaze → Win32 SendInput                    │
│                                                                          │
│  Files: %APPDATA%\GestureFlow\  settings.json  profiles\*.json           │
│                                 calibration.json  logs\  traces\         │
└──────────────────────────────────────────────────────────────────────────┘
```

**Decisions (change only with the user's approval)**

| Topic | Decision | Why / alternative |
|---|---|---|
| UI shell | **Tauri 2** (WebView2) | light RAM next to a camera+ML engine. Alternative: Electron (heavier, easier ecosystem); pywebview (no Rust/Node at runtime, fewer window features). The UI ↔ engine contract in section 5 is shell-independent. |
| UI stack | React 18, TypeScript, Vite, Zustand, CSS variables + CSS Modules, `motion` only for route/palette/layout animation | Most micro-animations are plain CSS (cheaper, smoother). |
| IPC | WebSocket JSON, `127.0.0.1`, random port + one-time token | Streaming telemetry + request/ack on one channel; works for dev (browser) and prod. |
| Truth of settings | **Engine owns** `settings.json`/profiles. UI edits via patches and shows what the engine acknowledged. | Engine keeps working with no UI open. |
| Fonts | Bundle **Sora** and **JetBrains Mono** (`@fontsource`). | The mockup loaded Google Fonts; the app must work offline. |
| Min window | 960×620, reference design 1120×720 | Layout uses CSS grid/flex, not the mockup's absolute px. |

**Windows (Tauri):**
1. `main`: the app.
2. `overlay`: transparent, always-on-top, click-through, full virtual screen. Draws debug gaze dot, dwell ring, snap ring (`ENGINE+` fix-plan Phase 3 item 8/9).
3. `calibration`: borderless fullscreen on the chosen monitor, draws real calibration targets at real screen coordinates.
   **Important:** the tilted 3D plane on the Eyes screen is a *progress visualisation*, not the calibration surface. Milestone M4a may keep the engine's existing OpenCV calibration window and only mirror progress in the UI; M5 adds the real overlay window.

---

## 3. Repository layout

```
ui/                                  # new
  src-tauri/                         # shell: tauri.conf.json, src/main.rs
  src/
    main.tsx
    app/        App.tsx  Shell.tsx  Dock.tsx  Backdrop.tsx(aurora)  routes.tsx
                CommandPalette/  (index.tsx, search.ts, entries.ts)
    core/
      engine/   client.ts  protocol.ts  mock/ (mock-engine.mjs, scenarios.json)
      store/    engineStore.ts  settingsStore.ts  uiStore.ts
      modules/  types.ts  registry.ts
      settings/ SettingControl.tsx  SettingsPanel.tsx  schema-utils.ts
    ds/                              # design system
      tokens.css  glass.css  motion.css  fonts.css
      Toggle.tsx Dial.tsx Slider.tsx Segmented.tsx Chip.tsx Button.tsx
      Tile.tsx(ExpandableTile) ModuleTile.tsx Orb.tsx Gauge.tsx Icon.tsx
    modules/                         # one folder per capability
      home/      (core page, not a module)
      gestures/  manifest.ts  GesturesPage.tsx  LiveRecognition.tsx
      eyes/      manifest.ts  EyesPage.tsx  CalibrationPreview.tsx  Accuracy.tsx
      safety/    manifest.ts  SafetyPage.tsx
      profile/   manifest.ts  ProfilePage.tsx
      voice/     manifest.ts   # status: 'soon' until built (planned core modality; show Planned, not optional novelty)
      macros/    manifest.ts   # status: 'soon'
ai/src/
  ui_bridge.py   # new: WebSocket server thread + patch queue + telemetry
  settings.py    # new: schema, defaults, load/save, profile merge, migrations
```

---

## 4. Module system (the extensibility core)

A **module** is a self-describing capability. The registry feeds: the dock, Home tiles, routes, the Add-module library, the command palette, the settings renderer, and profile diffing.

```ts
// core/modules/types.ts  [spec][untested]
export type Gradient = [string, string];
export type Apply = 'hot' | 'restart-engine' | 'recalibrate';   // how the engine takes the change

type Base = {
  key: string;            // 'gestures.pinch_ratio'  (module.name, dot-separated, stable forever)
  label: string; help?: string; group?: string; advanced?: boolean;
  apply: Apply;
  engine?: string;        // python attribute path or hook name (for docs / contract tests)
  cli?: string;           // legacy CLI flag it replaces, if any
  needsEngine?: string;   // set when the engine hook does not exist yet -> control rendered disabled
};
export type SettingDef = Base & (
  | { type: 'toggle';    default: boolean }
  | { type: 'slider';    default: number; min: number; max: number; step: number; unit?: string;
      display?: 'bar' | 'dial'; format?: (v: number) => string }
  | { type: 'segmented'; default: string; options: { value: string; label: string }[] }
  | { type: 'hotkey';    default: string }
);

export interface ModuleManifest {
  id: string;                         // 'gestures'
  title: string;
  icon: string;                       // key in ds/Icon.tsx
  accent: Gradient;                   // eyes: cyan/violet, hand: amber/pink ...
  status: 'active' | 'soon';          // 'soon' = dimmed dock slot + dashed tile, no page
  order: number;                      // dock/tile order
  route?: string;                     // '/gestures'
  Page?: React.LazyExoticComponent<React.FC>;
  settings: SettingDef[];             // drives generic panels, palette, profiles
  summary?: (s: Record<string, unknown>) => string;       // tile subtitle: "6 gestures"
  actions?: { id: string; label: string; hint?: string; keys?: string; run: () => void }[];
}
```

```ts
// core/modules/registry.ts  [untested] — adding a folder under modules/ registers it automatically
const found = import.meta.glob('../../modules/*/manifest.ts', { eager: true }) as
  Record<string, { default: ModuleManifest }>;
export const modules: ModuleManifest[] =
  Object.values(found).map(m => m.default).sort((a, b) => a.order - b.order);
export const allSettings = modules.flatMap(m => m.settings);
```

```ts
// modules/gestures/manifest.ts  [spec][untested] — example; the real list is in section 6
export default {
  id: 'gestures', title: 'Gestures', icon: 'hand', accent: ['#ffb347', '#ff4fa3'],
  status: 'active', order: 20, route: '/gestures',
  Page: lazy(() => import('./GesturesPage')),
  summary: s => `${[s['gestures.left_click'], s['gestures.right_click'], s['gestures.fist_clutch'],
                    s['gestures.scroll'], s['gestures.swipe']].filter(Boolean).length} gestures on`,
  settings: [
    { key: 'gestures.pinch_ratio', type: 'slider', label: 'Click sensitivity', display: 'dial',
      min: 0.20, max: 0.45, step: 0.01, default: 0.30, apply: 'hot', cli: '--pinch-ratio',
      engine: 'HandController.pinch_enter' },
    /* ... */
  ],
} satisfies ModuleManifest;
```

**Checklist: adding a new module (e.g. Voice)**
1. Create `modules/voice/manifest.ts` (+ `VoicePage.tsx` if it needs bespoke UI; simple modules need none, the generic `SettingsPanel` renders `settings`).
2. Flip `status: 'soon'` to `'active'`.
3. Engine side: add keys to `settings.py` schema and an `APPLY` entry (section 5.3).
4. Done: dock icon, Home tile (with its on/off switch), route, palette entries, profile support appear automatically.

**Rules:** keys are `module.name`, snake_case, never renamed (migrate instead). Every module has an `enabled` key (`modules.<id>.enabled`) driving its Home tile switch and the engine's loading of that capability.

---

## 5. Engine contract (UI ↔ Python)

### 5.1 Transport and handshake
* Engine opens `ws://127.0.0.1:<port>`; the shell passes `--ui-port` and `--ui-token` when spawning it. In dev the mock engine prints both.
* First client message must be `hello` with the token, otherwise the engine closes. Reject any `Origin` that is not `tauri://localhost`, `http://tauri.localhost`, or the Vite dev origin.
* Protocol version `v: 1` in every message. Unknown message types are ignored (forward compatible).

### 5.2 Messages

```ts
// core/engine/protocol.ts  [spec][untested]
export type ToEngine =
  | { type: 'hello'; v: 1; token: string }
  | { type: 'subscribe'; hz: 0 | 10 | 20 | 30 }                     // 0 = pause telemetry (window hidden)
  | { type: 'settings.get' }
  | { type: 'settings.patch'; id: string; patch: Record<string, unknown> }
  | { type: 'profile.list' } | { type: 'profile.switch'; id: string; name: string }
  | { type: 'profile.save'; id: string; name: string; from?: string } | { type: 'profile.delete'; id: string; name: string }
  | { type: 'action'; id: string; name: 'pause' | 'resume' | 'estop' | 'recenter' | 'calibrate.start'
      | 'calibrate.cancel' | 'validate.start' | 'trace.start' | 'trace.stop' | 'engine.restart' };

export type FromEngine =
  | { type: 'ready'; v: 1; engine: string; screen: { w: number; h: number } }
  | { type: 'state'; t: number; mode: 'GAZE' | 'HAND' | 'MOUSE_OVERRIDE'; paused: boolean;
      pose: 'NEUTRAL' | 'FIST' | 'SCROLL' | 'OPEN_PALM' | 'NONE'; armed: boolean;
      pinch: { d_index: number; d_middle: number; button: 'left' | 'right' | null; dragging: boolean };
      gaze: { x: number; y: number; valid: boolean };               // normalised 0..1 of the screen
      fps: number; stages_ms: Record<string, number>; camera: 'ok' | 'lost' | 'starting' }
  | { type: 'settings'; version: number; values: Record<string, unknown>; profile: string }
  | { type: 'ack'; id: string; ok: boolean; error?: string; applied?: Record<string, unknown>; needs?: 'restart-engine' | 'recalibrate' }
  | { type: 'profiles'; items: { name: string; builtin: boolean }[]; active: string }
  | { type: 'calibration'; phase: 'idle' | 'intro' | 'point' | 'fit' | 'result'; index?: number; total?: number;
      progress?: number; loo_error_px?: number; accepted?: boolean; reason?: string }
  | { type: 'accuracy'; at: string; median_px: number; p90_px: number; per_row: { top: number; mid: number; bottom: number } }
  | { type: 'event'; kind: 'click' | 'wheel' | 'blocked' | 'override' | 'warning'; detail?: string; t: number }
  | { type: 'error'; code: string; message: string };
```

Rules: `state` streams at the subscribed rate (default 20 Hz); everything else is event-driven. The UI sends `subscribe{hz:0}` on window blur/minimise and `hz:20` on focus. `event: blocked` carries the reason ("fist", "arming", "palm near edge") and powers the Live recognition explanation. `ENGINE+` for `pose`, `armed`, `blocked` (they exist only after the click-gating fix).

### 5.3 Engine side `[syntax-checked]`

```python
# ai/src/ui_bridge.py — runs in a daemon thread; the camera loop is never blocked by it
import asyncio, json, queue, threading, time
import websockets                                   # pip install websockets

class UiBridge:
    def __init__(self, port: int, token: str):
        self.port, self.token = port, token
        self.inbox: "queue.Queue[dict]" = queue.Queue()      # UI -> engine (drained at frame boundary)
        self._clients: dict = {}                              # ws -> hz
        self._loop = None

    def start(self):
        threading.Thread(target=lambda: asyncio.run(self._main()), daemon=True).start()

    async def _main(self):
        self._loop = asyncio.get_running_loop()
        async with websockets.serve(self._handler, "127.0.0.1", self.port):
            await asyncio.Future()

    async def _handler(self, ws):
        hello = json.loads(await ws.recv())
        if hello.get("type") != "hello" or hello.get("token") != self.token:
            return await ws.close(1008)
        self._clients[ws] = 20
        await ws.send(json.dumps({"type": "ready", "v": 1, "engine": "gestureflow", "screen": self.screen}))
        try:
            async for raw in ws:
                msg = json.loads(raw)
                if msg["type"] == "subscribe": self._clients[ws] = int(msg["hz"])
                else: self.inbox.put(msg)                     # engine thread handles everything else
        finally:
            self._clients.pop(ws, None)

    def publish(self, payload: dict):                         # call from engine thread (non-blocking)
        if self._loop and self._clients:
            data = json.dumps(payload, separators=(",", ":"))
            for ws in list(self._clients):
                asyncio.run_coroutine_threadsafe(ws.send(data), self._loop)
```

```python
# in HybridOrchestrator.step_frame(), at the START of each frame (settings apply atomically between frames)
def drain_ui(self, bridge):
    while True:
        try: m = bridge.inbox.get_nowait()
        except Exception: break
        if m["type"] == "settings.patch":
            ok, needs, err = self.settings.apply(m["patch"], APPLY, self)    # validates ranges, calls hooks
            bridge.publish({"type": "ack", "id": m["id"], "ok": ok, "error": err, "needs": needs,
                            "applied": {k: self.settings.get(k) for k in m["patch"]} if ok else None})
        elif m["type"] == "action":
            self.handle_action(m["name"]); bridge.publish({"type": "ack", "id": m["id"], "ok": True})

# hot-apply table: one line per setting; unknown key -> ack ok=False
APPLY = {
  "gestures.pinch_ratio":  lambda o, v: setattr(o.hand, "pinch_enter", float(v)),
  "gestures.hand_speed":   lambda o, v: setattr(o.hand, "hand_speed", float(v)),
  "gestures.scroll_speed": lambda o, v: setattr(o.hand, "scroll_speed", float(v)),
  # Legacy compatibility only: ignore/deprecate wink actions in the current product scope.
  # "gestures.winks":        lambda o, v: setattr(o, "enable_winks", bool(v)),
  "gestures.swipe":        lambda o, v: setattr(o.hand, "enable_swipe", bool(v)),
  # ENGINE+ (after PinchFSM): "gestures.hold_to_confirm_ms": lambda o, v: setattr(o.hand.pinch, "CLOSE_S", v / 1000),
}
```

Telemetry: build the `state` dict from `HandStepResult` + `GazeSample` + stage timers once per frame, then `bridge.publish(...)` only if `time.perf_counter() - last >= 1/hz` (per-client rate is the max requested). Use `tf.capture_t` for `t`.

### 5.4 Settings storage and profiles `[syntax-checked]`

```json
{
  "version": 1,
  "name": "Work",
  "values": {
    "modules.gestures.enabled": true, "modules.eyes.enabled": true,
    "gestures.pinch_ratio": 0.30, "gestures.hand_speed": 1.0, "gestures.scroll_speed": 1.0,
    # Legacy config key retained only for migration; no wink action control in the product UI.
    "gestures.swipe": false,
    "eyes.snap": true, "eyes.debug_overlay": false,
    "safety.pause_hotkey": "Ctrl+Alt+G", "safety.override_px": 6
  }
}
```

* `settings.json` = `{ "version", "active_profile", "values" overrides }`; `profiles/<name>.json` = full set (built-ins: Work, Gaming, Present). A profile switch applies a diff as one batched patch.
* **Calibration is per user, not per profile** (`calibration.json`: ridge weights, open-eye EAR fit, camera index/resolution, screen size). Profiles never change it.
* `version` + migration functions in `settings.py`. Unknown keys are preserved on save (forward compatible).

### 5.5 Mapping to today's engine (confirm names in code before relying on them)

| Setting key | Today | Notes |
|---|---|---|
| `gestures.pinch_ratio` | `--pinch-ratio`, `HandController.pinch_enter` | hot |
| `gestures.hand_speed` | `--hand-speed` | hot |
| `gestures.scroll_speed`, `gestures.invert_scroll` | `--scroll-speed`, `--invert-scroll` | hot |
| `gestures.scroll` | `--no-scroll` (inverse) | hot |
| `gestures.swipe`, `gestures.swipe_sensitivity` | `--no-swipe` (inverse, **on by default today**) | fix plan makes it **off** by default |
| `gestures.winks` | Legacy compatibility only; force off/ignore in current product | No UI control or action dispatch; wink/blink actions are out of scope |
| `eyes.calibrate_on_start` | `--calibrate` | fix plan makes calibration default |
| `eyes.snap`, `eyes.debug_overlay` | none | `ENGINE+` Phase 3 items 8, 9 |
| `gestures.hold_to_confirm_ms`, `gestures.right_click_strictness`, `gestures.arming_ms`, `gestures.fist_hold_ms`, `gestures.scroll_max_rate`, `gestures.wink_hold_ms`, `gestures.swipe_arm_ms` | none | `ENGINE+` Phase 1/2 (`PinchFSM`, `PoseTracker`, `ScrollRate`); render controls with `needsEngine` until present |
| `camera.index`, `camera.resolution` | `--camera`, tracker width/height | `restart-engine` |
| `safety.override_px`, `safety.override_hold_s` | `MOUSE_OVERRIDE_PX`, `MOUSE_OVERRIDE_HOLD_S` | hot |

---

## 6. State management (UI)

| Store | Holds | Notes |
|---|---|---|
| `engineStore` | connection (`offline`/`connecting`/`online`), latest `state`, `accuracy`, `calibration`, event log (last 50) | Telemetry kept **outside React state** for hot paths: expose `subscribeState(cb)`; components that animate (gaze dot, live pose) read via `useSyncExternalStore` with a selector so only that component re-renders. |
| `settingsStore` | `values`, `pending` (id→patch), `errors` | Optimistic updates (below). |
| `uiStore` | route, palette open, toasts, reduced-transparency/"lite" flag | `lite` also auto-enables on `prefers-reduced-transparency`. |

```ts
// core/store/settingsStore.ts  [untested] — optimistic patch, debounced for sliders, rollback on nack
export const useSettings = create<{ values: Record<string, unknown>; patch(key: string, value: unknown): void }>((set, get) => ({
  values: {},
  patch(key, value) {
    const def = defsByKey[key];                                            // from allSettings (registry)
    const prev = get().values[key];
    set(s => ({ values: { ...s.values, [key]: value } }));                 // 1. optimistic
    debounce(`patch:${key}`, def?.type === 'slider' ? 120 : 0, async () => {
      const id = crypto.randomUUID();
      const ack = await engine.request({ type: 'settings.patch', id, patch: { [key]: value } }, 3000);
      if (!ack.ok) { set(s => ({ values: { ...s.values, [key]: prev } })); toast.error(ack.error ?? 'Rejected'); }  // 2. rollback
      else if (ack.needs) useUi.getState().needsAction(key, ack.needs);    // "Restart engine to apply" toast
    });
  },
}));
```

**Offline behaviour:** if the engine is unreachable, show a glass banner "Engine offline" with **Start engine** (shell command). Controls become read-only (dimmed, not hidden), values come from the last known `settings.json` read by the shell. Reconnect with backoff 0.5→4 s.

---

## 7. Design system

### 7.1 Tokens `[spec]`

```css
/* ds/tokens.css */
:root{
  --bg:#08051c; --ink:#fff; --ink-2:rgba(255,255,255,.72); --ink-3:rgba(255,255,255,.62);
  --violet:#8b5cf6; --pink:#ff4fa3; --cyan:#22d3ee; --amber:#ffb347; --mint:#34d399; --danger:#ff6b81;
  --grad-eyes:linear-gradient(135deg,var(--cyan),var(--violet));
  --grad-hand:linear-gradient(135deg,var(--amber),var(--pink));
  --grad-brand:linear-gradient(120deg,var(--violet),var(--pink) 60%,var(--amber));
  --r-pill:99px; --r-xl:44px; --r-lg:34px; --r-md:22px;
  --glass-bg:linear-gradient(145deg,rgba(255,255,255,.17),rgba(255,255,255,.05));
  --glass-blur:blur(24px) saturate(170%);
  --glass-edge:inset 0 1px 0 rgba(255,255,255,.4),inset 0 0 0 1px rgba(255,255,255,.1);
  --shadow-float:0 28px 70px rgba(6,2,30,.5);
  --ease-spring:cubic-bezier(.3,1.6,.5,1); --ease-out:cubic-bezier(.2,.8,.2,1);
  --font-ui:Sora,system-ui,sans-serif; --font-mono:"JetBrains Mono",ui-monospace,monospace;
}
@property --p{syntax:'<angle>';inherits:false;initial-value:0deg}                /* gauge sweep */
@property --mode-a{syntax:'<color>';inherits:true;initial-value:#22d3ee}          /* orb colour follows mode */
@property --mode-b{syntax:'<color>';inherits:true;initial-value:#8b5cf6}
```

**Sizing & type:** base 14 px/1.45 weight 500; page title 46–58 px/800/−0.04em with a white→lilac→pink text gradient; caption 11 px/700/uppercase/0.14em; numbers in mono.
**Shape language:** vary radii (`44 44 44 14`) so panels feel organic; actions are pills; icon bubbles are circles.
**Contrast:** secondary text must stay ≥ 4.5:1 over the brightest blob. Add a dark tint under text-heavy glass (`--glass-tint: rgba(8,5,28,.35)`) and verify with axe. If a surface fails, raise the tint, not the text opacity.

### 7.2 Materials `[css-mockup]`

```css
.glass{background:var(--glass-bg);backdrop-filter:var(--glass-blur);-webkit-backdrop-filter:var(--glass-blur);
  border-radius:var(--r-lg);box-shadow:var(--glass-edge),var(--shadow-float)}
.glass-chip{background:rgba(255,255,255,.12);box-shadow:inset 0 0 0 1px rgba(255,255,255,.2);backdrop-filter:blur(12px)}

/* Aurora backdrop: 4 blurred blobs, one per brand colour; Backdrop.tsx renders them once, behind everything */
.blob{position:absolute;border-radius:50%;filter:blur(70px);opacity:.75;animation:drift 16s ease-in-out infinite alternate;will-change:transform}
/* sizes/colours: violet 460 @(-120,-100) · pink 420 @(right -90, top 60) · cyan 380 @(left 300, bottom -190) · amber 240 @(right 200, bottom 20, opacity .5) */
@keyframes drift{to{transform:translate(70px,50px) scale(1.15)}}

/* Soft-embossed switch: inset track + raised knob; track fills with the module's gradient */
.tg{position:relative;width:54px;height:30px;--a:var(--cyan);--b:var(--violet)}
.tg.hand{--a:var(--amber);--b:var(--pink)}
.tg input{position:absolute;inset:0;opacity:0;margin:0;cursor:pointer;z-index:1}
.tg i{position:absolute;inset:0;border-radius:99px;background:rgba(6,3,24,.55);
  box-shadow:inset 0 2px 7px rgba(0,0,0,.65),0 1px 0 rgba(255,255,255,.14);transition:.3s}
.tg i:after{content:"";position:absolute;left:3px;top:3px;width:24px;height:24px;border-radius:50%;
  background:linear-gradient(145deg,#fff,#cdc3ee);box-shadow:0 4px 10px rgba(0,0,0,.45);
  transition:transform .4s var(--ease-spring)}
.tg input:checked+i{background:linear-gradient(90deg,var(--a),var(--b));box-shadow:inset 0 2px 6px rgba(0,0,0,.25),0 0 20px var(--a)}
.tg input:checked+i:after{transform:translateX(24px)}
.tg input:focus-visible+i{outline:2px solid #fff;outline-offset:3px}

/* Lite mode: no blur, static backdrop (low-end GPUs, reduced transparency) */
.lite .glass,.lite .glass-chip{backdrop-filter:none;background:#1b1538}
.lite .blob{animation:none;filter:blur(40px)}
@media (prefers-reduced-motion:reduce){*{animation:none!important;transition:none!important}}
```

### 7.3 Signature visuals `[css-mockup]`

```css
/* Orb ring: rotating conic gradient cut into a ring by a mask */
.orb-ring{aspect-ratio:1;border-radius:50%;
  background:conic-gradient(from 0deg,var(--mode-a),var(--violet),var(--pink),var(--amber),var(--mode-a));
  animation:spin 10s linear infinite;
  -webkit-mask:radial-gradient(farthest-side,transparent calc(100% - 7px),#000 calc(100% - 6px));
          mask:radial-gradient(farthest-side,transparent calc(100% - 7px),#000 calc(100% - 6px));
  filter:drop-shadow(0 0 22px rgba(139,92,246,.8))}
.orb{--mode-a:var(--cyan);--mode-b:var(--violet);transition:--mode-a .6s,--mode-b .6s}
.orb[data-mode="HAND"]{--mode-a:var(--amber);--mode-b:var(--pink)}            /* recolours on mode change */
.orb-pulse:before,.orb-pulse:after{content:"";position:absolute;inset:0;border-radius:50%;border:1.5px solid var(--cyan);animation:ring 3.6s ease-out infinite}
.orb-pulse:after{animation-delay:1.8s;border-color:var(--pink)}
@keyframes ring{0%{transform:scale(.6);opacity:.8}100%{transform:scale(1.5);opacity:0}}
@keyframes spin{to{transform:rotate(360deg)}}

/* Radial gauge (accuracy): --p is set from JS, sweeps because --p is a registered <angle> */
.gauge{--p:200deg;border-radius:50%;
  background:conic-gradient(from 225deg,var(--cyan),var(--violet) calc(var(--p)*.55),var(--pink) var(--p),rgba(255,255,255,.12) var(--p) 270deg,transparent 270deg);
  -webkit-mask:radial-gradient(farthest-side,transparent 78%,#000 79%);mask:radial-gradient(farthest-side,transparent 78%,#000 79%);
  transition:--p 1.2s var(--ease-out)}
/* JS: el.style.setProperty('--p', `${Math.min(1, 1 - medianPx/400) * 270}deg`)  (400 px = "poor"; tune with user) */

/* Expandable tile body: animate to real content height (no max-height guess) */
.more{display:grid;grid-template-rows:0fr;transition:grid-template-rows .45s var(--ease-out)}
.more>div{overflow:hidden;min-height:0}
.tile[data-open="true"] .more{grid-template-rows:1fr}
```

```tsx
// ds/Dial.tsx  [untested] — SVG arc dial; 270deg sweep; real buttons + keyboard
const R = 48, C = 2 * Math.PI * R;           // C = 301.59 ; sweep arc = C * .75 = 226.2
export function Dial({ value, min, max, step, label, text, grad, onChange }: Props) {
  const f = (value - min) / (max - min), arc = C * 0.75 * f;
  const nudge = (d: number) => onChange(clamp(round(value + d * step, step), min, max));
  return (
    <div role="slider" tabIndex={0} aria-label={label} aria-valuemin={min} aria-valuemax={max} aria-valuenow={value}
         onKeyDown={e => { if (e.key === 'ArrowRight' || e.key === 'ArrowUp') nudge(1); if (e.key === 'ArrowLeft' || e.key === 'ArrowDown') nudge(-1); }}>
      <svg viewBox="0 0 120 120" style={{ transform: 'rotate(135deg)' }}>
        <circle cx="60" cy="60" r={R} fill="none" stroke="rgba(255,255,255,.13)" strokeWidth="10" strokeLinecap="round" strokeDasharray={`${C * 0.75} ${C}`} />
        <circle cx="60" cy="60" r={R} fill="none" stroke={`url(#g-${label})`} strokeWidth="10" strokeLinecap="round"
                strokeDasharray={`${arc} ${C}`} style={{ transition: 'stroke-dasharray .35s var(--ease-out)' }} />
        <defs><linearGradient id={`g-${label}`}><stop offset="0" stopColor={grad[0]} /><stop offset="1" stopColor={grad[1]} /></linearGradient></defs>
      </svg>
      <span className="mono">{text}</span>
      <button aria-label={`Decrease ${label}`} onClick={() => nudge(-1)}>−</button>
      <button aria-label={`Increase ${label}`} onClick={() => nudge(1)}>+</button>
    </div>
  );
}
```

### 7.4 Component spec

| Component | Anatomy | States | Motion |
|---|---|---|---|
| **Dock** | floating vertical glass pill; 48 px circular items; divider; label tooltip on hover | default / hover / active (gradient bubble + pink glow) / `soon` (45 % opacity + amber dot) | hover scale 1.18 (spring); tooltip slides 8 px; active bubble glow |
| **Toggle** | section 7.2 | off / on / focus / disabled(`needsEngine`) | knob spring 0.4 s; track glow |
| **Dial** | section 7.3 | default / hover / focus / disabled | arc sweeps in on mount 1.4 s; value change 0.35 s |
| **Slider (range)** | inset track, white knob with 4 px pink ring | hover (knob ×1.15) / dragging | none beyond hover |
| **Segmented** | glass pill, selected = brand gradient + glow (profile switcher) | hover / selected / focus | background cross-fade 0.3 s (optional: sliding indicator via `layoutId`) |
| **Expandable tile** | icon bubble · title/sub · toggle · chevron; body with controls | closed / open / dragging-child | chevron rotate 180° (spring); body height via grid-rows |
| **Module tile** (Home) | icon bubble · name · summary · master switch; `soon` and `add` variants are dashed with shimmer | active / disabled / soon / add | hover lift −6 px (spring); `add` icon rotates 90° on hover; shimmer 3.5 s |
| **Orb** | ring + glass sphere + "AIMING WITH <mode>" + orbiting status chips | GAZE / HAND / OVERRIDE / PAUSED / OFFLINE | ring spins 10 s; pulses; chips orbit 28 s and counter-rotate to stay upright; mode recolour 0.6 s |
| **Pose chips** | pill row + big "detected" label | one lit at a time | lit chip glows; label cross-fades 0.25 s; **min display 250 ms** so flicker does not strobe |
| **Gauge** | radial arc + big number + unit | no data / measured | sweep 1.2 s |
| **Palette** | centered 660 px glass panel | empty / results / no results | scale .96→1 + fade 0.18 s; selection bar slides |
| **Toast** | bottom glass pill | info / error / action | slide-up spring, auto-dismiss 4 s |

---

## 8. Screens

Reference canvas 1120×720; build with CSS grid so it also works at 960×620 and larger. Dock is fixed left (72 px wide, vertically centered); content area starts ≈ 140 px from the left edge.

### 8.1 Home (core page, not a module)
* **Top row:** live pill ("Control is live" / "Paused" / "Engine offline") + profile segmented switcher (Work · Gaming · Present · +). Right: **Pause** button (brand gradient) with the hotkey shown as mono chip.
* **Left column:** title "Hands lead. Eyes position. Voice confirms." (58 px gradient text) + subtitle; compact glass card with the 2–3 most-used toggles (Snap to targets, Debug overlay).
* **Right:** Orb (380 px) bound to `state.mode`; three orbiting chips: snap state, `fps · resolution`, calibration age.
* **Bottom row:** 5 module tiles (174×128): Gestures, Gaze, Voice (planned core modality), Macros (soon), Add module. Tiles are generated from the registry (active first, then soon, then Add). Master switch = `modules.<id>.enabled`.
* **States:** engine offline (orb desaturated, "Start engine" button); camera lost (orb warns, amber chip "Camera lost"); paused (orb dims, pill turns pink).

### 8.2 Gestures (module)
* **Left top: Live recognition** (replaces the removed pinch preview). Big label of `state.pose` (+ `pinch.button` → "Pinch · left click"), 5 pose chips, and an **Armed / Blocked** pill with the reason from the last `event: blocked` ("Fist", "Waiting 250 ms", "Hand near edge"). `ENGINE+` for `pose`/`armed`.
* **Left bottom: Fine-tuning dials** (3): Click sensitivity, Hold to confirm, Scroll speed. Generated from settings with `display:'dial'`.
* **Right: tile stack** (alternate tiles are nudged 14 px for rhythm): Left click, Right click, Fist clutch, Two-finger scroll, Palm swipe (off), Custom gesture (dashed, "coming soon"). Do not show a wink-click tile. Each active hand-gesture tile's toggle = enable, chevron reveals that gesture's slider(s).
* **Empty/disabled:** controls whose engine hook is missing render dimmed with a "needs engine update" tag.

### 8.3 Eyes (module)
* **Left: Calibration preview**: tilted glass plane (`perspective:1100px; rotateX(42deg) rotateZ(-5deg)`) showing the 9 points; completed points glow, the active point pulses with a **dwell ring** whose fill = `calibration.progress`; the amber gaze dot shows the *live* estimate mapped into the plane. Below: step pill `5 / 9` + dots. This is a preview only (section 2).
* **Right top: Accuracy gauge** (median px, "sample" label until a real `accuracy` message arrives; **never show placeholder numbers in production**: show "Not measured yet" + CTA), top/middle/bottom bars from `per_row`.
* **Right bottom: toggles** (Snap, Debug overlay) + primary **Recalibrate** button; secondary "Re-center" and "Check accuracy" (`validate.start`).
* **Calibration flow state machine:**

```ts
// modules/eyes/calibrationMachine.ts  [untested]
type S = { phase: 'idle'|'intro'|'point'|'fit'|'result'; index: number; progress: number; result?: { loo: number; ok: boolean; reason?: string } };
export function reduce(s: S, m: Extract<FromEngine, { type: 'calibration' }>): S {
  switch (m.phase) {
    case 'intro':  return { phase: 'intro', index: 0, progress: 0 };
    case 'point':  return { phase: 'point', index: m.index!, progress: m.progress ?? 0 };
    case 'fit':    return { ...s, phase: 'fit' };
    case 'result': return { ...s, phase: 'result', result: { loo: m.loo_error_px!, ok: !!m.accepted, reason: m.reason } };
    default:       return { phase: 'idle', index: 0, progress: 0 };
  }
}
// result.ok === false -> show "Calibration too noisy: <reason>. Check lighting, glasses glare, keep your head still." + Retry
```

### 8.4 Command palette (global, `Ctrl+K`)
Groups: **Jump to** (modules), **Settings** (every `SettingDef`, shows current value; toggles can be flipped inline with Enter), **Actions** (module actions + core: Pause, Recalibrate, Re-center, Check accuracy, Restart engine), **Profiles** (switch). Footer hints: ↑↓ move · Enter open · Esc close.

```ts
// app/CommandPalette/search.ts  [untested] — tiny scorer, no dependency
export function score(q: string, text: string): number {
  q = q.toLowerCase(); text = text.toLowerCase();
  if (!q) return 1;
  if (text.startsWith(q)) return 100 - text.length;
  const i = text.indexOf(q); if (i >= 0) return 60 - i;
  let qi = 0, s = 0, last = -2;                               // in-order subsequence match
  for (let t = 0; t < text.length && qi < q.length; t++) if (text[t] === q[qi]) { s += last === t - 1 ? 3 : 1; last = t; qi++; }
  return qi === q.length ? s : 0;
}
// entries = modules.map(jump) ++ allSettings.map(setting) ++ actions ++ profiles; rank by score(q, label + ' ' + module + ' ' + help)
```
Each entry: `{ id, group, icon, gradient, title, subtitle (breadcrumb "Gestures › Click sensitivity"), keys?, run() }`. Opening a setting navigates to its page and **highlights the control** (2 s glow) via `?focus=<key>`.

### 8.5 Safety (module-like core page)
Big **Emergency stop** (`estop`: release all buttons, pause control), pause hotkey recorder (`hotkey` setting), physical-mouse override sensitivity (`safety.override_px` 3–20, `safety.override_hold_s` 0.3–2), "release buttons on exit" (always on, shown for trust), on-screen state indicator toggle, **Record trace for support** (`trace.start/stop`, shows file path). The hotkey itself is registered by the **shell** (works when the app is closed to tray).

### 8.6 Profile (core page)
Profile list with active marker, duplicate / rename / delete (built-ins cannot be deleted), import/export JSON, **diff view** vs the built-in default (changed keys highlighted), calibration status card (date, last accuracy, Re-center, Recalibrate). Switching a profile applies one batched patch and shows a toast "Profile: Gaming".

### 8.7 Add module (library)
Opened from the Home `Add module` tile and the dock `+`. Lists every manifest with status; `soon` modules show a short description and a "Notify me" no-op placeholder (do not fake functionality). Active modules show the master switch.

---

## 9. Interaction & micro-animation catalogue

| Trigger | Element | Effect | Duration / easing |
|---|---|---|---|
| App load | dock, tiles, title | stagger in: translateY 12 px + fade, 40 ms steps | 0.5 s `--ease-out` |
| Hover dock item | icon | scale 1.18, tooltip slides in | 0.3 s spring |
| Toggle | knob + track | knob springs, track floods with gradient + glow | 0.4 s / 0.3 s |
| Slider/dial change | arc/value | arc tween, value text swaps | 0.35 s |
| Tile chevron | tile body | height expands (grid-rows), chevron flips | 0.45 s |
| Hover tile (gesture) | tile | translateX −8 px, scale 1.02 | spring |
| Hover module tile | tile | lift −6 px; `add` plus rotates | spring |
| Engine mode changes | orb | recolour cyan→amber via `--mode-a/b`, ring pulse once | 0.6 s |
| Pose changes | pose chips + label | previous chip fades, new lights; min hold 250 ms | 0.25 s |
| Click blocked | armed pill | pill shakes 4 px twice + shows reason | 0.35 s |
| Calibration point | dwell ring | stroke-dashoffset = 1 − progress | linear, driven by data |
| Accuracy arrives | gauge, bars | sweep / scaleX from 0 | 1.2 s `--ease-out` |
| Open palette | panel | scale .96→1 + fade; selection bar `scaleX` in | 0.18 s |
| Window blur / minimise | everything | pause CSS animations (`animation-play-state: paused` on `.win`) and `subscribe{hz:0}` | instant |

```ts
// minimum display time for pose changes (avoids flicker)  [untested]
export function useHeldValue<T>(v: T, holdMs = 250) {
  const [shown, setShown] = useState(v); const t0 = useRef(0);
  useEffect(() => { const wait = Math.max(0, holdMs - (performance.now() - t0.current));
    const id = setTimeout(() => { setShown(v); t0.current = performance.now(); }, wait); return () => clearTimeout(id); }, [v]);
  return shown;
}
```

**Performance rules:** animate only `transform`, `opacity`, `stroke-dasharray`, `--p`; at most ~8 visible `backdrop-filter` layers; never apply backdrop-filter to an element whose size animates (use the grid-rows body inside a static glass frame); put the gaze dot on a ref + `requestAnimationFrame`, not React state; target idle UI CPU < 3 %, with the engine FPS unaffected by opening/closing the UI (verify with the engine's stage timer).

---

## 10. Accessibility
* All controls are real `<button>`, `<input>`, `<a>`; icon-only buttons have `aria-label`; custom widgets (Dial) use `role="slider"` + arrow keys.
* Focus ring: 2 px white, offset 3 px, never removed. Tab order follows reading order; the palette traps focus and restores it on close.
* Status is never colour-only: every colour state also has text ("Armed", "Paused").
* Reduced motion: remove ambient animations, keep state changes instant. `prefers-reduced-transparency` or `lite` mode: solid surfaces.
* Targets ≥ 48 px high; rows are fully clickable.

---

## 11. Shell (Tauri 2) `[untested]` — verify against current Tauri 2 docs

```jsonc
// src-tauri/tauri.conf.json (excerpt)
{ "app": { "windows": [ { "label": "main", "title": "GestureFlow", "width": 1120, "height": 720, "minWidth": 960, "minHeight": 620,
      "decorations": false, "transparent": false, "center": true } ] },
  "bundle": { "externalBin": ["binaries/gestureflow-engine"] } }       // PyInstaller output, per-target-triple name
```
```rust
// main.rs (sketch): single instance, spawn engine sidecar with port+token, tray, global hotkey
// 1) pick a free port + random token  2) app.shell().sidecar("gestureflow-engine").args(["--ui-port", port, "--ui-token", token])
// 3) tray menu: Open · Pause/Resume · Quit  4) global-shortcut plugin: Ctrl+Alt+G -> send {type:'action', name:'pause'|'resume'} over the same ws
// 5) on exit: send action 'estop', wait 1 s, kill sidecar    6) custom title bar drag region via data-tauri-drag-region
```
Frameless window means the UI draws its own minimise/close controls (glass pills, top right, small).

---

## 12. Development without a camera: the mock engine
Build and demo the **entire UI** before the real bridge exists.

```js
// core/engine/mock/mock-engine.mjs  [untested] — node mock-engine.mjs  (prints port/token for the dev UI)
import { WebSocketServer } from 'ws';
const wss = new WebSocketServer({ port: 8765 }); const TOKEN = 'dev';
const poses = ['NEUTRAL', 'NEUTRAL', 'FIST', 'NEUTRAL', 'SCROLL', 'OPEN_PALM'];
let values = { 'gestures.pinch_ratio': 0.30, 'gestures.winks': false /* ...defaults from manifests */ };
wss.on('connection', ws => {
  let hz = 20, authed = false;
  const tick = setInterval(() => authed && hz && ws.send(JSON.stringify({
    type: 'state', t: performance.now() / 1000, mode: 'GAZE', paused: false,
    pose: poses[Math.floor(Date.now() / 2000) % poses.length], armed: true, camera: 'ok', fps: 29.8, stages_ms: {},
    pinch: { d_index: 0.7, d_middle: 0.8, button: null, dragging: false },
    gaze: { x: .5 + .2 * Math.sin(Date.now() / 900), y: .5 + .15 * Math.cos(Date.now() / 700), valid: true } })), 1000 / 20);
  ws.on('message', raw => { const m = JSON.parse(raw);
    if (m.type === 'hello') { authed = m.token === TOKEN; if (authed) ws.send(JSON.stringify({ type: 'ready', v: 1, engine: 'mock', screen: { w: 1920, h: 1080 } })); }
    if (m.type === 'subscribe') hz = m.hz;
    if (m.type === 'settings.patch') { Object.assign(values, m.patch); ws.send(JSON.stringify({ type: 'ack', id: m.id, ok: true, applied: m.patch })); }
    if (m.type === 'settings.get') ws.send(JSON.stringify({ type: 'settings', version: 1, values, profile: 'Work' })); });
  ws.on('close', () => clearInterval(tick));
});
```
Add scenarios: camera lost, engine offline, rejected patch, `needs: 'restart-engine'`, calibration run (points 0→8 with progress 0→1, then `result` ok/not ok), accuracy arrival. A replay mode that streams a recorded `--trace` (from the fix plan) gives realistic pose/pinch data.

---

## 13. Testing

| Layer | Tool | Must cover |
|---|---|---|
| Unit | Vitest | `score()` ranking; settings store optimistic patch / nack rollback / debounce; calibration reducer; schema → control rendering (every `SettingDef.type`) |
| Component | Testing Library | Toggle/Dial keyboard, expandable tile aria, palette focus trap |
| Contract | pytest + `websockets` client against `UiBridge`; Vitest against the mock | every `ToEngine`/`FromEngine` example round-trips; unknown message ignored; bad token closed (`1008`); patch to unknown key → `ack ok:false` |
| Visual | Playwright screenshots at 1120×720 and 960×620 against the user's mockup screenshots | Home, Gestures, Eyes, Palette in default / offline / paused |
| A11y | `@axe-core/playwright` | zero serious violations, contrast checks on glass surfaces |
| Perf | manual + Performance panel | idle CPU, no long tasks > 50 ms from telemetry, engine FPS unchanged with UI open |

---

## 14. Milestones (build in this order)

| # | Deliverable | Acceptance |
|---|---|---|
| **M0** | Vite+React app, tokens, fonts bundled, Backdrop, Dock, router, mock engine, design-system components in a small gallery route | gallery shows every component in all states; axe clean; reduced-motion honoured |
| **M1** | Home, Gestures, Eyes **read-only** from mock telemetry; module registry + generic SettingsPanel | Home tiles generated from registry; adding `voice/manifest.ts` as a first-class planned input surface needs no other edit; live pose chips follow the mock |
| **M2** | Settings write path (optimistic + ack), profiles, offline banner | rejected patch rolls back with toast; profile switch = one batched patch; reconnect works |
| **M3** | Command palette, Safety page, Profile page, Add-module library | every setting reachable by search and highlighted on open; estop works against the mock |
| **M4a** | Real `ui_bridge.py` + `settings.py` + `APPLY`; Eyes screen mirrors the engine's existing calibration progress | contract tests pass against the real bridge; UI open/closed does not change engine FPS; settings survive engine restart |
| **M4b** | Accuracy check UI (`validate.start`), gauge with real numbers, calibration result handling | no placeholder numbers shown anywhere |
| **M5** | Tauri shell: sidecar, tray, global hotkey, overlay window, real calibration overlay window, installer | hotkey pauses with app closed to tray; buttons released on any exit path; calibration targets land on correct pixels on a second monitor / 125–150 % scaling |
| **M6** | Future optional modules (Macros...) using the checklist in section 4; Voice is part of the core multimodal interaction plan | each new module needs only its folder + engine keys |

---

## 15. Done criteria for the whole app
1. The four reference screens match the approved screenshots (layout, materials, motion) within reason.
2. Adding a module needs only a manifest + engine keys; nothing in `app/` changes.
3. UI crash/close never affects cursor control; UI open never lowers engine FPS.
4. No placeholder numbers or fake features shown to the user; unavailable engine features are visibly marked.
5. Keyboard-only and reduced-motion usage fully work; contrast passes on glass.
6. A written report lists what could not be verified (Windows, camera, multi-monitor, Tauri build).

---

## 16. Open questions for the user (ask before M3)
1. Final app name and logo (the mockup uses "GestureFlow" and a ring+dot mark).
2. Is the old C++ engine path (`classifier.py`, `ipc_client.py`) still wanted? If not, the new bridge is the only IPC.
3. Shell choice confirmation: Tauri 2 (recommended) vs Electron vs pywebview.
4. Which modules come after Gestures and Eyes, and in what order (Voice? Macros? Keyboard shortcuts? Accessibility presets)?
5. Should profiles auto-switch by foreground app (e.g. Gaming when a game is focused)? Not designed yet; would add a rules editor to the Profile page.
6. Single monitor or multi-monitor users? Decides how much calibration-overlay work M5 needs.
7. Windows version floor (Windows 10 needs the WebView2 runtime installed; Windows 11 ships it).

---

## Product-direction override — 2026-10-30

This UI architecture reference predates the accepted hand-first multimodal plan. Preserve the component/system design, but apply the following product rules:

- Hand gestures are the primary input experience and should receive the strongest navigation and interaction emphasis.
- The Gaze surface is **pointer tracking only**: calibration, tracking readiness, smoothing/hold settings, monitor selection, confidence and pointer ownership. It must not expose wink/blink-click or gaze-dwell actions.
- Voice is an important planned input surface, not a throwaway “soon” novelty tile. Until implemented, show it as planned/unavailable rather than pretending it is operational. The surface should provide microphone selection/permission, push-to-talk or explicit listening, visible listening indicator, supported commands (“click” / “click it”), command outcome and privacy explanation.
- Home/system must show the current pointer owner (Physical Mouse / Hand / Gaze), whether voice listening is enabled, and whether each subsystem is genuinely connected. Do not use mock values for live status.
- A gaze or hand pointer target is acted on only when a valid voice command is received and target freshness/stability/source ownership checks pass. Hand PINCH remains independently available.
- No raw audio or transcript is persisted/uploaded by default. No speaker recognition, open-ended voice assistant or arbitrary voice-triggered action.

See [11_MULTIMODAL_INTERACTION_PLAN.md](./11_MULTIMODAL_INTERACTION_PLAN.md) for command semantics, safety arbitration, privacy and acceptance requirements.
