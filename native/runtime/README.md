# GLIDE integration for Windows x64

The Windows assistant uses a single native desktop and browser agent. Python owns speech integration, tracking and the floating interface.

## Setup

Start with a working [GLIDE assistant](../../docs/27_LIVE_AGENT.md) including pywin32. Install stable Rust for x64 MSVC with rustup, Visual Studio C++ Build Tools and a Windows SDK. Close GLIDE. From the repository root in PowerShell run

~~~powershell
.\.venv\Scripts\python.exe tools/build_native.py --install-voice cohere
.\.venv\Scripts\python.exe tools/voice_preview.py --live --voice-backend rust --addressed-only
~~~

The preview prints local transcripts and final recognition delay. It cannot execute commands. Say “Glide, open Calculator” and “Glide, explain recursion”. Exit with Ctrl+C. Repeat with the Python backend for a comparison on the same microphone. Recognition speed, GPU availability and accuracy need measurement on your device.

Rebuild the helper after updating GLIDE. If the pack is already installed, run the build command without `--install-voice cohere`.

~~~powershell
.\.venv\Scripts\python.exe tools/check_native.py
.\.venv\Scripts\python.exe tools/glide.py --enable-cursor --native --liquid --engine build-windows\bin\Release\gestureflow_core.exe
~~~

## Native execution

The launcher starts one private pipe worker for each goal. The worker runs `AgentHarness::run_with_events` with a live `SteeringHub`, the indexed app catalog, UI Automation, the provider engine and the native tool executor. The Python workflow planner, browser extension relay and approval dialogs are outside this path.

**Privacy and control** · Hands-free requests can send screen information and screenshots to the [configured provider](../../README.md#models-and-local-tools). No keyboard approval is required. The native task and execution gates can still reject unsafe or stale actions. Close private windows before testing. Input already dispatched can finish after a stop.

## Windows acceptance checks

1. Run `python tools/check_native.py` to exercise the steering pipe, foreground UI Automation and speech pack. Add `--mic` for microphone capture.
2. Try a disposable desktop task and a browser task. Confirm the agent responds to an addressed goal without a keypress.
3. Pause during planning, correct the goal and resume. Check for stale actions. Say “stop” during a longer task and check input release. Repeat with **Ctrl+Shift+Q**.

Run `cargo test --locked --manifest-path native/runtime/Cargo.toml -p glide-native -p glide-agent` on Windows and `python -m pytest ai/tests/test_autonomous.py` for the bridge.

## Reuse and boundaries

A fresh machine still needs Rust, the Windows build tools and Cargo registry packages. With those dependencies cached, use `python tools/build_native.py --offline` to rebuild without network access. To populate the cache in advance, run `cargo fetch --locked --manifest-path native/runtime/Cargo.toml`. Keep your voice pack for offline recognition. Installing a new pack still downloads the model from Hugging Face and runtime files from PyPI and the Silero project. Cloud chat and web commands retain their own network requirements.

- The speech worker loads one GLIDE TranscribeEngine, its word steerer and speech corrector. GLIDE CPAL captures the default input and resamples it to 16 kHz. GLIDE keeps its existing VAD, owner checks, optional echo cancellation and interruption rules. Audio travels over inherited pipes in 16 kHz mono blocks. The assistant's configured chat provider can still receive accepted questions.
