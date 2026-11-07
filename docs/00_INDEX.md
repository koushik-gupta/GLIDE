# GestureFlow — Documentation Index

> **Single source of navigation for the entire project.**  
> Every significant decision, experiment, risk, and checklist lives in one of the documents below.  
> Update this index whenever a new document is added.

---

> **Product direction amendment (2026-10-30):** GestureFlow is hand-gesture-first, with gaze used only for smooth pointer tracking and voice used for explicit, allow-listed commands such as “click” at a gaze- or hand-positioned target. Eye-blink/wink actions are out of scope. See [11_MULTIMODAL_INTERACTION_PLAN.md](./11_MULTIMODAL_INTERACTION_PLAN.md). Phase 0 remains a documentation/research baseline, not implementation certification. Design documents describe intended architecture; [GESTUREFLOW_FULL_AUDIT_REPORT.md](./GESTUREFLOW_FULL_AUDIT_REPORT.md) remains the authority for the audited as-built snapshot.

> **Execution backlog:** [GitHub issue tracker #1 — ordered GLIDE / GestureFlow project roadmap](https://github.com/koushik-gupta/GLIDE/issues/1). It links 46 dependency-aware child issues covering stabilization through post-release iteration.

> **IPC implementation update (2026-11-03):** The cross-platform IPC implementation and test results have been recorded in [13_IPC_IMPLEMENTATION_STATUS.md](./13_IPC_IMPLEMENTATION_STATUS.md). Important: the validated implementation is on `feat/cross-platform-ipc-phase2`; it has **not** been merged into `main`. The documentation update on `main` does not imply that the implementation code is present on `main`.

> **Voice architecture update (2026-11-07):** [14_VOICE_CONTROL_ARCHITECTURE.md](./14_VOICE_CONTROL_ARCHITECTURE.md) remains the authoritative voice design. Its amendment adds closed-ontology natural-language intent/slot resolution, a live desktop context model, operation-specific window/media/pointer target resolution, bounded clarification, multi-monitor and additional ambiguity scenarios, pre-dispatch revalidation, evaluation datasets and a staged implementation sequence. The V1-G1 source implementation is on `feat/voice-v1-g1-integrated-runtime` and is **not merged into main**; the main-branch change is documentation only. G1 remains observation-only: no OS/application action dispatch is authorized by this amendment.

## Document Library

| # | File | Purpose | Audience |
|---|---|---|---|
| 01 | [PROJECT_OVERVIEW.md](./01_PROJECT_OVERVIEW.md) | Vision, product goals, non-goals, personas, honest current state | Everyone |
| 02 | [SYSTEM_ARCHITECTURE.md](./02_SYSTEM_ARCHITECTURE.md) | Runtime architecture, data-flow pipeline, ADRs, IPC protocol | Developers |
| 03 | [GESTURE_ENGINE.md](./03_GESTURE_ENGINE.md) | Gesture vocabulary, normalisation, rule-based classifier, safety engine, state machine | AI / CV Engineers |
| 04 | [ML_AND_DATASET.md](./04_ML_AND_DATASET.md) | ML strategy, model candidates, training pipeline, dataset specification, versioning | AI / ML Engineers |
| 05 | [CROSS_DEVICE_TRANSFER.md](./05_CROSS_DEVICE_TRANSFER.md) | Transfer architecture, networking, mobile PWA, spatial targeting | Backend / Networking |
| 06 | [FRONTEND_AND_UI.md](./06_FRONTEND_AND_UI.md) | Design system, pages, calibration wizard, onboarding, accessibility | UI / Frontend |
| 07 | [RESEARCH_AND_UX.md](./07_RESEARCH_AND_UX.md) | Research findings, formal experiments, UX studies, novelty assessment | Researchers / Designers |
| 08 | [ENGINEERING_QUALITY.md](./08_ENGINEERING_QUALITY.md) | Testing strategy, observability, CI/CD, performance targets, packaging | QA / DevOps |
| 09 | [ROADMAP_AND_PHASES.md](./09_ROADMAP_AND_PHASES.md) | Project roadmap, dependency graph, phase table, MVP/V1/V2 boundaries | All |
| 10 | [RISK_AND_DECISIONS.md](./10_RISK_AND_DECISIONS.md) | Risk register, technical debt rules, feature prioritisation, license inventory | All |
| 11 | [MULTIMODAL_INTERACTION_PLAN.md](./11_MULTIMODAL_INTERACTION_PLAN.md) | Accepted hand-first interaction direction: hand gestures, gaze-only pointer tracking, voice commands, arbitration, safety and privacy | All |
| 12 | [CROSS_PLATFORM_ARCHITECTURE.md](./12_CROSS_PLATFORM_ARCHITECTURE.md) | Target architecture for Windows, macOS, Linux X11 and supported Wayland sessions; platform adapters, IPC, permissions, safety, CI and migration roadmap | Developers / QA |
| 13 | [IPC_IMPLEMENTATION_STATUS.md](./13_IPC_IMPLEMENTATION_STATUS.md) | Evidence-based IPC implementation status, validation results, branch boundary and deferred hardening backlog | Developers / QA |
| 14 | [VOICE_CONTROL_ARCHITECTURE.md](./14_VOICE_CONTROL_ARCHITECTURE.md) | Approved adaptive voice architecture, supervised audio/STT worker, context anchoring, safety, adapters, verification, red-team tests and gated V1 implementation plan | Developers / QA |
| Audit | [GESTUREFLOW_FULL_AUDIT_REPORT.md](./GESTUREFLOW_FULL_AUDIT_REPORT.md) | Evidence-based implementation, test/build results, deficits, and priorities | All |
| Phase 0 | [PHASE_0_BASELINE_REVIEW.md](./PHASE_0_BASELINE_REVIEW.md) | Closure decision, review evidence, scope and maintenance rules | All |

---

## Quick Reference

> **Authoritative current snapshot (2026-10-28):** Phase 0 is **100% complete**. The later implementation estimate is **~48% of written MVP scope** and **~25–30% of a verified demonstrable MVP**. The historical quick-reference subsections below are retained for traceability only; use the [audit report](./GESTUREFLOW_FULL_AUDIT_REPORT.md) for current facts.

### 🔴 Fix These Right Now (Blocks Everything)
- **BUG-004** — `ui/app/globals.css` has `@import` inside a block → PostCSS fails → UI cannot build
- **Clutch model missing** — absolute cursor mapping must be replaced before ANY user testing
- **Safety engine missing** — system fires false activations constantly in real use

### 🟡 Current Completion Estimate
**~6–8% of a production-ready product.**  
The remaining 92–94% is documented in [ROADMAP_AND_PHASES.md](./09_ROADMAP_AND_PHASES.md).

### 🟢 Hand-Control MVP Foundation (Phases 0–6)
```
Phase 1 (Stabilise) → Phase 2 (Camera) → Phase 3 (Normalise) →
Phase 4 (Gesture Engine) → Phase 5 (Air Mouse + Clutch) → Phase 6 (Safety + Calibration)
```

The subsequent **Multimodal Interaction MVP** adds Phase 7 (formal state machine) and Phase 7A (gaze-only pointer tracking + local voice click commands). See [09_ROADMAP_AND_PHASES.md](./09_ROADMAP_AND_PHASES.md).

---

## Document Conventions

- Every document opens with a **Status** line (`✅ COMPLETE / 🔧 IN PROGRESS / 📋 PLANNED`).
- Every decision is recorded with rationale — no decision without a reason.
- `[ARCH]` prefix on git commits that change architecture documents.
- Update `Last updated` date on every edit.

---

*Index version: 1.5 — Last updated: 2026-11-07*
