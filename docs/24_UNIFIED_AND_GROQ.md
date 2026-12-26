# GLIDE desktop and optional Groq assistant

## One-time configuration

From your existing project checkout on Windows, run the text launcher with the Python environment used for the preview.

~~~powershell
.\.venv\Scripts\python.exe tools/assistant.py
~~~

On first launch this creates an ignored .env at the project root if absent. Open it in VS Code. Put your Groq key after the equals sign in GROQ_API_KEY= and save as UTF-8. Preserve any existing settings. Never commit the key or include it in screenshots. A process environment variable takes precedence. The default model is openai/gpt-oss-120b. Set GLIDE_LLM_MODEL in the same file to override it.

Run the launcher again to ask a text question. Each question is sent individually to Groq. Blank input exits. No camera, native build, microphone or Groq SDK is required for this launcher.

## Combined Windows session

Close previous GLIDE windows first. Use the existing preview dependencies, Vosk 0.3.45 and x64 CMake build. Rebuild the engine for the new scroll permission.

~~~powershell
cmake --build build --config Release --target gestureflow_core --parallel
.\.venv\Scripts\python.exe tools/glide.py --enable-cursor --assistant
~~~

The app starts paused on the primary display in head mode. Use --mode hand for PIP. Only the selected tracker runs inference. Omit --assistant for local controls without the cloud or wake phrase. A missing key also leaves local controls available. Model setup may require an initial download. Use --device INDEX for a specific input. The previously tested standalone launchers remain available.

- Ctrl+Shift+G arms or pauses local pointer control. Physical mouse use pauses it. Voice cannot rearm the native gate. Ctrl+Shift+Q stops the engine. Q or Esc quits the focused panel.
- Once armed, commands do not require a wake phrase. Practise in a blank drawing. Say head mode or hand mode and hold still to re-anchor. Pinch gestures work in hand mode. Center or C recentres. Voice pause can be reversed by voice resume.
- Aim steadily before saying click, double click, right click or hold. The first observed pointer position after speech onset is used. Drift above 0.035 normalized units cancels targeting. Release ends a hold. Holds time out after eight seconds. Scroll up or scroll down runs for up to three seconds. Stop scrolling ends it early.
- For an assistant question, say Hey Glide separately or focus the panel and press A. Wait for the prompt, then ask a short question. Whisper loads on first use. Review the text in the terminal. Press Enter in the panel to send the draft to Groq, or X to discard. Drafts expire in 30 seconds. The full reply appears in the terminal. The microphone can still listen while cursor movement is paused. Exit the app to stop capture.

Only confirmed question text and a fixed system instruction go to Groq. No audio, camera frames, screen images, clipboard, command history or local files are included. The model returns text only. Replies cannot issue input commands or edit code. The assistant has no conversation memory. The native gate permits only one vertical wheel step per valid scroll message from the active combined session. Bridge-only sessions reject wheel commands. The standalone hand launcher requires the optional --enable-scroll flag.

## Scroll a document

Open a long page and place the pointer over its content. Arm tracking after any physical mouse use. Say “scroll down” or “scroll up” while tracking. This sends the first wheel step immediately, followed by one step every 200 ms for up to three seconds. Say “stop scrolling” to end early. Voice scrolling uses the current pointer position in either mode. It does not require a stable click target.

For hands only, use hand mode. Extend index and middle together, curl ring and little fingers, and keep your thumb away from both tips. Point both fingertips above the wrist for up or below it for down. Hold for about 160 ms to begin. The pointer stays in place. Curl the middle finger to stop. If you say “stop scrolling”, return to a single pointing finger before starting again. The panel indicates the current direction. Tracking loss, pausing and physical mouse activity interrupt scrolling. To test without a microphone use tools/hand_desktop.py --enable-cursor --enable-clicks --enable-scroll.

## Validation

Check text chat first. Then verify local pointing and pause, switch modes, test release and scroll timeout, and discard a draft. Try a confirmed question while moving the pointer. Confirm that a network error leaves cursor control responsive. Tests mock the model and input backend. Hardware accuracy, wake phrase reliability and cloud availability need a live session.
