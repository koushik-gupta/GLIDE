# GestureFlow — Gestures Page Layout Fix Prompt

Companion to `GESTUREFLOW_UI_FIX_PROMPT.md` (Home). **Read that file first: its rules, spacing scale (8 px), tokens, Switch/Card/Chip/Button components and acceptance method apply here unchanged.**
**Visual reference:** https://claude.ai/artifact/ELUc5WY7bZtAq4PgZACT9U — the board named **Gestures · 1920×1080** (Home is the first board; both share one shell).
Scope: layout, spacing, proportion, hierarchy, contrast. Do not change gesture logic, defaults or settings semantics. Verify with screenshots at 1920×1080, 1440×900, 1280×720, 390×844 and say what you could not verify.

## 1. What is wrong (measured on the 1920-wide screenshot)
| # | Problem | Measured | Fix |
|---|---|---|---|
| 1 | **Different shell than Home.** No logo, mode switch, status or Pause; title sits ~34 px from the top. | Home header = 104 px; here the H1 starts almost at the window edge | One shared `AppShell` (rail + header + `main`) used by every page |
| 2 | **Zig-zag list.** Rows 1, 3, 5 start at x=873, rows 2, 4, 6 at x=893. | 20 px alternating indent | One row/card component, one left edge. No per-row margin |
| 3 | **Columns end at different heights, then 350 px of dead space.** | Left ends y≈772, right y≈846, viewport bottom ≈1195 | Both columns the same height (grid `align-items:stretch` / fixed 720), page fills to the 48 px bottom padding |
| 4 | **Rows are 1000 px wide for ~250 px of text.** Switch is ~550 px from its label. | Text ends x≈1240, switch at x≈1795 | 2-column card grid (176 px cards, same as Home modules): label and switch stay in one eye span |
| 5 | **Unequal gutters/paddings.** Column gap 21 px; row gap 10 px; dial card top padding ~34 px vs bottom ~42 px | | Gap tokens: column 32, card gap 24, card padding 28×32 |
| 6 | **Live card contrast & alignment.** "LIVE RECOGNITION" pink on purple ≈ 2.5–3:1; "Armed" + helper green 13 px ≈ 3:1; "Armed" row is indented 15 px more than the chips | | Eyebrow cyan `#67E8F9`, helper `#D9D3F2` 15 px, one left padding for all rows |
| 7 | **Dials not uniform.** Different arc starts/sweeps, no units/hints, 36 px −/+ buttons | | One Dial component (spec §3), 40 px buttons, helper line under each label |
| 8 | **Under-scaled for 1920.** Row title 18, sub 13–15, cards ~75 px tall | | Card title 20/700, sub 15, controls 40–48 px |
| 9 | **Glows over empty areas.** Teal blob bottom-centre, orange bottom-right | | Violet behind live card, magenta behind the card grid, faint teal only at bottom edge |

## 2. Layout (desktop ≥1280)
* Shell identical to Home: `grid-template-columns:120px minmax(0,1fr)`; `main{max-width:1640px; padding:0 72px 48px 0}`; header 104 px (logo | centred mode switch | status + Pause). Active rail item = Gestures.
* **Title row** (flex, `align-items:flex-end`, margin-bottom 32): H1 56/800 + sub 20 on the left; secondary **Reset defaults** button (48 px) on the right edge.
* **Body grid:** `grid-template-columns:minmax(0,5fr) minmax(0,7fr); column-gap:32px; align-content:start`. Left column: flex column, gap 24, **height 720**. Right: grid of 2 equal columns, `grid-template-rows:repeat(3,176px) 120px`, gap 24 → total 720, so both columns end on the same line.
* **Left column**
  1. *Live recognition card* (padding 28×32, purple gradient surface): eyebrow 14/700 tracking .16em → state row: pose name 56/800 + muted "tracking" 18 → pose chips (Neutral · Pinch · Fist · Scroll · Open palm; 36 px high; active = gradient) → status row: green dot + **Armed** 16/700 + helper "Clicks wait 250 ms after any pose change" → **two pinch meters** (label 112 px | track 10 px high with a tick at the click threshold | mono value). All rows share the card's single left padding.
  2. *Fine-tune card* (`flex:1`, `justify-content:space-between`): header row ("Fine-tune" 18/700, "Reset" link) → three equal dial columns → each: dial 144 px, label 16/700, helper 14, −/+ buttons 40 px with `aria-label`s.
* **Right column — gesture cards (2×3) + one full-width row**
  Card (same component as Home module card): top row = 52 px gradient icon circle + Switch; bottom = name 20/700, sub 15, **trigger chip** ("Pinch · index", "Pinch · middle", "Fist", "Two fingers ↑ ↓", "Palm swipe ← →"). Order: Left click, Right click, Fist clutch, Two-finger scroll, Palm swipe. Do not include a wink-click card in the active product UI. Optional Palm swipe is shown **off but fully legible** (no opacity dimming). Wink/blink actions are excluded from the current product UI; retain legacy reference only in documentation. Last row spans both columns (120 px, dashed): + icon, "Custom gesture / Record your own", **Soon** chip.

## 3. Dial spec (identical for all three)
SVG 144×144, `<g transform="rotate(135 72 72)">`, track + value circles `r=56`, `stroke-width=12`, `stroke-linecap=round`, track `stroke-dasharray="263.9 351.86"` (270° sweep), value arc `dasharray="<fraction×263.9> 351.86"` where `fraction=(value−min)/(max−min)`. Value text centred, mono 28/700. Suggested ranges: click sensitivity 0.20–0.50 (lower = stricter), hold to confirm 40–200 ms, scroll speed 0.5–2.0×. Derive the arc from the real setting; never hard-code the dash length.

## 4. Elements added vs the current page (all small)
1. Shared header (logo, mode switch, engine status, Pause).
2. **Reset defaults** (page level) + **Reset** (dial card).
3. **Pinch meters** under the pose chips: show thumb–index and thumb–middle distance relative to the click threshold, so users can see *why* a click did or did not fire. Bind them to the real values; show "—" when the engine is offline (the mockup shows sample values only).
4. **Trigger chips** on each gesture card (what to do with the hand).
5. **Helper text** under each dial label.
6. **Soon** chip on the custom-gesture row.

## 5. Responsive
≥1600 as above. 1280–1599: same grid, H1 48, dial 128. 900–1279: body becomes one column (live card → fine-tune → gesture cards 2-up). <900: gesture cards 1-up, dials stack 3-across at 96 px or become horizontal sliders, rail becomes a bottom tab bar, no horizontal scroll.

## 6. Accessibility
Switches are `<button aria-pressed aria-label="<gesture>">`; dials expose `role="group"` with the value in text and −/+ as real buttons (or a native `<input type="range">` styled as a dial); pose chips are not interactive unless made buttons; all text ≥4.5:1 (including 14–15 px helpers); visible `:focus-visible` ring on every control; respect `prefers-reduced-motion` for any live-meter animation.

## 7. Acceptance checklist (paste evidence)
- [ ] Header, rail and spacing identical to Home (same component, not a copy).
- [ ] All six gesture cards share one left edge per column; no alternating indent anywhere.
- [ ] Left and right columns end on the **same y** (±1 px); gap from body bottom to viewport bottom ≤ 48 px at 1920×1080.
- [ ] Column gap 32, card gap 24, card padding 28×32/24 as specified; cards equal size.
- [ ] Three dials use one component and one geometry; arcs derived from values.
- [ ] Switch ↔ label distance ≤ 400 px on every card.
- [ ] No text under 14 px (kbd chip 13); contrast ≥4.5:1 verified by an automated check.
- [ ] Screenshots at the four sizes + side-by-side with the reference board; list of anything unverified.

---

## Product-direction override — 2026-10-30

This screen remains the hand gesture control surface. Hand gestures are the primary modality. Remove wink/blink-click controls from the active gesture cards; natural blinking must never activate anything. Gaze tracking and Voice commands belong to their own first-class UI surfaces, not to the hand-gesture vocabulary. The Voice surface is planned core functionality (not a novelty “soon” card) and starts with “click” / “click it” at a current, stable hand- or gaze-positioned target. Until implemented, indicate planned/unavailable honestly.

See [11_MULTIMODAL_INTERACTION_PLAN.md](./11_MULTIMODAL_INTERACTION_PLAN.md) for the full multimodal interaction contract.
