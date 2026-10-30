# Research: UI Redesign Architecture

**Decision**: Use existing React + Vite + TailwindCSS stack with Framer Motion for animations.
**Rationale**: The repository already uses these dependencies successfully in `ui/package.json`. Introducing a new framework would violate the requirement to preserve working infrastructure.
**Alternatives considered**: Vanilla JS (too hard to maintain for complex dashboard), Vue (requires rewriting existing components).

**Decision**: Use native `<canvas>` inside a React component for the hand-tracking viewport.
**Rationale**: The tracking landmarks are received via IPC. A standard HTML5 canvas can efficiently render the connected skeleton lines (21 landmarks) at 60fps without the overhead of heavy WebGL libraries like Three.js, which are unnecessary for 2D line drawing.
**Alternatives considered**: Three.js (overkill), SVG (too slow for 60fps dynamic updates).

**Decision**: Adopt CSS variables in `styles.css` for the new "Dark Luxury" design tokens.
**Rationale**: Tailwind is already configured. Creating a set of semantic CSS variables (e.g., `--color-surface-charcoal`, `--color-accent-teal`) allows a unified redesign without polluting JSX with hardcoded hex values.
