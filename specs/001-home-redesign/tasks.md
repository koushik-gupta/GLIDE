---
description: "Task list for GestureFlow Home UI redesign"
---

# Tasks: UI Redesign - Home Screen

**Input**: Design documents from `/specs/001-home-redesign/`

**Prerequisites**: plan.md, spec.md, research.md, data-model.md, quickstart.md

**Organization**: Tasks are grouped by user story to enable independent implementation and testing of each story.

## Format: `[ID] [P?] [Story] Description`

- **[P]**: Can run in parallel (different files, no dependencies)
- **[Story]**: Which user story this task belongs to (e.g., US1, US2, US3)
- Exact file paths are included in descriptions

---

## Phase 1: Setup (Existing-system verification)

**Purpose**: Project initialization and basic structure

- [x] T001 Verify GestureFlow IPC daemon runs and outputs telemetry on port/IPC channel expected by UI
- [x] T002 [P] Verify Vite dev server builds the existing application successfully in `ui/`
- [x] T003 [P] Create `ui/src/components/dashboard/` directory for the new components

---

## Phase 2: Foundational (Design Tokens & Styling)

**Purpose**: Core infrastructure that MUST be complete before ANY user story can be implemented

**⚠️ CRITICAL**: No user story work can begin until this phase is complete

- [x] T004 Update `ui/src/styles.css` with CSS variables for the Dark Luxury aesthetic (`--color-surface-charcoal`, `--color-accent-teal`, etc.)
- [x] T005 [P] Create a generic `DashboardCard.jsx` wrapper component in `ui/src/components/dashboard/DashboardCard.jsx` with glassmorphism and thin borders
- [x] T006 Update the global application background and default text colors in `ui/src/styles.css`

**Checkpoint**: Foundation ready - user story implementation can now begin in parallel

---

## Phase 3: User Story 1 - Live Hand-Tracking Visualization (Priority: P1) 🎯 MVP

**Goal**: A prominent live hand-tracking viewport displaying landmarks, skeleton, FPS, and confidence.

**Independent Test**: Can be tested by ensuring the viewport displays actual tracking data (landmarks, skeleton, FPS, confidence) when the camera is active.

### Implementation for User Story 1

- [x] T007 [P] [US1] Create `HandViewport.jsx` in `ui/src/components/dashboard/HandViewport.jsx` using a `<canvas>` element and `DashboardCard` wrapper
- [x] T008 [US1] Implement a `requestAnimationFrame` render loop in `HandViewport.jsx` to draw connected skeleton lines using `landmarks` prop
- [x] T009 [US1] Ensure `HandViewport.jsx` handles missing tracking data, tracking loss, and correctly cleans up the animation frame on unmount
- [x] T010 [US1] Overlay tracking status, confidence score, and tracking FPS in the corner of `HandViewport.jsx`
- [x] T011 [US1] Integrate `HandViewport.jsx` into `ui/src/screens/Home.jsx` and pass existing IPC hand-tracking state to it

**Checkpoint**: At this point, User Story 1 should be fully functional and testable independently

---

## Phase 4: User Story 2 - System Telemetry and Operational Status (Priority: P2)

**Goal**: Display system operational status (CPU, memory, latency, FPS) and the status of modules in a clean dashboard.

**Independent Test**: Can be tested by verifying the metrics match the backend data (no mock data) and module statuses are accurate.

### Implementation for User Story 2

- [x] T012 [P] [US2] Create `TelemetryCard.jsx` in `ui/src/components/dashboard/TelemetryCard.jsx` to display a single metric (value and label)
- [x] T013 [P] [US2] Create `StatusList.jsx` in `ui/src/components/dashboard/StatusList.jsx` to show camera, tracking, cursor, and media control statuses
- [x] T014 [US2] Integrate the `TelemetryCard` components into `ui/src/screens/Home.jsx` for CPU, Memory, Latency, and FPS, wiring them to existing backend IPC state (no mock data)
- [x] T015 [US2] Integrate `StatusList` into `ui/src/screens/Home.jsx` wiring it to real module connection states

**Checkpoint**: At this point, User Stories 1 AND 2 should both work independently

---

## Phase 5: User Story 3 - Quick Settings and Navigation (Priority: P3)

**Goal**: Quickly access active profiles, quick settings, and navigate to other pages.

**Independent Test**: Can be tested by clicking navigation items and adjusting quick settings.

### Implementation for User Story 3

- [x] T016 [P] [US3] Create `QuickSettings.jsx` in `ui/src/components/dashboard/QuickSettings.jsx` containing sliders for cursor sensitivity, volume, and brightness
- [x] T017 [P] [US3] Create `ActiveProfile.jsx` in `ui/src/components/dashboard/ActiveProfile.jsx` to display and change the current configuration profile
- [x] T018 [US3] Wire up `QuickSettings.jsx` in `ui/src/screens/Home.jsx` to invoke existing configuration update functions
- [x] T019 [US3] Ensure the existing sidebar navigation in `Home.jsx` or the root layout remains functional and styled to match the new dark aesthetic

**Checkpoint**: All user stories should now be independently functional

---

## Phase 6: Polish, Assets, Error States, & Validation

**Purpose**: Improvements that affect multiple user stories

- [x] T020 Integrate the generated `ui/public/assets/models/webcam.png` into a decorative card in the Bento grid
- [x] T021 Implement polished disconnected/error states for the `HandViewport` when the camera is denied or unplugged
- [x] T022 Audit `Home.jsx` for keyboard accessibility and focus states
- [x] T023 Run the application locally and perform visual validation against the supplied design reference (check spacing, glow, typography)
- [x] T024 Perform resize testing to ensure the Bento Grid is responsive (using Flexbox/Grid constraints in Tailwind)

---

## Dependencies & Execution Order

### Phase Dependencies

- **Setup (Phase 1)**: No dependencies - can start immediately
- **Foundational (Phase 2)**: Depends on Setup completion - BLOCKS all user stories
- **User Stories (Phase 3+)**: All depend on Foundational phase completion
  - User stories can then proceed in parallel (if staffed)
  - Or sequentially in priority order (P1 → P2 → P3)
- **Polish (Final Phase)**: Depends on all desired user stories being complete

### Parallel Opportunities

- All Setup tasks marked [P] can run in parallel
- All Foundational tasks marked [P] can run in parallel (within Phase 2)
- Once Foundational phase completes, User Stories 1, 2, and 3 can start in parallel
- `TelemetryCard` and `StatusList` components can be built at the same time

---

## Implementation Strategy

### Incremental Delivery

1. Complete Setup + Foundational → Foundation ready
2. Add User Story 1 (HandViewport) → Test independently → Validate MVP
3. Add User Story 2 (Telemetry/Status) → Test independently
4. Add User Story 3 (Quick Settings) → Test independently
5. Complete Polish Phase → Final visual validation

## Notes

- [P] tasks = different files, no dependencies
- [Story] label maps task to specific user story for traceability
- Each user story should be independently completable and testable
- Commit after each task or logical group
- Stop at any checkpoint to validate story independently
