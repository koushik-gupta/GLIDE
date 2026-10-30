# Implementation Plan: Home Screen Redesign

**Branch**: `[001-home-redesign]` | **Date**: 2026-10-09 | **Spec**: [specs/001-home-redesign/spec.md](spec.md)

## Summary

Redesign the GestureFlow desktop application's Home screen to match a premium "Dark Luxury + Minimalism" hardware-control aesthetic using a Bento Grid layout, while preserving all existing IPC functionality, hand-tracking pipelines, and telemetry data.

## Technical Context

**Language/Version**: React 19, JavaScript/JSX, Vite 7
**Primary Dependencies**: TailwindCSS v4, Framer Motion v13.5, Lucide React
**Storage**: Existing JSON configuration persistence (no new storage needed)
**Testing**: Manual visual and runtime validation
**Target Platform**: Desktop WebView2 via Rust Daemon
**Project Type**: Desktop Application UI
**Performance Goals**: 60fps for hand-tracking canvas rendering
**Constraints**: Must use existing IPC and telemetry; no mock data allowed
**Scale/Scope**: Single complex dashboard screen with live real-time visualizers

## Constitution Check

*GATE: Passed. No new languages or heavy frameworks introduced. UI remains lightweight and fits the existing architecture.*

## Project Structure

### Documentation (this feature)

```text
specs/001-home-redesign/
├── plan.md              # This file
├── research.md          
├── data-model.md        
└── quickstart.md        
```

### Source Code (ui/)

```text
src/
├── screens/
│   └── Home.jsx             # Target for complete visual overhaul
├── components/
│   ├── dashboard/           # New folder for dashboard components
│   │   ├── HandViewport.jsx # Canvas renderer for landmarks
│   │   ├── TelemetryCard.jsx
│   │   ├── StatusList.jsx
│   │   └── QuickSettings.jsx
│   └── ...                  # Existing components (SideNav, etc.)
└── styles.css               # Update with new design tokens
public/
└── assets/
    └── models/
        ├── webcam.png       # Angular hardware render
        └── hand.png         # Skeleton graphic
```

**Structure Decision**: Keep the existing React SPA structure. We will create a `dashboard` subfolder in `components` to organize the new Bento Grid cards cleanly, and update `Home.jsx` to compose them.

## Target Architecture vs Build Architecture

**Build Architecture (Current Scope)**:
- Create isolated React components for each dashboard card.
- Use native HTML5 `<canvas>` inside `HandViewport.jsx` to render the IPC landmark payload.
- Update `styles.css` with semantic CSS variables (`--surface-charcoal`, `--accent-teal`).
- Wire the existing state variables (CPU, Memory, Landmarks) directly into the new components.

**Target Architecture (Future)**:
- Extract all IPC listening logic into custom React hooks (e.g., `useTelemetry()`, `useHandTracking()`) to decouple state from UI components.

## Implementation Steps

1. **Design Tokens**: Update `styles.css` with the new color palette, glassmorphism utilities (`backdrop-blur`), and Bento Grid layout classes.
2. **Component Scaffolding**: Create the dumb visual components (`TelemetryCard`, `StatusList`, etc.) and populate them with the new dark luxury aesthetic.
3. **Canvas Integration**: Implement `HandViewport.jsx` using a `useRef` to a `<canvas>` element. Write a 2D render loop that draws connected lines based on the `landmarks` prop.
4. **Assembly & Wiring**: Rewrite `Home.jsx` to use the new layout. Replace the old layout with the Bento Grid, passing the existing IPC state down to the new components.
5. **Asset Integration**: Place the generated `webcam.png` in the appropriate branding or product card.
6. **Refinement**: Test responsive window resizing and tune hover/active states.

## Risks and Mitigations

- **Risk**: The `<canvas>` rendering causes React to re-render too often and drops frames.
  - **Mitigation**: Ensure the canvas drawing loop is decoupled from React state updates using a `requestAnimationFrame` loop that reads from a mutable `useRef` containing the latest landmarks.
