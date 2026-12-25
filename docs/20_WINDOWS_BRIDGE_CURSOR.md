# Phase 2.1–2.4 · Windows bridge cursor

This opt-in tool moves the real cursor on the primary Windows display. It starts paused. Keep your physical mouse available. Close the preview, other GLIDE processes and any program using the camera or the shortcuts below. Use a normal desktop session with the pointer on the primary screen.

## Build and start

Use PowerShell at the repository root with the Phase 1 Python 3.11 environment, CMake and Visual Studio C++ Build Tools for x64 installed. Build the engine from this branch. An older binary lacks the movement restrictions and will be refused.

~~~powershell
cmake -S . -B build -A x64
cmake --build build --config Release --target gestureflow_core --parallel
.\.venv\Scripts\python.exe -m pip install -r ai/requirements-profile.txt
.\.venv\Scripts\python.exe tools/head_desktop.py --enable-cursor
~~~

If your CMake cache uses a different generator, use a new build directory and pass its executable via `--engine path\to\gestureflow_core.exe`. The existing head preview remains virtual. The desktop defaults match the nine-target bridge run with 110 ms smoothing, 0.65 dead zone, 1.0 sensitivity and 1.6 vertical gain. See `--help` for session overrides.

| Control | Effect |
| --- | --- |
| Ctrl+Shift+G | Global start or pause. Stay still briefly when starting. The current primary-screen pointer becomes the anchor. |
| Physical mouse activity | Pauses until explicit restart. Release buttons before starting. |
| Ctrl+Alt+Home | Global centre and recalibrate while active. |
| C | Centre while active with the GLIDE window focused. Other applications keep normal typing. |
| Ctrl+Shift+Q | Global emergency stop. Ends the engine. Restart the tool to use it again. |
| Q, Esc or close | Quit from the GLIDE window. |

The status panel shows paused, calibrating, tracking or lost. Camera frames stay local. Missing, stale or rejected poses freeze automatic motion. Explicit centring can move the cursor even if your face is missing. Short losses preserve the original neutral. Longer losses require a stable hold. If an error occurs, stop and restart from the primary display.

## Input boundary

Python starts a dedicated native process with a unique local named pipe. The native process watches its parent and requires all three global shortcuts and the mouse observer to register. The observer passes mouse input through and pauses on non-injected events. A physical mouse button held down also inhibits control. The native bridge gate invalidates old movement requests when controls change. The worker reads that state, anchors from native cursor telemetry and waits for each movement acknowledgement. Only primary-display movement and session management are allowed. Button, keyboard, scroll and legacy gesture requests are blocked. No automatic reconnect or fallback injection.

## Device acceptance

1. Start in a blank desktop area. Verify no motion before Ctrl+Shift+G. Start and hold still, then move gently in each direction.
2. Use a second application to check global pause and restart. Move the physical mouse during tracking. Confirm the cursor stays where you put it until a fresh start.
3. Cover the camera, uncover it and check recovery. Test both centre shortcuts from a corner. Confirm typing C in another window has no GLIDE effect.
4. Test emergency stop with GLIDE unfocused. Confirm the native process exits, the camera releases and a new launch starts paused.
5. Check touchpad behaviour, DPI scaling, edge reach and small targets on the actual machine. No automated clicks or drags are part of this phase.

CI uses the C++ test host with a fake backend. Real webcam, global shortcut and physical override behaviour still require interactive Windows verification.
