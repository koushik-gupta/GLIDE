<p align="center">
  <img src="docs/assets/glide-manta.gif" width="100%" alt="GLIDE — animated manta glider beside a pulsing voice waveform. Head, hand and voice control." />
</p>

<p align="center">
  <strong>Move the pointer with your head or hand. Use your voice for the next step.</strong><br/>
  A Windows desktop accessibility prototype with a floating assistant and optional browser automation.
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#try-it">Try it</a> ·
  <a href="#architecture">Architecture</a> ·
  <a href="#browser-extension">Browser extension</a> ·
  <a href="#privacy-and-control">Privacy</a> ·
  <a href="#development">Development</a>
</p>

---

## Meet GLIDE

The Windows assistant sends a spoken goal directly to the native Rust agent. It can use the current screen, switch windows and operate browser tabs. Actions can move the real pointer and change data without a keyboard confirmation. Start in a disposable window and keep **Ctrl+Shift+Q** available.

You can also use GLIDE without a camera, browser extension or cloud account. Start with the microphone preview, then enable the parts you need.

| Interaction | How it works | What you need |
| --- | --- | --- |
| **Head tracking** | Move from a calibrated neutral pose to steer across extended displays. | Webcam and C++ input engine |
| **Hand tracking** | Steer with your hand and use pinch gestures for pointer actions. | Webcam and hand mode |
| **Voice** | Address GLIDE, then pause, correct or stop a task. | Microphone, local recognizer and a model for general questions |
| **Guidance** | Find named controls and draw a temporary, click-through highlight. | Rust helper and an app with accessible controls |
| **Browser** | Inspect tabs and interact with accessible controls. | A browser exposing Windows accessibility and a compatible model |


<p align="center">
  <img src="docs/images/glide-assistant.png" width="65%" alt="The floating GLIDE assistant panel"/>
  <br/><sub>The floating assistant shows listening state and native agent progress.</sub>
</p>

## Quick start

**Target platform** · Windows 11 x64 · Python 3.11 · CMake · Visual Studio C++ Build Tools with a recent Windows SDK and C++/WinRT headers. The integrated assistant on this branch targets Windows. Other platform backends have different levels of support.

### 1. Check your microphone

Run these commands in PowerShell. The preview prints recognized speech and timing without controlling the desktop or sending a chat request. The first run may download model files.

~~~powershell
git clone --branch architecture/agentic-multimodal-upgrade --single-branch https://github.com/koushik-gupta/GLIDE.git
cd GLIDE
py -3.11 -m venv .venv
$py = ".\.venv\Scripts\python.exe"
& $py -m pip install --upgrade pip
& $py -m pip install -r ai/requirements.txt -r ai/requirements-voice-preview.txt
& $py tools/voice_preview.py --live
~~~

Say **“Open Calculator”** and look for the final transcript. Press **Ctrl+C** to exit the preview. Keep the same PowerShell session for the following commands.

### 2. Build the Windows components

Install stable x64 MSVC Rust with rustup. Both assistant voice backends require the native agent.

~~~powershell
& $py tools/build_native.py
cmake -S . -B build-windows -A x64
cmake --build build-windows --config Release --target gestureflow_core glide_perception glide_browser --parallel
$engine = ".\build-windows\bin\Release\gestureflow_core.exe"
~~~

### 3. Choose a launch mode

**First session** · Try voice alone with the Python recognizer. Remove `--voice-only` to use the webcam. Add `--mode hand` to start in hand mode.

~~~powershell
& $py tools/glide.py --enable-cursor --assistant --voice-only --liquid --engine $engine
~~~

**Native session** · Install stable x64 MSVC Rust with rustup. Close GLIDE, build the helper and install one voice pack. The optional microphone check opens the device twice and discards the samples.

~~~powershell
& $py tools/build_native.py --install-voice cohere
& $py tools/check_native.py --mic
& $py tools/glide.py --enable-cursor --native --liquid --engine $engine
~~~

The `--native` preset uses Rust recognition. The `--assistant` launcher uses Python recognition by default. Both use the same v5 Rust agent with live accessibility updates and streaming tool execution. A successful task can supply context to a follow-up for up to 110 seconds. Say “stop” to end the session. See [native setup](native/runtime/README.md) for optional local vision and stdio MCP. `--autonomous` remains an alias. A compatible vision model is required for tasks involving screenshots.

## Try it

Close private content before starting. A configured provider may receive screen text, images, user requests and tool outcomes. Start with “Hey GLIDE, explain machine learning.” After a successful reply finishes, you have 12 seconds to start a direct follow-up such as “Give me an example” or “Open Notepad” without repeating the wake phrase. After a pause longer than that, a failed task or a session change, say “Hey GLIDE” again. GPT-OSS receives text and accessibility data only. Choose a vision-capable model for tasks that require screenshots. Say “pause”, “resume”, or “actually…” followed by a correction while a task is running. Say “stop” to halt further input. Previously dispatched actions cannot be undone by stopping.

Set `GLIDE_MAX_AGENT_STEPS` to 1–10 planning rounds (default 10) and `--autonomous-timeout` to 10–300 seconds (default 120). Pauses count toward the deadline.

## Architecture

~~~mermaid
flowchart TD
    Speech[Local voice recognition] --> IPC[Goal and control pipe]
    IPC --> Hub[SteeringHub]
    Hub --> Agent[AgentHarness]
    Agent <--> Provider[Configured model]
    Agent --> Gate[ExecutionGate]
    Gate --> Tools[ToolExecutor]
    Tools --> Windows[Windows desktop and browser]
    Windows --> Observe[UI Automation and screen capture]
    Observe --> Agent
    Tracking[Head and hand tracking] --> Router[C++ input router]
    Router --> Windows
    Agent --> Panel[Floating assistant]
~~~

## Browser extension

Native browsing uses Windows accessibility, Chromium tab discovery and screen input. No extension pairing is required. The separate [extension](browser/) remains in the repository for legacy clients. The hands-free launcher does not start the Python relay. Browser actions can switch tabs and take foreground focus.

## Models and local tools

Local commands work without an API key. For conversation and planning, select one provider in the root `.env` file and restart GLIDE. Keep keys out of commits, logs and screenshots.

| GLIDE_PROVIDER | Configuration |
| --- | --- |
| `groq` (default) | Set `GROQ_API_KEY`. |
| `openai` or `gemini` | Set the matching `OPENAI_API_KEY` or `GEMINI_API_KEY` and `GLIDE_LLM_MODEL`. |
| `ollama` or `lmstudio` | Start the local server on port 11434 or 1234 respectively. Set `GLIDE_LLM_MODEL` to an installed model. |

The agent uses GLIDE_REASONING_MODEL when configured. On Groq, an HTTP 429 before streaming allows one attempt with a different GLIDE_FAST_MODEL on the same account. The defaults are openai/gpt-oss-120b and openai/gpt-oss-20b. Setting GLIDE_LLM_MODEL alone selects the same model for both roles and disables fallback. Select a model supporting streaming, structured tool decisions and images. A text-only model can fail on visual tasks.

## Privacy and control

| Shortcut | Effect |
| --- | --- |
| **Ctrl+Shift+G** | Arm or pause pointer control |
| **Ctrl+Shift+Q** | Emergency stop |
| **Alt+Shift+Space** | Toggle the live microphone |
| **Ctrl+Alt+Home** | Center the pointer on the current display |
| **X** | Cancel the current task from the control panel |
| **Hold Ctrl** | Keep the folded logo still while approaching it |

- Recognition runs locally. Hands-free execution has no per-step approval prompt. Use a local provider if screen data must stay on the machine.
- Set `GLIDE_PRIVATE` to additional semicolon-separated app or title exclusions in the environment. Filtering is heuristic and may miss information visible in screenshots.
- **Conversation recording is on by default** for `--native`, `--assistant` and `--autonomous`. Open `%LOCALAPPDATA%\GLIDE\Conversations` in Explorer. Each session has a `glide_debug_*.jsonl` timeline and a matching folder of microphone WAV clips. The `audio` field links to the clip. Match speech start times and turn IDs to follow recognition, interruptions, native actions, verification, replies and playback.
- These files are unredacted. Voice detection can capture background speech, including utterances GLIDE ignores. Private text spoken aloud or returned by tools may appear in the log. Get consent from anyone nearby. Delete the log and matching folder when done. They do not expire automatically. Use `--no-conversation-log` to disable this recording. Rust's own task history is separate.
- **Reliability** · Recognition, display scaling, accessibility support and playback behavior vary by device and application. Test on your target Windows machine before relying on hands-free operation.

## Development

| Area | Start here |
| --- | --- |
| Session orchestration | [Desktop launcher](tools/glide.py) · [Voice bridge](ai/src/agent_autonomous.py) · [Native worker](native/runtime/src/autonomous.rs) |
| Speech and interface | [Voice pipeline](ai/src/voice/) · [Floating UI](ai/src/island/) · [Manta renderer](ai/src/island/art.py) |
| Native components | [C++ engine](core/) · [Rust integration](native/runtime/) · [Build and acceptance checks](native/runtime/README.md) |
| Local tools | [MCP client](ai/src/agent_mcp.py) · [MCP server](ai/src/agent_server.py) · [Browser extension](browser/) |
| Guides | [Documentation index](docs/00_INDEX.md) · [Live assistant guide](docs/27_LIVE_AGENT.md) · [UI guide](docs/25_GLIDE_ISLAND.md) |

Run the focused Python tests from the repository root. The browser fixtures use Node.js, Playwright and Chromium.

~~~powershell
& $py -m pytest -q ai/tests/test_autonomous.py ai/tests/test_glide_native.py ai/tests/test_native_workflows.py ai/tests/test_phase10.py
node browser/test_observe.js
node browser/test_worker.js
& $py browser/test_dom.py
~~~

**Source credits** · GLIDE includes adapted Rust components by Ali Sharjeel and bundled Inter fonts. See the [third-party notices](native/runtime/vendor/NOTICE.md) for provenance and licensing details. The animated header uses GLIDE's own manta renderer.
