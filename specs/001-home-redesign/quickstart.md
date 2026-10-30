# Quickstart Validation Guide

**Prerequisites**:
- The GestureFlow daemon must be running (to supply IPC data).
- The `ui` directory must have dependencies installed (`npm install`).

**To Run**:
1. Navigate to the `ui` directory.
2. Run `npm run dev`.
3. Open the localhost URL in a browser or launch the native daemon window.

**Validation Scenarios**:
- **Check Layout**: Verify the Home screen renders the new Bento Grid layout matching the reference.
- **Check Telemetry**: Verify the CPU, Memory, and Latency cards display actual oscillating data, not static placeholders.
- **Check Hand Tracking**: Wave a hand in front of the camera and verify the skeleton lines render in real-time within the `<canvas>` viewport.
- **Check Assets**: Verify the isometric webcam render appears in the designated module area.
