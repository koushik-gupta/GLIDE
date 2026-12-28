# BUADive integration for Windows x64

GLIDE can use BUADive's local speech recognizer and Windows UI Automation independently. Both are opt-in. The existing GLIDE head and hand tracking, C++ input router, liquid-glass overlay, browser extension, conversation history, answer generation and speech playback stay in place.

## Setup

Start with a working [GLIDE assistant](../../docs/27_LIVE_AGENT.md) including pywin32. Install stable Rust for x64 MSVC with rustup, Visual Studio C++ Build Tools and a Windows SDK. Close GLIDE. From the repository root in PowerShell run

~~~powershell
.\.venv\Scripts\python.exe tools/build_buadive.py --install-voice cohere
.\.venv\Scripts\python.exe tools/voice_preview.py --live --voice-backend rust --addressed-only
~~~

The preview prints local transcripts and final recognition delay. It cannot execute commands. Say “Glide, open Calculator” and “Glide, explain recursion”. Exit with Ctrl+C. Repeat with the Python backend for a comparison on the same microphone. Recognition speed, GPU availability and accuracy need measurement on your device.

To start the full assistant with the existing browser relay installed, run

~~~powershell
.\.venv\Scripts\python.exe tools/glide.py --enable-cursor --assistant --liquid --live-captions --browser --voice-backend rust --rust-uia --engine build-windows\bin\Release\gestureflow_core.exe
~~~

- Omit `--browser` if the relay is unavailable. UIA tab inspection is independent. “Click the first video” still uses GLIDE's connected browser extension and a current result set.
- For UIA alone, omit `--install-voice cohere` during build and `--voice-backend rust` at launch. Omit both native flags to restore the original backends.
- For Moonshine, build with `--install-voice moonshine` and add `--rust-model moonshine` at launch and preview. CPU is the baseline. Try `--rust-vulkan` separately. Use Python for forced Hindi or Bengali.
- The installer verifies upstream download sizes and hashes. Allow about 372 MB for Cohere or 333 MB for Moonshine including runtime files, plus Rust build dependencies. Models live under `%LOCALAPPDATA%\GLIDE\voice-0.6`. A compatible existing `BUADive-Computer\voice-0.6` pack under local app data can be reused by skipping installation. No new API key is required.

## Windows acceptance checks

1. Ask for an explanation, interrupt with “Glide stop”, then say “continue explaining”. Verify that a new question works after interruption. Use headphones. Add `--addressed-only` in noisy rooms and prefix every request with “Glide”. Native speech lacks Whisper confidence values, so high-risk direct pointer commands such as bare clicks are withheld.
2. With an ordinary window in front, try “list visible controls”, “find the Settings button” and “open Notepad then list controls”. Try “which tab has Gmail open” in a supported browser. Only available UIA labels can be found. Set `GLIDE_PRIVATE` to semicolon-separated app or title fragments before launch to exclude additional windows. Verify that protected windows return no labels.
3. In a disposable test window, ask “focus field Search” or “check box Word wrap” using the exact accessible name. Confirm with Y or cancel with X. Switch windows before confirming and verify rejection. Duplicate names, unavailable targets and uncertain states must stop the action. Check the window before retrying after any timeout. A dispatched action can finish after cancellation.

## Reuse and boundaries

All six BUADive crates, the voice installer and embedded fonts are checked into [vendor](vendor/). See [source and license notices](vendor/NOTICE.md). The build compiles these files directly. There is no BUADive clone, submodule, source download or upstream availability check. Edit the local Rust files and rebuild with the same command.

A fresh machine still needs Rust, the Windows build tools and Cargo registry packages. With those dependencies cached, use `python tools/build_buadive.py --offline` to rebuild without network access. To populate the cache in advance, run `cargo fetch --locked --manifest-path native/buadive/Cargo.toml`. Keep your voice pack for offline recognition. Installing a new pack still downloads the model from Hugging Face and runtime files from PyPI and the Silero project. Cloud chat and web commands retain their own network requirements.

- The speech worker loads one BUADive TranscribeEngine, its word steerer and speech corrector. GLIDE keeps its existing microphone, VAD, owner checks, optional echo cancellation and interruption rules. Audio travels over inherited pipes in 16 kHz mono blocks. The assistant's configured chat provider can still receive accepted questions.
- The desktop worker uses UiaEngine, candidate ranking, ExecutionGate, live target checks and post-action verification. GLIDE validates the full workflow, checks the foreground app and requests confirmation for changes. Only read operations can follow a named app launch. A second authorization check runs just before dispatch. Verification can repeat observations without repeating a mutation.
- Labels are filtered locally and treated as private tool results. Filtering is heuristic. No generic shell, free-form model dispatch, unattended clicks or full BUADive desktop app is enabled. Neither worker listens on a network port.
