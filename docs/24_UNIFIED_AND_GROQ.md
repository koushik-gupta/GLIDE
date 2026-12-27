# GLIDE desktop and optional Groq assistant

## One-time configuration

From your existing project checkout on Windows, run the text launcher with the Python environment used for the preview.

~~~powershell
.\.venv\Scripts\python.exe tools/assistant.py
~~~

On first launch this creates an ignored .env at the project root if absent. Open it in VS Code. Put your Groq key after the equals sign in GROQ_API_KEY= and save as UTF-8. Preserve any existing settings. Never commit the key or include it in screenshots. A process environment variable takes precedence. The default model is openai/gpt-oss-120b. Set GLIDE_LLM_MODEL in the same file to override it.

Run the launcher again to ask a text question. Each question is sent individually to Groq. Blank input exits. No camera, native build, microphone or Groq SDK is required for this launcher. Windows replies are spoken when pywin32 is installed. Pass --no-speech for text only.

## Combined Windows session

Close previous GLIDE windows first. Use the existing preview dependencies, Vosk 0.3.45 and x64 CMake build. Rebuild the engine for the extended desktop support.

~~~powershell
.\.venv\Scripts\python.exe -m pip install -r ai/requirements-desktop-audio.txt
.\.venv\Scripts\python.exe -m pip install -r ai/requirements-island.txt
cmake --build build --config Release --target gestureflow_core --parallel
.\.venv\Scripts\python.exe tools/glide.py --enable-cursor --assistant
~~~

The app starts paused in head mode. On Windows in Extend mode, arm on either display. Head and hand movement span the desktop, including displays above or left of the main screen. Ctrl+Alt+Home centers on the current monitor. Physical mouse input still pauses automation. Press Ctrl+Shift+G to resume. Toggle off and on after changing the display layout. Re-arming at a similar camera distance reuses calibration within this run and uses a fresh pointer anchor. A new hand or a large change in distance may require holding still again.

### Voice and extended screens

Press Ctrl+Shift+G once to arm. Voice does not need a calibrated face or hand. Add `--voice-only` to skip the camera entirely. GLIDE also continues with voice if the webcam cannot start. Camera capture runs separately so a blocked read cannot stall voice indefinitely. Restart with the camera available to restore tracking after voice-only fallback.

- Say **center** or **centre** to move to the middle of the current monitor and anchor there. Say **calibrate** to center and measure a new neutral or hand noise level. Hold still briefly for this second option. These phrases work directly or after Hey Glide. Neither command arms a paused session.
- Head sensitivity stays unchanged within the monitor where you anchored. Beyond its edge, movement slows according to that monitor’s share of the desktop. For two equal side-by-side displays, horizontal gain halves after crossing. Look back to return. There is no automatic snap. Hand sensitivity stays unchanged.
- With no active tracking, direct voice clicks and single wheel steps require two fresh matching cursor readings. Check the target first. A click can still activate any button under the pointer. Hold and drag require tracking. New commands cannot bypass a physical mouse override.
- The minimized logo briefly shows tracking changes and local action names. A confirmation bubble means you need to open the panel to review. Search terms and cloud replies stay out of these bubbles.

Use --mode hand for PIP. Only the selected tracker runs inference. Omit --assistant for local controls without the cloud or wake phrase. With --assistant, [local desktop tools](26_LOCAL_AGENT.md) and the wake phrase work without a Groq key. Only cloud questions require that key. Model setup may require an initial download. Use --device INDEX for a specific input. The previously tested standalone launchers remain available.

- Ctrl+Shift+G arms or pauses local pointer control. Physical mouse use pauses it. Voice cannot rearm the native gate. Ctrl+Shift+Q stops the engine. Q quits the focused panel outside text entry. Click the [floating glider](25_GLIDE_ISLAND.md) near the lower right to open the panel. Esc backs out or returns to the logo. Use --classic for the OpenCV panel.
- Once armed, commands do not require a wake phrase. Practise in a blank drawing. Say head mode or hand mode and hold still to re-anchor. Pinch gestures work in hand mode. Center or C recentres. Ctrl+Shift+G is the only manual toggle for cursor control. Pause, play and resume control media. Requests to pause or resume tracking are ignored by the local parser.
- Aim steadily before saying click, double click, right click or hold. The first observed pointer position after speech onset is used. Drift above 0.035 normalized units cancels targeting. Release ends a hold. Holds time out after eight seconds. Scroll up or scroll down runs for up to three seconds. Stop scrolling ends it early.
- Ask a question or give a [local task](26_LOCAL_AGENT.md) directly. You can also press A or type and press Enter once. Ordinary questions go directly to Groq when configured. Use `--review-questions` to review all questions before sharing, especially around other speakers. Routine local tasks and ordinary searches run immediately when armed. For VS Code launches and flagged searches, check the preview and press Y within 15 seconds or X to cancel. These requests skip Groq. Ordinary chat and planning requests go straight to Groq. For flagged text, Y shares once and X discards. Drafts expire in 30 seconds. The full reply appears in the terminal. The microphone can still listen while cursor movement is paused. Exit the app to stop capture.

Groq receives request text, a system instruction and the supported action schema. For related automatic questions it can also receive up to two recent ordinary question and answer pairs. No audio, camera frames, screen images, clipboard, command history or local files are included. Free-form requests can propose a supported action for separate confirmation. They cannot directly execute input or edit code. This short context expires after two minutes or a session change. Use --review-questions to keep questions independent and inspect them before sending. The native gate permits only one vertical wheel step per valid scroll message from the active combined session. Bridge-only sessions reject wheel commands. The standalone hand launcher requires the optional --enable-scroll flag.

## Free-form requests

Start the unified launcher with --assistant and use the default Groq model or a model supporting strict JSON schema output. Arm tracking before a desktop request. Say “Hey Glide” separately or press A in the panel. After the prompt, use your own words for a single task. Examples include “I'd like to steer with my face instead”, “Show me further down the page” and “Put the movie on hold”. For speech longer than about twelve seconds, break it into separate requests.

If GLIDE flags a private draft, check the transcript and press Y to share or X to discard. An answer is read aloud as usual. An action appears as a proposal. Aim at the intended location and press Y in the panel within ten seconds. Clicking uses the current pointer. X cancels a draft or proposal, and ignores a pending answer. A request already sent cannot be unsent. Switching modes or changing the native session invalidates pending actions. Clicking after a tracking interruption requires a fresh request.

The model may suggest an existing pointer, mode, scroll or playback action. It cannot start, pause, resume or shut down GLIDE. Use Ctrl+Shift+G for the tracking toggle and Ctrl+Shift+Q for emergency stop. Physical mouse override and automatic safety releases still apply. Ordinary voice commands are local and immediate. Use “release” or “stop scrolling” directly during an active hold or scroll. The assistant does not listen for a new question during those actions. The standalone text launcher remains question-only.

## Voice, video and spoken replies

Try “Could you please click on this?”, “Scroll down a little”, “Please switch to hand mode” or “Bring the cursor back to the center”. Speak one request at a time. The local parser accepts supported English phrasing. It rejects unrecognized transcripts, including negated or combined actions. Speech recognition can still make errors. Use a headset when other people or a video are speaking.

Start a YouTube video once, arm GLIDE with Ctrl+Shift+G and say “pause the video” or “play”. These commands ask the current Windows media session to pause or play independently of the pointer and tracking quality. If multiple players are open, Windows chooses the current session, even when you say YouTube. Close competing players if needed. A browser that does not expose a session cannot be controlled this way. GLIDE reports missing or rejected sessions without sending a blind click or keystroke. If the cursor drifts during an ordinary click, the panel asks you to repeat it. Physical mouse activity disarms control.

With --assistant, a confirmed Groq reply is displayed and read aloud using the local Windows voice. Press X in the panel to stop speech or start with --no-speech. Voice input is suppressed during speech and briefly afterward to prevent self-triggering. The emergency keyboard shortcut remains active. Only the assistant reply is read, never the command feedback.

## Scroll a document

Open a long page and place the pointer over its content. Arm tracking after any physical mouse use. Say “scroll down” or “scroll up” while tracking. This sends the first wheel step immediately, followed by one step every 200 ms for up to three seconds. Say “stop scrolling” to end early. Voice scrolling uses the current pointer position in either mode. It does not require a stable click target.

For hands only, use hand mode. Extend index and middle together, curl ring and little fingers, and keep your thumb away from both tips. Point both fingertips above the wrist for up or below it for down. Hold for about 160 ms to begin. The pointer stays in place. Curl the middle finger to stop. If you say “stop scrolling”, return to a single pointing finger before starting again. The panel indicates the current direction. Tracking loss, pausing and physical mouse activity interrupt scrolling. To test without a microphone use tools/hand_desktop.py --enable-cursor --enable-clicks --enable-scroll.

## Validation

Check text chat first. Then verify local pointing and pause, switch modes, test release and scroll timeout, and discard a draft. Try a confirmed question while moving the pointer. Confirm that a network error leaves cursor control responsive. Tests mock the model and input backend. Hardware accuracy, wake phrase reliability and cloud availability need a live session.
