# GestureFlow — Home Screen Layout Fix Prompt

Give this whole file to any coding AI together with the UI repo (React/Vite, `localhost:5173`).
**Visual reference:** https://claude.ai/artifact/ELUc5WY7bZtAq4PgZACT9U (1920×1080 board). Match its structure, spacing and proportions; keep your existing colours, fonts, icons and component library where they already work.

## 0. Rules
1. Fix **layout, spacing, proportion and hierarchy** only. Do not change features, copy (except where listed), routes or state logic.
2. Use **one spacing scale** (8 px base: 8, 16, 24, 32, 48, 64, 96) and **CSS grid/flex with gaps**. No `position:absolute` for page layout, no magic pixel offsets, no per-element margins to "nudge" things.
3. Define tokens once (CSS variables) and use them everywhere. Report any value you could not map to a token.
4. Verify visually: screenshot at **1920×1080, 1440×900, 1280×720 and 390×844**, overlay the 8 px grid, and compare with the reference. Paste the screenshots. If you cannot run a browser, say so instead of claiming it looks right.

## 1. What is wrong (measured on the 1920-wide screenshot)
| # | Problem | Measured | Why it looks off |
|---|---|---|---|
| 1 | **Two disconnected clusters.** Hero text hugs the left, the orb hugs the far right. | Empty band x≈640→1450 (≈800 px) between them | No shared grid; each block is positioned independently |
| 2 | **Module row stops short.** | Cards span x=130→1440; Pause button and orb end at x≈1885 (445 px misaligned) | Cards have fixed width (~250 px) instead of filling the container |
| 3 | **Edges don't align.** | Rail left edge 20, "Engine offline" 145, heading 130; right side: Pause 1885, orb 1850, cards 1440 | No common content left/right edge |
| 4 | **Mode switch not centred.** | Pill group centre x≈438 vs viewport centre 960 | Header is a loose row, not a 3-column grid |
| 5 | **Dead vertical space.** | ≈230 px above the headline and ≈230 px between settings card and module row, while the content itself is small | Hero is not allowed to flex and fill the space |
| 6 | **Everything is under-scaled for 1920.** | Body/sub text 13–15 px, cards 250×160, settings card 360 px wide | UI sized for ~1280 and left unscaled |
| 7 | **Orb labels unreadable.** | "Snap on", "Calibrated", "720p / 30 fps" are rotated along the ring, one upside-down | Rotated text on a circle; also overlaps the ring edge |
| 8 | **Inconsistent controls.** | Toggle in settings card (cyan) vs module toggles (orange/teal gradient) at different sizes | Two switch implementations |
| 9 | **Low contrast / unclear states.** | Sub-text grey on purple ~3:1; "Voice/Macros" cards nearly invisible; orange dots on the rail unexplained | Dimming done with opacity instead of readable colours |
| 10 | **Background glows point at empty space.** | Teal glow behind bottom cards, orange glow in the empty bottom-right | Glows not tied to content |
| 11 | **No next action.** | "Engine offline" is a dead red label | Missing Start/Recalibrate affordance |

## 2. Layout system to implement
**Page grid** (desktop ≥1280): `grid-template-columns: 120px minmax(0,1fr)`; column 1 holds the rail (72 px wide pill, `margin-left:24px`, vertically centred); column 2 is `main`.
**`main`:** `max-width:1640px; padding: 0 72px 48px 0;` flex column. Left edge of `main` = single content-left edge used by logo, headline, cards. Right padding 72 px = single content-right edge used by Pause button, orb stage and module row.
**Vertical structure (1080 high):** header 104 → hero `flex:1` (centres its content) → modules block (title 40 + cards 176) → 48 bottom padding. Hero must absorb leftover height; never hard-code gaps to fill it.

### Header (104 px)
`display:grid; grid-template-columns:1fr auto 1fr; align-items:center`.
* Left: logo mark 36 px + "GestureFlow" 20/800.
* Centre: mode switch (Work / Gaming / Present), segment height 44, horizontal padding 28, gap 4, container padding 6. Truly centred (this is why it is a 3-column grid).
* Right (`justify-self:end`, gap 16): engine status ("● Engine offline", 15/600) then **Pause** button (48 high) with `Ctrl+Alt+G` chip.

### Hero (two equal columns)
`grid-template-columns:minmax(0,1fr) minmax(0,1fr); column-gap:64px; align-items:center`.
**Left column** (`max-width:600px`, flex column, gap 24): eyebrow 14/700 tracking .16em → headline **88/0.98/800**, tracking -0.03em → sub 22 px, max 520 px → CTA row (gap 16): primary **Start engine**, secondary **Recalibrate** (both 48 high) → **one** settings card (radius 24) containing both toggles as rows (padding 20×24, title 18/700, sub 15, divider inset 24).
**Right column** (flex column, centred, gap 24): orb stage 520×520 → "Control priority: 1 Mouse › 2 Hand › 3 Gaze" chips (active = the current controller).
**Orb:** ring 400 px (14 px gradient border), inner fill radial dark, "AIMING WITH" 13/700 tracking .22em, value 76/800, sub 15 "Cursor holds until you fixate". **Labels become horizontal pills** (40 high, 15/600, status dot) placed *outside* the ring at fixed positions (top-left, right-middle, bottom-left) — never rotated, never overlapping the ring.

### Modules
Section title row: "Modules" 22/700 left, "Browse library →" link right (aligned to the content edges). Grid: `repeat(5,minmax(0,1fr)); gap:24`. Card **176 high**, padding 24, radius 24, `justify-content:space-between`: top row = 52 px icon circle + switch (or "Soon" chip), bottom = name 20/700 + sub 15. "Add module" is the 5th cell, centred, dashed. Because the grid is fluid, the row now ends exactly on the right content edge.

## 3. Tokens (put in one file)
```
--s-1:8px --s-2:16px --s-3:24px --s-4:32px --s-6:48px --s-8:64px
--radius-card:24px --radius-pill:999px
--rail-w:72px --header-h:104px --card-h:176px --control-h:48px --switch:56×32
--fs-eyebrow:14 --fs-sub:15 --fs-body:16 --fs-lead:22 --fs-title:22 --fs-h1:88 --fs-orb:76
--text:#F4F0FF --text-muted:#BDB5E0 (>=7:1 on bg) --text-soft:#D9D3F2
--border:rgba(255,255,255,.12) --surface:rgba(255,255,255,.06)
```
One **Switch** component (56×32, 26 px knob, ON colour via `--c`) used in the settings card and the module cards. One **Card**, one **Pill/Chip**, one **Button** (primary/secondary), all 48 px high controls.

## 4. Elements to add (small, all already implied by the product)
1. **Start engine** primary button + **Recalibrate** secondary (replaces the dead "Engine offline" as the call to action; keep the status label in the header).
2. **Control priority** chips (Mouse › Hand › Gaze) — shows the product's core rule and fills the right column's lower space.
3. **"Soon" chip** on Voice/Macros instead of dimming the whole card; keep text ≥4.5:1.
4. Orb pills: Snap state, Calibration state, Camera format. Show "—" (never invented numbers) for any metric you don't have yet; wire real FPS/latency/gaze-error later.
5. **Separators** in the rail (core | coming soon | account) instead of unexplained orange dots.

## 5. Visual polish rules
* Move background glows behind content: violet behind the headline, magenta behind the orb, faint teal at the bottom centre. Nothing glowing over empty corners.
* Replace opacity-dimming with explicit colours; all text ≥4.5:1 (11–15 px grey labels included).
* Visible `:focus-visible` ring (2 px cyan) on every control; real `<button>`/`<a>`; switches are `<button aria-pressed>`; icon-only buttons have `aria-label`.
* Respect `prefers-reduced-motion` for any orb animation.

## 6. Responsive
* ≥1600: as above. 1280–1599: same grid, headline 72, orb 440, cards stay 5-up.
* 900–1279: hero becomes one column (orb first, centred), modules 3-up.
* <900 (phone 390): rail becomes a bottom tab bar; header collapses to logo + status + Pause; mode switch moves below; modules 1–2-up; headline 44; orb 280; no horizontal scroll.

## 7. Acceptance checklist (all must be true; paste evidence)
- [ ] Logo, headline and first module card share **one left edge**; Pause button, orb stage and last module card share **one right edge** (measure with devtools, ±1 px).
- [ ] Mode switch centre = header centre (±1 px) at all widths ≥900.
- [ ] No gap between sections exceeds 96 px at 1920×1080; no empty band wider than 96 px between hero columns' content.
- [ ] Module cards equal width, equal height (176), fill the row.
- [ ] No rotated text; no text smaller than 14 px (except the kbd chip at 13).
- [ ] One Switch component used everywhere; identical size.
- [ ] Contrast ≥4.5:1 for all text (run an automated check), keyboard focus visible, tab order = visual order.
- [ ] Screenshots at 1920×1080, 1440×900, 1280×720, 390×844 attached, plus a side-by-side with the reference.
- [ ] You stated what you could not verify.

---

## Product-direction override — 2026-10-30

This layout prompt remains valid for geometry and visual quality. Update the product semantics as follows:

- Keep Gestures as the primary surface.
- Treat Gaze as a pointer-tracking surface only; no wink/blink/dwell action controls.
- Treat Voice as an important planned core input surface (not an optional novelty module). Its UI must show mic permission/device, push-to-talk or explicit listening, listening indicator, the supported “click” / “click it” command, and privacy/status feedback. Until the engine exists, show planned/unavailable, never fake-ready.
- Show pointer ownership (Physical Mouse / Hand / Gaze) separately from voice listening state. Voice acts at the current fresh, stable pointer target; it does not move the pointer.
- Do not describe the product's interaction as gaze-first. The hierarchy is hand-primary, gaze pointer support, voice explicit action.

See [11_MULTIMODAL_INTERACTION_PLAN.md](./11_MULTIMODAL_INTERACTION_PLAN.md) for full interaction rules and acceptance gates.
