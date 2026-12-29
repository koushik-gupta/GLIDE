# GLIDE · Browser actions and local window reading

This release adds scoped tools to the Windows assistant. The existing cursor, voice-only mode and local commands work without installing the extension. Browser automation is optional. No new API key is needed.

## Build on Windows 11

Close GLIDE. In PowerShell, use the same virtual environment and Visual Studio C++ installation used for the cursor engine. Include a recent Windows SDK with C++/WinRT headers.

~~~powershell
cd "D:\Final Year Project\GestureFlow"
git switch architecture/agentic-multimodal-upgrade
git pull --ff-only
cmake -S . -B build-windows -A x64
cmake --build build-windows --config Release --target gestureflow_core glide_perception glide_browser --parallel
~~~

All three executables go under build-windows/bin/Release. If the current build directory uses a different generator, use a new directory for all commands, including the registration binary path.

## Enable the browser once

1. In Edge go to edge://extensions or in Chrome go to chrome://extensions. Enable Developer mode. Choose **Load unpacked** and select the repository's **browser** folder. Pin the GLIDE Local Browser icon.
2. Copy the extension ID shown by the browser. Register the local executable using your actual ID. Use chrome in place of edge for Chrome.

~~~powershell
.\.venv\Scripts\python.exe tools/register_browser.py edge YOUR_EXTENSION_ID
~~~

Registration writes a Native Messaging manifest beside the executable and a per-user registry entry restricted to the exact extension origin. Use a trusted checkout. Reload the extension after pulling extension updates. Register again if the ID or build path changes. System installations of Edge and Chrome are supported. Do not enable this extension in incognito mode.

## Start a session

~~~powershell
.\.venv\Scripts\python.exe tools/glide.py --enable-cursor --assistant --liquid --browser --engine build-windows\bin\Release\gestureflow_core.exe
~~~

Omit --browser to disable the relay. Add --voice-only to skip the webcam. For browser actions, open an ordinary HTTPS page and click the pinned extension once **after** GLIDE starts. ON means the browser port opened. OFF indicates the native host disconnected. Click again to disconnect. Use a single connected browser per session. With --assistant, the new engine starts the first session automatically. Wait for the mint dot on the floating logo, then speak normally. You can also type in GLIDE.

## Try the new features on Windows

Reload **GLIDE Local Browser 2.0.0** after pulling. The native relay and cursor binaries are unchanged. Set up a model provider for browser planning. An icon click grants the current HTTPS tab. For other sites, enable **Allow all HTTPS sites** in extension options and reconnect. Revoke it with **Use current tab only**. The extension limits operations to the paired window. Review the proposed actions and their values before pressing Y. X cancels pending actions.

~~~powershell
.\.venv\Scripts\python.exe tools/glide.py --enable-cursor --assistant --liquid --browser --live-captions --watch-workspace --avoid-cursor --engine build-windows\bin\Release\gestureflow_core.exe
~~~

Each new switch is optional. For a first test use headphones and harmless documents. Omit --browser until the relay is installed. Add --voice-only to test without the camera.

| Feature | How to test | Limits |
| --- | --- | --- |
| --live-captions | Say “What is recursion?” and watch the folded logo. Try “Wait, explain it with an example instead” during the reply. | Short, filtered previews of selected local commands and ordinary questions. Fast phrases can finish before a preview appears. Caption filtering is heuristic. |
| --watch-workspace | Move VS Code between displays while hands-free is active. Ask “What changed on my extended monitor?” | Samples recognized app, display, zone and focus locally about every 2 seconds at idle or 650 ms during activity plus sampling time. Each question still requests a fresh map. No pixel stream, cloud vision or generic screen reading. |
| --browser | Search a named site twice, then request a new tab. | Reuse a matching granted HTTPS tab in the paired window, or create one for a known destination or explicit domain when permitted. |
| --avoid-cursor | Move onto the folded logo. Hold Ctrl while approaching to keep the logo still for a click or drag. | Opt-in for the floating Qt interface only. Keeps the logo within its current display and waits 1.5 seconds between moves. |

**Local privacy settings**

Before launching, optionally set a semicolon-separated list of case-insensitive substrings in the same PowerShell window. Use specific app names, executable names or document labels. Omit this setting to keep only built-in exclusions.

~~~powershell
$env:GLIDE_PRIVATE = "notepad.exe;Project Apollo;Microsoft Edge"
~~~

The workspace filter checks app identities and titles locally before retaining any row. The Notepad reader checks the title and executable exclusion before launch and rechecks identity during the read. The browser checks the paired browser identity and filters returned headings. The extension also rejects sensitive page indicators. Local MCP file and app listings omit matches. Matching chat messages are redacted in session logs and require review for cloud chat. This setting is inherited from the launch environment. Do not put secrets in it.

This is a heuristic filter. It can miss content, including unmarked passwords, short codes, obscured fields and partial OCR. It discards matching records and text results. It does not mask pixels inside the native helper, inspect other apps' internal fields or protect independent liquid-glass background sampling. Avoid opening sensitive material during approved capture. Explicit web searches still send the query to the chosen provider. Omit --liquid to disable the lens.

**Diagnostics**

With logging enabled, check speech_timing for speech duration and local decoding time, observation for workspace sample time, model_end for elapsed request time, browser_roundtrip for relay and DOM round-trip time, tool_timing for queue and worker time, tool_feedback for the delay until the desktop loop collects a result, and playback_end for speech duration. These intervals can overlap. Worker time includes checks and application waits. They do not measure pure network latency, display paint time or actual capture FPS. The new timing events exclude transcripts, page text and identifiers.

**Validation**

Run the following from the repository root. The browser fixtures run locally. The Playwright check needs a Chromium installation. On Windows, also verify cancellation mid-search, pause and rearm between workspace checks, and compare headset and speaker behavior. Use a dummy token in a scratch document to check filtering.

~~~powershell
.\.venv\Scripts\python.exe -m pytest ai/tests/test_assistant_integration.py ai/tests/test_handsfree.py ai/tests/test_island.py ai/tests/test_live_agent.py ai/tests/test_live_voice.py ai/tests/test_workspace.py -q
node browser/test_worker.js
node browser/test_observe.js
.\.venv\Scripts\python.exe browser/test_dom.py
~~~

Design references include [Freefall](https://github.com/walidboulanouar/freefall) for echo handling, execution modes and timing, and [Open Skydive](https://github.com/Valen-Team/open-skydive) for interruption and privacy boundaries. These GLIDE implementations use the existing Windows, Python and extension stack.

## Live voice on Windows

For optional Rust speech recognition, control inspection and verified UI actions, see the [GLIDE setup and acceptance checks](../native/runtime/README.md).

Live voice is the default for hands-free `--assistant`. This Python update uses the existing engine, Silero, one local Whisper model and Windows speech. An existing working installation needs no new key or C++ rebuild. The first run can download Whisper.

**Check the microphone first** in PowerShell from the project root. Speak a few harmless phrases and watch for the final transcript and delay. This test shows selected previews and accepted turns in the terminal. It runs without desktop actions, session logging, spoken replies or cloud chat. Press Ctrl+C to exit. If needed, run with `--list-devices` and pass `--device N` with the input number.

~~~powershell
.\.venv\Scripts\python.exe tools/voice_preview.py --live
~~~

**Start GLIDE** with the existing Windows engine. Add `--voice-only` to skip the webcam. Add `--headset` only when wearing headphones. It cuts speech after about 160 ms of detected speech, including possible background voices. Actual delay depends on capture, the desktop loop and playback.

~~~powershell
.\.venv\Scripts\python.exe tools/glide.py --enable-cursor --assistant --liquid --live-captions --engine build-windows\bin\Release\gestureflow_core.exe
~~~

1. Say “Can you open…” then pause briefly and finish with “Calculator.” When the preview detects an unfinished phrase, GLIDE waits longer. Keep the whole request under 15 seconds.
2. Say “Open Chrome, actually open Calculator” in one breath. Only the final app should open. Corrections cover a small set of named launch commands. Search queries and dictation keep their wording.
3. With Groq configured, ask “Explain recursion.” While GLIDE is answering, say “Wait, explain it with an example instead.” You can also correct an automatic question while waiting for the answer. If the original reply finishes before recognition, try again as a fresh follow-up.
4. During a spoken answer, try “Glide, open Calculator.” Only specific single-app launches are eligible and the usual policy applies. Say “Glide stop” or “Actually, cancel that” to interrupt. An action already dispatched can still finish. A voice interruption cannot approve a proposal.
5. Press Alt+Shift+Space to mute or reopen the microphone while the live assistant runs. Check the logo for the state change. Muting does not cancel a running task. Use X in the focused panel to stop work.

Use `--feedback brief` for a short spoken summary or `--feedback silent` for text replies. The default is `--feedback conversation`. Omit `--live-captions` to hide preliminary words. Only the final transcript can launch an app or go to Groq. Preliminary words stay local and out of session logs. They can still be visible to others on screen. Use `--classic-voice` for final-only recognition with playback listening disabled. Adding `--barge-in` to classic mode enables the earlier limited interruption grammar.

GLIDE converts supported 44.1 or 48 kHz microphone input locally, falls back to 16 kHz, and periodically re-decodes the current utterance. It backs off on slow decodes. Partial results can shorten or extend a pause, quiet a reply or request a stop.

## Phase 10 voice setup

Start with the existing Windows installation. There is no C++ rebuild for this change. Live hands-free mode streams ordinary Groq answers into the panel and queues complete sentences for local playback. The answer path cannot dispatch tools. Planning and command proposals still require complete responses. An interrupted stream can have already spoken some words. Only a successful final answer enters history. Use `--classic-voice` to revert to final-only recognition and replies.

### Languages and microphone check

English defaults to tiny.en. Use `--language auto` for automatic language detection, or choose `hi` or `bn` for predominantly Hindi or Bengali conversation. These modes use one multilingual Whisper base model by default. First use downloads the model. Try `--model small` for an accuracy comparison if the laptop can decode fast enough. Very short phrases and Hinglish can be misidentified. No language setting guarantees a particular transcription.

~~~powershell
.\.venv\Scripts\python.exe tools/voice_preview.py --live --language auto
~~~

Try “Glide, calculator kholo”, “ग्लाइड कैलकुलेटर खोलो”, “গ্লাইড নোটপ্যাড খোলো” and “Recursion kya hai?” The lab prints accepted transcripts and delay without opening apps. In the live assistant use “বাংলায় বলো” or “हिंदी में बताओ” directly after an answer. Multilingual local control covers selected app launches, media and conversational shortcuts. Other supported questions use answer-only chat. Language and privacy detection are heuristic. Use `--review-questions` in shared spaces. Use `--no-conversation-log` to disable transcript and timing logs.

### Optional speaker filtering and echo cancellation

Install the optional components once in the existing Python environment. Enrollment downloads a checksum-checked [3D-Speaker CAMPPlus model](https://github.com/k2-fsa/sherpa-onnx/releases/tag/speaker-recongition-models) of about 30 MB. It records three five-second samples in memory. Choose a quiet room and the same microphone you will use later. Re-enrollment replaces the current profile after all samples pass.

~~~powershell
.\.venv\Scripts\python.exe -m pip install -r ai/requirements-live-voice.txt
.\.venv\Scripts\python.exe tools/voice_preview.py --enroll-voice
.\.venv\Scripts\python.exe tools/voice_preview.py --live --language auto --owner-only --echo-cancel
~~~

- `--owner-only` checks preliminary, final and explicit microphone input locally before recognition. It requires the current Windows user's DPAPI-protected vector in `%LOCALAPPDATA%\GLIDE\Voice\owner.dpapi`. Raw recordings are never saved by enrollment. To remove the profile, close GLIDE and run `tools/voice_preview.py --forget-voice` with the same Python. The public model stays cached.
- The starting cosine threshold is 0.45. This needs validation with your voice and microphone. Speaker matching can reject short commands and accept recordings or similar voices. It grants no permissions. Use X in the focused panel to stop a reply if a short voice interruption gets rejected.
- `--addressed-only` requires “Glide” before every hands-free phrase, including follow-ups and interruptions. Pressing A explicitly requests a turn. With either filter above, headset interruption waits for recognition.
- `--echo-cancel` opens the default Windows WASAPI output mix at 44.1 or 48 kHz. It uses about 450 ms of volatile playback as a reference, fits delayed echoes and subtracts them before voice detection. It adds one 32 ms microphone frame of buffering. The reference is never transcribed or uploaded. Muting clears the reference. If the output cannot open, the voice worker retries and goes offline. Restart after changing the default audio device. Remove this flag when using headphones or an unsupported device.
- Voices in the room, loud or distorted playback, missed output packets and recordings can still trigger a request. Test ordinary speech and media with the microphone lab first. Compare several repetitions with each switch enabled separately.

### Run with all three optional filters

~~~powershell
.\.venv\Scripts\python.exe tools/glide.py --assistant --enable-cursor --liquid --language auto --live-captions --owner-only --echo-cancel --addressed-only --engine build-windows\bin\Release\gestureflow_core.exe
~~~

For less restrictive listening, remove `--addressed-only`. For camera-free testing add `--voice-only`. The same native engine is required for desktop control.

1. Ask “Glide, explain binary search.” Interrupt with “Glide, open Calculator.” After the launch finishes, say “Glide, continue explaining.” A completed answer resumes from the last completed sentence when available. An unfinished automatic question may be sent again to Groq. A contextual follow-up may generate a new continuation.
2. During a multi-step workflow, say “Glide, pause task.” The current step must finish and verify before a pause can take effect. Say “Glide, resume task” for the remaining steps. The usual permissions and confirmations apply again. Fast tasks can finish before recognition. A failed or uncertain step is never replayed.
3. Resume points last at most two minutes in the same active session. GLIDE keeps one interrupted explanation and one remaining workflow in memory. “Glide stop” cancels work. It cannot undo an action already dispatched.

### Optional local neural speech

Windows speech remains the default. GLIDE looks for an installed Hindi or Bengali SAPI voice when the answer uses that script. A missing voice can produce poor pronunciation. For a local neural voice, install Piper separately and choose a licensed voice model with its adjacent .onnx.json file. For example, run the following in the same PowerShell window before launch.

~~~powershell
.\.venv\Scripts\python.exe -m pip install piper-tts==1.4.1
.\.venv\Scripts\python.exe -m piper.download_voices en_US-lessac-medium --download-dir "$env:LOCALAPPDATA\GLIDE\Voice"
$env:GLIDE_PIPER_EN = "$env:LOCALAPPDATA\GLIDE\Voice\en_US-lessac-medium.onnx"
~~~

Set `GLIDE_PIPER_HI` and `GLIDE_PIPER_BN` to compatible local voice paths if available. Selection uses script, so Latin-script Hinglish uses the English setting. GLIDE loads one configured voice at a time. Failed neural synthesis falls back to Windows speech. The neural package and voice files are optional and are not distributed with GLIDE.

For diagnostics, compare speech_timing, first_text, model_end and playback_end. First text measures time to the panel, not audible output. Run `python -m pytest -q ai/tests/test_phase10.py ai/tests/test_live_voice.py` for offline tests. Real Windows audio, speaker thresholds and Groq latency require separate checks.

## Hands-free listening

Try “Open Notepad and Calculator”, “Could you check system status?”, “Scroll down” or “Pause the video”. With head tracking armed, keep the pointer steady and say “Hold”. Wait for “Holding”, move your head and say “Release”. A drag ends after eight seconds or on tracking loss. Use “Scroll up”, “Scroll down” or “Stop scrolling”. Scrolling runs for up to three seconds and requires the button to be released. These controls also work during spoken answers in live mode. For a direct click, hold your head steady and say “click”, “double click” or “right click”. Physical takeover, stale speech or a moved pointer cancels the click. If the mouse took over, press Ctrl+Shift+G to resume tracking. For 12 seconds after a handled request, GLIDE accepts short media follow-ups such as “pause” and waits slightly less for the end of a sentence. After an answer the 12 seconds start again when playback and its short echo guard finish. This window does not grant extra permissions.

Try “Hi”, “What is recursion?”, “Give me an example”, “Make it simpler”, then “Would you mind opening Calculator?” Wait for the mint listening dot between turns. Press X in the focused panel to stop a long reply. Live mode listens for interruptions during playback and uses transcript matching to reject likely echoes. Headphones reduce the chance of hearing GLIDE’s own reply.

Greetings and common social replies work locally. For related ordinary questions GLIDE may resend up to two recent ordinary exchanges to Groq (300 characters per question, 800 per answer). This context is held in memory for up to two minutes after the most recent answer. A new unrelated question, staged workflow, manual cloud review or session change clears the conversation context. Tool output and manually reviewed answers are excluded. Follow-up detection uses wording and timing, so restate the topic if a reference is ambiguous. The separate Save last answer shortcut still uses its own local copy.

- While active, the microphone runs locally. The mint dot reacts to voice activity. GLIDE skips quiet blocks before Silero VAD, uses one CPU INT8 Whisper model for previews and completed speech, and drops stale, overlapping and low-confidence turns. The first launch may download the model. Use --voice-only to save camera and tracking work. Keep the default tiny.en model for lower resource use.
- Ordinary conversation, quoted commands and negations are filtered heuristically. Use --owner-only to add a speaker similarity check. A person or a recording saying a clear request can trigger the assistant. Use headphones or append --wake-word for the previous manually armed workflow in shared spaces. That mode still recognizes short local commands while armed.
- GLIDE ignores microphone input while a proposal or review is pending. During spoken replies a clarification can be sent to Groq in answer-only mode. With --review-questions, automatic cloud clarifications are disabled. Stops and eligible local launches remain available in live mode. With Groq configured, ordinary spoken and typed questions like “How does a compiler work?” send the question text automatically. No audio is uploaded. Nearby voices can be mistaken for questions and private details can escape detection. Add `--review-questions` to require Y before sharing any cloud request. Sensitive or ambiguous requests may require review or be blocked locally. X discards a draft but cannot recall text already sent. Ordinary questions use answer-only mode. Free-form action proposals need confirmation. Y is still required for sensitive proposals. Press A for an explicit question if your wording is being filtered.
- Physical mouse activity stops cursor injection and invalidates pending work. New app and media requests remain available. Ctrl+Shift+G restores cursor control after mouse takeover. From active cursor control, Ctrl+Shift+G pauses both input and ambient recognition. The local microphone stream stays open during pause. Ctrl+Shift+Q exits and closes it. A reconnect or watchdog pause never automatically rearms.
- Test on your own headset before relying on hands-free actions. With a harmless window focused, try “I told him to open Calculator”, “Do not click here”, “Open Calculator”, and “Check system status”. Only the final two should act. Verify a physical mouse movement cancels pending work and voice cannot approve a proposal.

## Diagnosing a quiet assistant

During this debugging period, each launch with --assistant creates a local JSONL file in %LOCALAPPDATA%\GLIDE\Conversations. Add --no-conversation-log to disable it. The terminal prints the path. The newest ten sessions are retained, up to 8 MiB each. Files are plain text. Review them before sharing. Filters can miss private information.

The log includes accepted assistant transcripts, typed requests, replies, tool outcomes and timing. Recognized sensitive fields and private tool results are redacted. Audio, camera frames, screen captures and words from rejected ambient speech are excluded. For a failing session check the last playback_start and playback_end, mic state and peak signal, decode_end reason, dispatch, and the state record with ui_delay_ms. The mic and panel report at least every five seconds while running. A zero peak over multiple ready intervals suggests a silent input device. A growing UI delay means the panel stopped polling the desktop worker.

The default Windows speaker runs in a separate process. Press X on the focused panel to stop playback. Individual speech segments longer than 540 characters are shortened. Streaming playback also limits the total spoken preview. Playback failures or timeouts switch that session to on-screen replies while keeping microphone input available. An unanswered explicit microphone request times out after 25 seconds. Completed replies return to idle after a reading interval. Review and approval prompts keep their own timeouts.

To test, ask “What is Python?”, wait for listening, say “Okay, now open Notepad”, then ask “What is the capital of India?” Keep the panel expanded for one run. If speech stops, wait five seconds before closing GLIDE so the log can capture the last state. Compare with --no-speech to isolate playback.

## Try these commands

| Request | Result or safety check |
| --- | --- |
| Search YouTube for Python tutorials and play the first video | Find the search field and verify a page change. Resolve the first result link from the loaded page, navigate and check playback. Consent prompts and autoplay restrictions can stop the task. |
| Click the first video | Follow the first eligible result link in place. Ranked results prefer headings, then list or article links. They can include non-video links. Use “play” to require media playback. |
| Close Calculator | Requests a normal close of a single matching window for a known or discovered app. Multiple matches, protected windows and dialogs stop the action. GLIDE never dismisses a save prompt or force-quits the process. |
| Highlight the fifth result | Briefly outline a visible matching link without moving the pointer. |
| Go back and play the next result | After returning to the same results URL in the same tab, use the position following the last verified selection. Reordering can change what appears there. |
| Fill City with Kolkata and choose East for Region | Match accessible labels, update the field and native dropdown, and read both values back. Ordinary form submission is excluded. |
| Which product is cheapest? | Compare visible, labelled price cards locally. Use one currency and unambiguous numbers with a decimal point or comma grouping. Hidden or unloaded offers are outside the comparison. |
| Read page headings | Show filtered heading text from the granted HTTPS document. Only the top document and open shadow roots are inspected. Embedded frames and canvas-only controls are outside this adapter. |
| Inspect Notepad | After Y, Windows UI Automation lists visible menus, buttons and tabs. |
| Read Notepad | After Y, requests a stable local OCR reading of one visible Notepad window, limited to 1,000 characters. |
| Watch Notepad | After Y, shows live local OCR for up to 10 seconds. An amber dot marks observation on the minimized logo. X stops the worker. |
| Create a note saying Review the project tomorrow | After Y, creates and verifies a uniquely named plain text file in %LOCALAPPDATA%\\GLIDE\\Drafts. |
| Save last answer | After Y, saves the most recent chat answer as plain text, up to 6,000 characters. It must be from the same armed session within two minutes. |
| Check Python syntax for print(42) | Parses a short statement locally. Voice recognition can lose punctuation, so typing code is more reliable. |
| Check last Python answer | Parses one fenced Python example from that recent chat response. Parsing never executes the code and cannot verify program behaviour. |

Use a test document with no sensitive data. Keep just one Notepad window open. The Windows capture includes the visible contents of that window, potentially including its title and other tab names. The local text filter may miss secrets. Capture requires supported graphics hardware and Windows OCR language support. Very large windows over 4,096 pixels on either axis are rejected. Moving, resizing, changing the title, minimizing or replacing the target can abort the read. Reissue the request after a monitor change. A driver, package or language limitation can prevent OCR even when UI Automation works. The classic console panel displays the final result only.

## Execution and privacy

- The MCP subprocess is reused within a session. Timeouts, malformed responses, cancellation and shutdown invalidate the stream. The next request can start a fresh process. There is no automatic retry of side effects.
- Native Messaging connects through a local session pipe. GLIDE checks the relay executable and browser parent. A browser step has a 22-second deadline. Each mutation uses a short-lived, single-use ticket tied to the document and target. A reviewed search sends its query to the selected site. Changes to form fields can trigger site scripts or autosave. Use trusted sites only.
- Switching tabs during a step can abort it. The worker polls for loading and verification, checks node identity, visibility and hit testing, and stops on uncertain results. A click that leaves no observable state change may have succeeded. GLIDE never repeats it automatically. X cannot undo an operation already dispatched.
- The read-only native helper uses a two-frame Direct3D capture pool and compares local buffers around OCR. The watch loop backs off on unchanged content and publishes only the latest reading. It runs outside the camera thread. This is a bounded window read, with no full-desktop stream. Text can lag while a page changes. No visual observations are used as click commands.
- Results are shown as plain text. Browser and screen results are excluded from cloud planning, speech synthesis and draft saving. The existing optional liquid lens separately samples the panel background. Omit --liquid if that is undesirable.
- Open GLIDE to approve with Y. X cancels. Ctrl+Shift+Q remains the emergency stop. Existing direct pointer clicks and pinches can still interact with sensitive controls. Never rely solely on recognition to protect a sensitive application.

## Remove browser access

Disconnect the extension, close GLIDE, remove the extension in the browser and run the matching command.

~~~powershell
.\.venv\Scripts\python.exe tools/register_browser.py edge --remove
~~~

## Regression and hardware checks

Run python -m pytest ai/tests/test_live_agent.py ai/tests/test_phase7.py ai/tests/test_island.py -q. GitHub Actions also builds the native binaries and runs the relay test. The browser workflow runs node browser/test_worker.js and a Playwright test against controlled HTML. It never signs in to a website.

For a live check, use a harmless Notepad document on each monitor. First compare idle camera FPS with and without the browser flag. Measure latency, FPS, CPU and memory while reading and watching a scrolling document. Cancel during a read and verify the amber cue disappears. With --foreground-browser try switching away from the YouTube results tab before selection. No additional watch tab should open after the change is detected. Verify that consent prompts remain untouched. No automated test can certify every website, graphics driver, language pack or screen layout.

## Workspace awareness and conditional actions

These commands run locally in the Windows assistant. The new read-only workspace_map MCP tool takes no arguments. It samples window metadata on request, without saving screenshots, titles, handles or process paths. The optional workspace watcher uses the same local window enumeration in a separate thread. Open the assistant panel to see results. Workspace, browser and Notepad results stay out of chat history, speech and transcript text.

| Try saying | Expected result |
| --- | --- |
| What's on my screen? | Recognized non-minimized windows, display numbers and approximate positions |
| What's on my second screen? | Recognized windows on all non-primary displays |
| Which monitor is VS Code on? | Locations of recognized VS Code windows |
| What changed on my screen? | Compare with the preceding workspace check in this session |
| Get Notepad ready, then list open windows | Focus an existing window or launch if none is found. Check the workspace only after verification |
| Get Calculator ready then check system status | Verify Calculator before reporting CPU and memory |
| Check Notepad for errors | After Y, use the existing glide_perception OCR helper to identify common Python error names and display local troubleshooting hints |
| Find Python in page headings | Filter visible headings by label locally after approval |

Display 1 means primary. Other numbers follow desktop position and may differ from Windows Settings. A spanning window belongs to the monitor with the largest overlap. A position change within the same zone is not detected. Covered windows may appear. Supported identities are Notepad, Calculator, Explorer, VS Code, Chrome, Edge and Firefox. Unrecognized, inaccessible and minimized windows are omitted. The assistant panel itself can take foreground focus. Without the watcher a first change check establishes a baseline. With it, the first check can compare the most recent distinct observations, then subsequent checks compare against the previous explicit workspace check. A session or mode change invalidates that comparison.

Get ready supports Notepad, Calculator and File Explorer. A failed focus attempt stops the task. GLIDE never uses the map as a click target or interprets OCR or webpage text as instructions. The existing browser pairing and native OCR setup above still apply.

### Native discovery and permissions

Rebuild with `python tools/build_native.py` after updating the native helper. In native mode, unmatched launch names are checked locally against Store registrations and a built-in website catalog. The Windows inventory uses a fixed Get-StartApps query. Speech is never inserted into PowerShell. For example, try “Open WhatsApp” or “Open Excalidraw in Chrome”. Check the resolved destination before approving. Store launches report dispatch only.

For a prompt marked **Remember this exact launch on this PC**, Y allows that specific destination on subsequent requests. X cancels. Delete `%LOCALAPPDATA%\GLIDE\LaunchPermissions` to reset these grants. Changes of executable identity, Store registration ID, URL or selected browser require a fresh grant. Use addressed-only mode in shared rooms.

When a model is configured, unmatched task requests such as “Help me get Notepad and Calculator ready” can use a menu of available actions. The provider receives the request and matching tool names, never installation paths from the inventory. The model can select IDs from the menu. GLIDE validates the complete sequence, asks for review and stops when a step cannot be verified. This does not authorize arbitrary shell commands, messages, purchases or file deletion.
