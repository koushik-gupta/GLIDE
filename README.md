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

Imagine you're writing code and want to look up a tutorial. Say **“Search YouTube for dynamic programming and play the second video.”** With the browser extension connected, GLIDE can search in a background tab, check the result twice and report whether playback started. Your pointer stays where you left it.

You can also use GLIDE without a camera, browser extension or cloud account. Start with the microphone preview, then enable the parts you need.

| Interaction | How it works | What you need |
| --- | --- | --- |
| **Head tracking** | Move from a calibrated neutral pose to steer across extended displays. | Webcam and C++ input engine |
| **Hand tracking** | Steer with your hand and use pinch gestures for pointer actions. | Webcam and hand mode |
| **Voice** | Give local commands, interrupt replies and pick up a recent explanation. | Microphone, local recognizer and a model for general questions |
| **Guidance** | Find named controls and draw a temporary, click-through highlight. | Rust helper and an app with accessible controls |
| **Browser** | Search granted sites, inspect controls, compare prices, follow links and fill labelled fields. | Chrome or Edge, a configured model and the paired extension |
| **Productivity** | Save draft revisions, inspect a project README and check Python syntax locally. | Bundled tools and an explicitly configured folder for project reads |

<p align="center">
  <img src="docs/images/glide-assistant.png" width="65%" alt="The floating GLIDE assistant panel"/>
  <br/><sub>The floating assistant shows listening state, progress and requests for confirmation.</sub>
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

~~~powershell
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
& $py tools/glide.py --enable-cursor --native --liquid --watch-workspace --engine $engine
~~~

The `--native` preset enables Rust voice, Windows UI Automation, streamed app planning, live captions and cursor avoidance. Add `--browser` after [pairing the extension](#browser-extension). For Python speech with native desktop tools, use `--assistant --rust-uia` instead of `--native`.

> [!IMPORTANT]
> The desktop launcher can move the real pointer and perform actions. Start with a harmless window and keep a physical mouse available. **Ctrl+Shift+Q** is the emergency stop.

### Autonomous mode (Windows, experimental)

Hosted mode remains the default. To opt in, rebuild the native helper and select `GLIDE_PROVIDER=openai` in your local environment. Set `OPENAI_API_KEY` privately and choose a model supporting images and JSON tool decisions with `GLIDE_LLM_MODEL`. An explicit `GLIDE_REASONING_MODEL` takes priority. Keep keys out of the command line and source control.

~~~powershell
& $py tools/build_native.py
& $py tools/glide.py --enable-cursor --assistant --autonomous --voice-only --liquid --engine $engine
~~~

Say “Hey GLIDE” followed by the complete goal. **Before sharing, close private content.** After consent, OpenAI receives your goal, corrections, prior actions, foreground window title, visible control labels and a screenshot on each planning turn. GLIDE checks privacy exclusions and UI Automation password flags before sharing. Filtering cannot identify every secret in pixels or custom controls. Add app or title exclusions via `GLIDE_PRIVATE`. Use `--review-questions` for a new prompt on every model turn.

Review each proposed pointer or keyboard input against the actual window. Every input needs separate approval, including clicks and Enter. Decline unexpected instructions from a page or document. A changed target invalidates approval. GLIDE checks for screen changes and asks the model to verify the intended effect. This can miss changes or mistake unrelated animation for progress. Unsupported controls or repeated uncertainty can stop a task.

Say “pause”, “resume”, “actually…” with a correction, or “stop”. Stopping prevents further input and cannot undo completed actions. Pausing counts toward the deadline. Set `GLIDE_MAX_AGENT_STEPS` to 1–10 (default 10) and `--autonomous-timeout` to 10–300 seconds (default 120). Omit `--autonomous` to return to hosted mode.

## Try it

| Say | What to look for |
| --- | --- |
| “Click”, “Double click” or “Right click” | In armed head mode, keep the target still until the click is acknowledged. |
| “What’s left?” | During a running native task, GLIDE reports the step number. Recent verification counts stay available in the same session for two minutes. |
| “Hold” → move your head → “Release” | With head tracking armed, keep still until **Holding** appears. GLIDE releases after eight seconds or if tracking is lost. |
| “Scroll down” → “Scroll up” → “Stop scrolling” | Point at the area to scroll. Each direction runs for up to three seconds. |
| “Close Notepad” | GLIDE requests a normal close for one matching window. You handle any save prompt. |
| “Search YouTube for jazz” | With the extension connected, GLIDE reuses a regular YouTube tab. Add “in a new tab” to keep the current page. |
| “Center” or “Calibrate” | The pointer returns to the current monitor's center. Hold still during calibration. |
| “Explain recursion” → “Glide stop” → “Continue explaining” | With a model configured, GLIDE can resume a recent answer or restart the interrupted question within the same session. The bookmark lasts up to two minutes. |
| “Open Notepad then list controls” | The native worker checks the foreground application before reading its controls. |
| “Show me where the Settings button is” | A mint outline appears around a unique accessible match. Try “List controls” to check the exact name. |
| “What changed in this window?” | Native workspace watching compares recent filtered control names within the same window. |
| “Which tab has Gmail open?” | Windows UI Automation checks accessible tab titles in the foreground browser. |
| “Click the first video” | The extension finds ranked links in the current page, validates the first target and opens it in place. Ask to play it to check playback too. |
| “Create a draft saying First paragraph” → “Append more details to my draft” | Each confirmed edit saves a separate copy. “Undo last draft edit” saves the preceding version again. |

## Architecture

### Desktop control

Python coordinates tracking, speech and the interface. The C++ engine owns pointer input. Native accessibility operations and browser requests use separate channels so supported tasks can leave the pointer alone.

~~~mermaid
flowchart TB
    Cam["Webcam"] --> Track["Head or hand tracking"]
    Mic["Microphone"] --> Speech["Local speech recognition"]
    Track --> Control["Python session controller"]
    Speech --> Control
    Control --> UI["PySide6 floating assistant"]
    Control -->|Windows named pipe| Core["C++ input router"]
    Core --> Pointer["Windows pointer and buttons"]
    Control --> Policy["Task policy and approval"]
    Policy --> Rust["Rust UI Automation"]
    Policy --> Web["Browser relay"]
    Policy --> MCP["Local MCP tools"]
    Rust --> Result["Observe and report outcome"]
    Web --> Result
    MCP --> Result
    Result --> UI
    classDef accent fill:#103932,stroke:#6ddbb1,color:#e1fff3
    class Control,Policy,Result accent
~~~

### Voice and task routing

The microphone feeds one selected recognizer. Partial transcripts support captions and interruption. A completed request goes through local routing before any model-assisted planning.

~~~mermaid
flowchart TD
    Audio["Speech activity"] --> Decode["Whisper or native recognition"]
    Decode --> Filter{"Addressed to GLIDE?"}
    Filter -->|No| Ignore["Discard"]
    Filter -->|Yes| Intent{"Request type"}
    Intent -->|Stop| Cancel["Cancel active work"]
    Intent -->|Known task| Check["Validate supported steps"]
    Intent -->|Question| Chat["Selected chat model"]
    Intent -->|Complex task| Plan["Stream or generate plan"]
    Plan --> Check
    Check --> Review{"Review required?"}
    Review -->|Yes| Confirm{"Approved with Y?"}
    Confirm -->|No| Cancel
    Confirm -->|Yes| Run["Run and verify each step"]
    Review -->|No| Run
    Run --> Feedback["Display result"]
    Chat --> Feedback
    Chat --> Voice["Stream spoken sentences"]
~~~

The Rust planner parses supported app steps as they arrive. GLIDE waits for the complete validated plan and approval before dispatching model-generated actions. A failed verification stops the workflow. Cancellation cannot undo an action already sent.

## Browser extension

The [GLIDE Local Browser extension](browser/) connects a Chrome or Edge tab to the local relay. It can read webpage structure that desktop accessibility APIs may omit. GLIDE's tracking, chat and native tab inspection can run without it.

~~~mermaid
sequenceDiagram
    participant G as GLIDE
    participant R as Native relay
    participant E as Extension
    participant Y as Granted HTTPS tab
    G->>R: Reviewed action and semantic target
    R->>E: Request with expiry
    E->>Y: Resolve role, label and position
    Y-->>E: Element identity and document
    E->>Y: Recheck target before opening
    alt Same target and valid request
        E->>Y: Apply once and check the result
        E-->>R: Verified or unverified
    else Tab or result changed
        E-->>R: Stop without replaying
    end
    R-->>G: Report outcome
~~~

<details>
<summary><strong>Pair Chrome or Edge</strong></summary>

1. Visit `edge://extensions` or `chrome://extensions`. Enable Developer mode, choose **Load unpacked** and select the repository's `browser` folder.
2. Pin the extension and copy its ID. Replace `YOUR_EXTENSION_ID` below. Use `chrome` in place of `edge` for Chrome.
3. Reload **GLIDE Local Browser 2.0.0** after updating. For background searches across sites, open **Extension options → Allow all HTTPS sites**. This optional permission can be revoked there.
4. Configure the model, launch GLIDE with browser support and click the extension once on an ordinary HTTPS page.

~~~powershell
& $py tools/register_browser.py edge YOUR_EXTENSION_ID
& $py tools/glide.py --enable-cursor --native --liquid --browser --watch-workspace --engine $engine
~~~

**Tab choice** · The extension uses granted tabs in the paired window. For a named destination it prefers the active match, then a recent match. It opens a tab if needed or when the approved plan specifies a new tab. Reuse can replace a playing video. An unnamed action continues in the same task tab. Use `--foreground-browser` to bring targeted sites forward.

**How it works** · The [browser action schema](ai/src/agent_web.py) gives the planner the available operations. Review the target, position and values before approving. The [DOM adapter](browser/dom.js) resolves the current controls locally, including open shadow roots. Try “Highlight the fifth result”, “Fill City with Kolkata” or “Go back and play the next result”. The hosted browser adapter keeps page text outside the model prompt. Autonomous mode can share visible page text and images. [More examples and limits](docs/27_LIVE_AGENT.md).

**ON** means the native messaging port opened. Page permissions, consent dialogs, ads and autoplay restrictions can still affect results. Reload the extension after browser code updates. Register again if its ID or build location changes.

</details>

## Models and local tools

Local commands work without an API key. For conversation and planning, select one provider in the root `.env` file and restart GLIDE. Keep keys out of commits, logs and screenshots.

| GLIDE_PROVIDER | Configuration |
| --- | --- |
| `groq` (default) | Set `GROQ_API_KEY`. |
| `openai` or `gemini` | Set the matching `OPENAI_API_KEY` or `GEMINI_API_KEY` and `GLIDE_LLM_MODEL`. |
| `ollama` or `lmstudio` | Start the local server on port 11434 or 1234 respectively. Set `GLIDE_LLM_MODEL` to an installed model. |

Use `GLIDE_FAST_MODEL` and `GLIDE_REASONING_MODEL` for separate routing. Streaming and structured responses depend on the selected model.

To enable the bundled read-only MCP project tools, set `$env:GLIDE_PROJECT = (Get-Location).Path` in a trusted project folder before launching GLIDE. Try **“Read the README”** or **“List project files.”** Remove the variable to disable these reads.

## Privacy and control

| Shortcut | Effect |
| --- | --- |
| **Ctrl+Shift+G** | Arm or pause pointer control |
| **Ctrl+Shift+Q** | Emergency stop |
| **Alt+Shift+Space** | Toggle the live microphone |
| **Ctrl+Alt+Home** | Center the pointer on the current display |
| **Y** / **X** | Confirm a pending proposal or cancel |
| **Hold Ctrl** | Keep the folded logo still while approaching it |

- **Audio** · Recognition runs locally. Accepted chat and planning requests can reach your chosen provider. Use `--review-questions` to review requests first.
- **Screen** · Workspace watching uses window and accessibility metadata. Autonomous mode separately shares foreground screenshots after consent. It cannot interpret every pixel, diagram or PDF. Use `GLIDE_PRIVATE` for additional semicolon-separated app or title exclusions. Filtering is heuristic.
- **History** · Local conversation logs are enabled by default. Use `--no-conversation-log` to disable them. Drafts are saved under `%LOCALAPPDATA%\GLIDE\Drafts`.
- **Reliability** · Recognition, display scaling, accessibility support and playback behavior vary by device and application. Test on your target Windows machine before relying on hands-free operation.

## Development

| Area | Start here |
| --- | --- |
| Session orchestration | [Desktop launcher](tools/glide.py) · [Task policy](ai/src/agent_policy.py) · [Workflows](ai/src/agent_workflow.py) |
| Speech and interface | [Voice pipeline](ai/src/voice/) · [Floating UI](ai/src/island/) · [Manta renderer](ai/src/island/art.py) |
| Native components | [C++ engine](core/) · [Rust integration](native/runtime/) · [Build and acceptance checks](native/runtime/README.md) |
| Local tools | [MCP client](ai/src/agent_mcp.py) · [MCP server](ai/src/agent_server.py) · [Browser extension](browser/) |
| Guides | [Documentation index](docs/00_INDEX.md) · [Live assistant guide](docs/27_LIVE_AGENT.md) · [UI guide](docs/25_GLIDE_ISLAND.md) |

Run the focused Python tests from the repository root. The browser fixtures use Node.js, Playwright and Chromium.

~~~powershell
& $py -m pytest -q ai/tests/test_glide_native.py ai/tests/test_native_workflows.py ai/tests/test_phase10.py
node browser/test_observe.js
node browser/test_worker.js
& $py browser/test_dom.py
~~~

**Source credits** · GLIDE includes adapted Rust components by Ali Sharjeel and bundled Inter fonts. See the [third-party notices](native/runtime/vendor/NOTICE.md) for provenance and licensing details. The animated header uses GLIDE's own manta renderer.
