# GLIDE integration for Windows x64

GLIDE can use its local speech recognizer and Windows UI Automation independently. Both are opt-in. The existing GLIDE head and hand tracking, C++ input router, liquid-glass overlay, browser extension, conversation history, answer generation and speech playback stay in place.

## Setup

Start with a working [GLIDE assistant](../../docs/27_LIVE_AGENT.md) including pywin32. Install stable Rust for x64 MSVC with rustup, Visual Studio C++ Build Tools and a Windows SDK. Close GLIDE. From the repository root in PowerShell run

~~~powershell
.\.venv\Scripts\python.exe tools/build_native.py --install-voice cohere
.\.venv\Scripts\python.exe tools/voice_preview.py --live --voice-backend rust --addressed-only
~~~

The preview prints local transcripts and final recognition delay. It cannot execute commands. Say “Glide, open Calculator” and “Glide, explain recursion”. Exit with Ctrl+C. Repeat with the Python backend for a comparison on the same microphone. Recognition speed, GPU availability and accuracy need measurement on your device.

Rebuild the helper after updating GLIDE. If the pack is already installed, run the build command without `--install-voice cohere`. Reload the unpacked extension in Edge or Chrome after pulling browser changes. Start the assistant with the existing browser relay installed and click the extension once to connect.

~~~powershell
.\.venv\Scripts\python.exe tools/glide.py --enable-cursor --native --liquid --browser --watch-workspace --engine build-windows\bin\Release\gestureflow_core.exe
~~~

- Omit `--browser` if the relay is unavailable. UIA tab inspection is independent. “Click the first video” still uses GLIDE's connected browser extension and a current result set.
- The `--native` preset enables assistant mode, Rust voice, UI Automation, autonomous task planning, live captions and cursor avoidance. Replace it with `--assistant --rust-uia` for Python voice or `--assistant` for the original backends. Use `--portaudio` or an explicit `--device` index to keep Rust recognition with the Python microphone path.
- For Moonshine, build with `--install-voice moonshine` and add `--rust-model moonshine` at launch and preview. CPU is the baseline. Try `--rust-vulkan` separately. Use Python for forced Hindi or Bengali.
- The installer verifies upstream download sizes and hashes. Allow about 372 MB for Cohere or 333 MB for Moonshine including runtime files, plus Rust build dependencies. Models live under `%LOCALAPPDATA%\GLIDE\voice-0.6`. No new API key is required.

## Local installation check

Run `python tools/check_native.py` from the configured environment. This checks the parser with a split message, simulates a two-step task through both the agent and execution workers, matches the foreground window and sends silence to the selected recognizer. It makes no desktop changes or network requests. Add `--mic` to explicitly open the default microphone, discard samples, mute and reopen. Add `--model moonshine` or `--vulkan` to match your launch settings. A successful check does not establish recognition accuracy or latency.

## Native task execution

Rebuild with `python tools/build_native.py` after pulling this update. Run `python tools/check_native.py` before opening GLIDE. A helper that lacks the execution protocol will stop native tasks before dispatch. The existing `--native` and `--rust-uia` modes use the new worker automatically. Python-only mode keeps its existing execution path.

### Autonomous tasks

By default, native model-planned requests and recognized multi-step workflows enter `AgentHarness::run_task`. The hosted backend uses GLIDE’s provider gateway and approved tool runner. The standalone executor has no fallback path from this backend. Direct pointer commands and single local shortcuts keep their existing low-latency routes.

```mermaid
flowchart TD
    A["Voice or typed goal"] --> B["Rust agent and task record"]
    B --> C["Local plan or configured reasoning model"]
    C --> D["Validate capability IDs and arguments"]
    D --> E{"Approval needed?"}
    E -->|Yes| F["Review proposed steps"]
    F -->|Approve| G["Execution gate and tool runner"]
    E -->|No| G
    G --> H["Check local outcome"]
    H -->|Verified| I{"Work remains?"}
    I -->|Yes| C
    I -->|No| J["Show verified results"]
    H -->|Recoverable| C
    H -->|Uncertain| K["Stop without replay"]
    F -->|Cancel| K
```

For example, say “Prepare Chrome and Notepad.” Inspect the proposed steps. Press Y to approve or X to stop. Once GLIDE verifies the first window, the planner can keep the approved remainder, offer a revision, or stop. A changed plan needs fresh approval. The planner may explicitly request a further turn after an observation. Each newly proposed sequence is reviewed before dispatch. A local sequence such as “Open Notepad and Calculator” needs no model call.

In hosted mode the agent process receives the goal locally. The provider receives the original request, currently available capabilities, request-derived arguments and outcome codes such as an empty read or a reused tab. Raw window titles, tool replies, screenshots and file contents are excluded from those turns. With `--review-questions`, each additional model request waits for approval. Results are shown locally. A model answer cannot mark an action verified.

**Autonomous mode** · The explicit [Windows launch option](../../README.md#autonomous-mode-windows-experimental) starts a separate non-hosted harness worker. It uses the OpenAI BYOK provider with an image and one JSON tool decision per turn. Screen text and images are untrusted observations. The host asks for consent before sharing them, again on goal changes or resume, and on each turn with `--review-questions`. Credentials travel through inherited pipes. Keep private content off screen, including secrets in images that accessibility metadata may miss.

This path routes `execute_observed` only to the desktop policy host. It disallows local shortcuts, shell tools, browser automation bypasses and action batches. Each input requires explicit approval and a fresh target check. Steering invalidates stale proposals. Completion requires a local change and subsequent visual confirmation. The console emits `autonomous_timing` with action count and elapsed milliseconds including reviews. Windows desktop behavior still needs live validation.

The separate execution worker checks the session epoch, ordered step hashes, operation names and status codes. A mismatched receipt, cancellation or session change stops the sequence. An empty read can be replaced with another reviewed read. An absent window can lead to a proposal to launch that application. An uncertain launch, click or control change stops the task. Cancellation cannot undo actions already delivered to applications.

The overall deadline is two minutes. `GLIDE_MAX_AGENT_STEPS` sets the verified step limit from 1 to 10 and `GLIDE_MAX_RETRIES` sets the replacement limit from 0 to 2. Browser actions must end their proposed sequence. Mutating a UI control needs a standalone request. A verified launch confirms a window appeared, without establishing that a page loaded.

During UI Automation verification, focus and foreground events can wake a waiting check early. A timed check covers missed events. Read-only snapshots leave the original element bindings intact. The observer runs only for the current action and sends no UI text to the planner.

For development, run `cargo test --locked --manifest-path native/runtime/Cargo.toml` and `python -m pytest ai/tests/test_agent_execution.py ai/tests/test_agent_autonomy.py`. The pipe tests need a built helper and simulate desktop and browser effects. Validate real Windows behavior separately with the examples below.

## Workflows to try

| Say | Expected result |
| --- | --- |
| “Prepare Chrome and Notepad” | With a configured model, show planning progress. Check the complete plan before approving with Y. X cancels. |
| “Show me where the Settings button is” | Show a temporary click-through box for a unique accessible name. For ambiguous names use “list controls” first. |
| “Switch to the Gmail tab” | Require confirmation, match one accessible tab in the foreground browser, select it without cursor input and check the selected title. |
| “What changed in this window?” | With `--watch-workspace`, compare the last two distinct sets of up to 32 filtered control names. Switching windows or titles invalidates the comparison. |
| “Search YouTube for Python and play the second video” | With the model and optional HTTPS access configured, review a search followed by a ranked result action. The extension checks the target and playback. Autoplay restrictions can prevent verification. |
| “Create a draft saying First paragraph”, “Append Second paragraph to my draft”, “Undo last draft edit” | Confirm each change. Every revision creates a separate text file. The current session retains up to five versions in memory. No existing files are overwritten. |
| “Read the README” or “List project files” | Set `$env:GLIDE_PROJECT = (Get-Location).Path` before launch in a trusted project. Approve the local read. The bundled MCP server exposes only the configured root’s README.md preview and a limited source file listing for these commands. |

The watcher uses accessibility and window metadata. It does not collect general desktop pixels. An app can omit accessible labels. Use `GLIDE_PRIVATE` to exclude sensitive apps, titles and labels. Project summaries and UI results stay out of model prompts. The bundled MCP server is read-only. Its tool calls are available to a process that launches the server with the project variable set. Unset the variable to disable those project reads.

## Model selection

Set `GLIDE_PROVIDER` in the repository root .env or environment. Restart after changing providers. Groq remains the default. For other providers choose a supported `GLIDE_LLM_MODEL`, or set both `GLIDE_FAST_MODEL` and `GLIDE_REASONING_MODEL`. Model capabilities vary. Structured requests need JSON schema support and live chat needs streaming. A rejected request will not be silently forwarded to another provider.

| Provider | Configuration |
| --- | --- |
| groq | GROQ_API_KEY |
| openai | OPENAI_API_KEY |
| gemini | GEMINI_API_KEY through the OpenAI-compatible endpoint |
| ollama | Local server on 127.0.0.1 port 11434 with the chosen model installed |
| lmstudio | Local server on 127.0.0.1 port 1234 with the chosen model loaded |

External provider keys are omitted from local HTTP requests. The user controls whether the chosen local server uses a local model. Use `--review-questions` to review questions before sending.

## Windows acceptance checks

1. Ask for an explanation, interrupt with “Glide stop”, then say “continue explaining”. Verify that a new question works after interruption. Use headphones. Add `--addressed-only` in noisy rooms and prefix every request with “Glide”. Test “click” with head tracking armed and the pointer steady over a harmless target. Say “what’s left?” during a running task to hear progress.
2. With an ordinary window in front, try “list visible controls”, “find the Settings button” and “open Notepad then list controls”. Try “which tab has Gmail open” in a supported browser. Only available UIA labels can be found. Set `GLIDE_PRIVATE` to semicolon-separated app or title fragments before launch to exclude additional windows. Verify that protected windows return no labels.
3. In a disposable test window, ask “focus field Search” or “check box Word wrap” using the exact accessible name. Confirm with Y or cancel with X. Switch windows before confirming and verify rejection. Duplicate names, unavailable targets and uncertain states must stop the action. Check the window before retrying after any timeout. A dispatched action can finish after cancellation.

## Reuse and boundaries

All six GLIDE crates, the voice installer and embedded fonts are checked into [vendor](vendor/). See [source and license notices](vendor/NOTICE.md). The build compiles these files directly. There is no external clone, submodule, source download or upstream availability check. Edit the local Rust files and rebuild with the same command.

A fresh machine still needs Rust, the Windows build tools and Cargo registry packages. With those dependencies cached, use `python tools/build_native.py --offline` to rebuild without network access. To populate the cache in advance, run `cargo fetch --locked --manifest-path native/runtime/Cargo.toml`. Keep your voice pack for offline recognition. Installing a new pack still downloads the model from Hugging Face and runtime files from PyPI and the Silero project. Cloud chat and web commands retain their own network requirements.

- The speech worker loads one GLIDE TranscribeEngine, its word steerer and speech corrector. GLIDE CPAL captures the default input and resamples it to 16 kHz. GLIDE keeps its existing VAD, owner checks, optional echo cancellation and interruption rules. Audio travels over inherited pipes in 16 kHz mono blocks. The assistant's configured chat provider can still receive accepted questions.
- The desktop worker uses UiaEngine, candidate ranking, ExecutionGate, live target checks and post-action verification. GLIDE validates the full workflow, checks the foreground app and requests confirmation for changes. Only read operations can follow a named app launch. A second authorization check runs just before dispatch. Verification can repeat observations without repeating a mutation.
- Labels are filtered locally and treated as private tool results. Filtering is heuristic. No generic shell, free-form model dispatch, unattended clicks or external desktop app is enabled. No native worker listens on a network port.
