# GLIDE · Desktop workflows and model routing

See [Browser actions and local window reading](27_LIVE_AGENT.md) for the additional Windows build targets, extension setup, live OCR, drafts and Python checks.

On Windows, use the [combined session setup](24_UNIFIED_AND_GROQ.md). Rebuild the engine once for extended displays. No new keys are required. If the engine was built in build-windows, run

~~~powershell
cmake --build build-windows --config Release --target gestureflow_core --parallel
.\.venv\Scripts\python.exe tools/glide.py --enable-cursor --assistant --liquid --engine build-windows\bin\Release\gestureflow_core.exe
~~~

1. Open the glider and focus the panel. Press **Ctrl+Shift+G** to arm GLIDE. Physical mouse movement can disarm the native gate.
2. Say **Hey Glide**, wait for the mint waveform under the minimized logo (white dots mean the microphone is starting) and speak one request. You can also press **A** or type in the panel and press Enter.
3. While armed, approved app launches (except VS Code), focus changes, known folders, fixed sites and ordinary Google and YouTube searches run automatically. VS Code launches and potentially private searches require review. Open the logo to check the exact operation. **Y** confirms once within 15 seconds. **X** cancels. Enter cannot approve a tool. A hidden Qt panel cannot approve an action. Voice cannot approve it either.
4. Wait for the result. **Ctrl+Shift+Q** remains the emergency stop. Cancellation can prevent a pending dispatch. It cannot undo a launch or search already handed to Windows.

| Example | What GLIDE does |
| --- | --- |
| Open Notepad | Requests the Windows executable |
| Switch to VS Code | Looks for an existing window and checks foreground focus |
| Open my Downloads folder | Asks File Explorer to show the Windows known folder |
| Visit GitHub | Requests a fixed HTTPS homepage |
| Open YouTube and search for jazz | Opens one encoded search URL in the supported default browser |
| Search Google for C++ tutorials | Sends the search to Google through the browser |

Supported applications include Notepad, Calculator, File Explorer, Edge, Chrome, Firefox, VS Code and the supported default browser. Built-in launches use system installations. GLIDE can also focus a running standard per-user VS Code installation. Windows can refuse foreground changes. Browser selection uses the Windows HTTPS association for Edge, Chrome or Firefox. Custom install locations, redirected network folders and other browsers may be unavailable.

Known folders include Desktop, Documents, Downloads, Pictures, Music and Videos. Website shortcuts include Google, YouTube, GitHub, Stack Overflow and Wikipedia. Searches support Google and YouTube. Search text is limited to 150 printable characters. The privacy check uses patterns such as personal wording, many digits and unusual punctuation. It can miss sensitive text. Keep confidential information out of search requests. Searches can appear in browser history and go to the selected provider. A visible browser window does not establish that a page loaded successfully. The separate browser extension can validate and open the first standard video for a supported YouTube request.

## Phase 7 • Local discovery and MCP

Start the assistant as above. Windows inventory runs once in the background. No extra key, server installation or C++ change is required. Use the logo to read results and review exact targets.

| Say or type | What to expect |
| --- | --- |
| List apps | First 12 distinct discovered names. Built-in commands remain available separately. |
| Find app Spotify | Filter names locally. Use the exact displayed name for launch. |
| Refresh apps | Replace the in-memory inventory after installing or updating an app. |
| Open Spotify and Calculator | If discovered, review both steps and the executable path. Press Y once or X to discard. A failed first step stops the sequence. |
| Switch to Spotify | Focus an existing matching window. Starting a missing app needs confirmation. |
| Open LinkedIn | Known homepage. Other additions include Reddit, Gmail, ChatGPT, Google Drive, Google Maps and LeetCode. |
| Visit python dot org | Check the exact HTTPS hostname and press Y. No paths, ports, credentials, IP literals or custom protocols. Only selected common suffixes work. A well-formed domain may still be malicious. |
| Find file report in Downloads | Return up to five matching names from the folder itself. Check at most 3,000 entries, skipping hidden and system files, links and unsupported extensions. |
| Check system status | Sample CPU and memory use for the local machine. |

Discovery reads Windows App Paths and argument-free Start menu shortcuts. It also checks standard desktop Spotify and versioned Discord locations. Candidates must pass local installation-root, naming, link and GUI executable checks. Some Store apps, portable software, non-English names, custom locations and argument-based shortcuts will be absent. Conflicting exact names block the request. Inventory never runs a shortcut. A reviewed launch starts the displayed executable without arguments after checking its metadata again. This does not verify publisher identity. Only approve software you trust.

The assistant reuses a private MCP subprocess over stdio for scans, file lookups and status checks. It negotiates protocol 2025-06-18, checks the advertised tool schemas and accepts only list_apps, find_files and system_status. Unknown schemas, oversized replies and timeouts stop the operation. No remote servers or user-supplied commands are loaded. MCP data stays local. File lookup reads directory metadata for common documents, images and media. It cannot read file contents, modify files, send messages or execute browser actions. New tools are local only. For multi-step requests, place any lookup or website last.

## Try a workflow

Say Hey Glide, wait for the waveform and speak the complete request, or type it into the assistant.

| Request | Expected behavior |
| --- | --- |
| Open Notepad and Calculator | Local. Checks for a Notepad window before launching Calculator. |
| Open Notepad then search YouTube for Python tutorials | Local. Checks Notepad, then requests the encoded search. GLIDE cannot verify the resulting page. |
| Open Notepad then open VS Code | Local. Shows both steps for approval before either runs. |
| Set up Notepad and Calculator for studying | Groq planner. Enter shares the transcript. Review all numbered steps and press Y to approve once. |
| Open Notepad then delete Downloads | Blocked locally before opening anything. |
| Compare recursion and iteration | Automatic cloud question routed to the reasoning model. |

The minimized glider shows short progress labels. Open the panel to check a plan or see the result. X in the panel cancels future steps. An already dispatched operation may still finish. Disarming, switching modes or starting a drag invalidates pending work. Do not use the physical mouse to approve a plan while armed because it pauses automation.

### Routing and limits

The existing GROQ_API_KEY is sufficient. These optional root .env settings show the defaults.

~~~dotenv
GLIDE_FAST_MODEL=openai/gpt-oss-20b
GLIDE_REASONING_MODEL=openai/gpt-oss-120b
GLIDE_MAX_AGENT_STEPS=10
GLIDE_MAX_RETRIES=2
~~~

If GLIDE_LLM_MODEL is set, it supplies the fallback for **both** tiers. Remove that legacy entry or set the two tier variables explicitly to use separate models. Choose models that accept strict JSON schemas. Restart GLIDE after editing .env. Local operations work without a key.

Clear tool commands use zero LLM calls. A local length and keyword check selects the cloud tier. Routine questions use the fast tier. Code, planning and complex analysis use the reasoning tier. The voice assistant can escalate an unanswered fast question once with the same reviewed text inside the original 20-second deadline. The terminal logs the tier, model, elapsed milliseconds and token usage when reported. Tool metrics include the tool category and verification status. The metrics exclude transcripts, queries and credentials. Normal assistant replies may still be printed.

Steps can be limited to 1–10. Retries can be set to 0–2 and apply to checking for windows, never repeating launches. Zero also disables model escalation. The plan has a 60-second deadline, ordinary tools have four seconds (14 for app refresh or watch, eight for a single window read and 22 for browser workflows) and a cloud request has 20 seconds.

### What GLIDE verifies

A newly observed app window or a matching foreground window satisfies an open step. A focus step checks the foreground window. The check does not establish that a new process was created. When a focus step finds no window for an installed app, GLIDE can offer to open that same app. Review the remaining steps. Only Y approves the change. X stops the workflow. The original deadline remains in effect, and already completed actions are never repeated. Setting GLIDE_MAX_RETRIES to zero disables recovery. A launch with uncertain results always stops the workflow. Searches, website visits and folder opens can only be last because These ordinary launch commands cannot verify page or folder contents. GLIDE reports an unverified destination separately from verified steps.

The cloud planner is for setup requests naming at least two supported targets, such as “Set up Notepad and Calculator”. Each model step is checked against the registry, the reviewed wording and the limits. Searches must match an explicit search clause. Plans cannot include arbitrary mouse input, installation, file changes, unlisted URLs, scripts or messaging. Browser inspection is restricted to explicitly supported local extension commands. Local MCP tools are independent of the cloud planner.

## Authorization boundary

The local parser validates every step before GLIDE dispatches a workflow. The registry fixes tool names, built-in targets and known folders. Local discovery and reviewed HTTPS hosts extend those targets. A search supplies only an encoded query value. The runner accepts one job at a time, checks the current session and native epoch before dispatch and uses the deadlines above. A timed-out job cannot build up a backlog. Launches are never automatically retried.

There are no agent tools to delete or edit files, send messages, make purchases, run shell commands, type arbitrary text or open user-supplied paths or URLs. Pressing Y cannot enable them. A conservative local filter can also reject harmless queries containing sensitive words. This heuristic cannot understand every paraphrase. The restricted set of executable operations is the primary safeguard.

Ordinary questions automatically use Groq when configured. Add `--review-questions` to require Enter for all questions. Manually reviewed single-action chat can propose existing pointer or media commands for a separate confirmation. The workflow planner can select only registered tools and targets. It cannot add tools or supply executable arguments. Check transcripts before sharing text. Spoken answers use the existing Windows voice unless --no-speech is set.

The local Notepad inspector can list controls but cannot invoke them. Existing direct commands like “click” and pinches can still activate whatever is under the pointer, including Send or Delete. Pause tracking with Ctrl+Shift+G before handling sensitive screens. Windows, installed apps, browser profiles and their extensions remain trusted on this device.

## Recovery and verification

The combined desktop session tolerates up to 1,500 ms between microphone callbacks. A detected audio gap resets input and invalidates pending work. A stall triggers a voice restart with a fresh stream and recognizers. Recovery waits for seven quiet frames. After two retries for repeated failures, voice goes offline. Head and hand input and typed requests remain available. Restart to retry voice. The standalone voice benchmark retains its original threshold.

Run the same device-independent tests as CI with

~~~powershell
.\.venv\Scripts\python.exe -m pytest ai/tests/test_phase7.py ai/tests/test_agent_workflow.py ai/tests/test_agent_tools.py ai/tests/test_island.py ai/tests/test_freeform.py ai/tests/test_voice_preview.py -q
~~~

For a live check, say Open Notepad and check that it opens once without approval. Try Open VS Code and cancel with X. Test a YouTube search, an expired proposal and a pause before approval. Use a dummy phrase such as “send a message” to check the local refusal. No real message recipient or file is needed.
