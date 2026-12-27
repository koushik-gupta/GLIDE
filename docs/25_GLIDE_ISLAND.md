# GLIDE floating assistant

The live app and regular preview start with just the glider near the lower right of the work area. The 98 px wingspan leaves room for a gentle bank and blink within a fixed 112 × 64 logical pixel window. Click the glider to fly it into the glass panel. Drag it away from anything you need to reach. Dragging the panel header also moves the glider’s return position for this session.

![Floating glider on the demo background](images/glide-island.png)

Hover, voice activity and tracking changes never resize the logo or pop open the panel. Green eyes signal a pending review and red eyes indicate a session error. Click the logo to see the details. An outside click returns to the logo and preserves unsent text. Hidden requests keep their original expiry and cannot be approved until you open the panel.

Open **…** for recent activity, shortcuts, **Back to logo** and **Quit Glide**. Use the arrow in the header to return to the assistant. The menu uses the same glass surface. Use ↑ and ↓ to select a row and Enter to activate it.

![Menu rendered in the lens demo](images/glide-menu.png)

## Liquid lens

The rim bends the image behind it while the text, microphone and glider stay sharp. The left half below uses blur alone. The right half uses the same blur with a displacement map. Follow the fine lines as they cross the top and right edges.

![Blur and lens comparison on the same synthetic backdrop](images/glide-refraction.png)

### Try it without reading the desktop

~~~powershell
.\.venv\Scripts\python.exe -m pip install -r ai/requirements-island.txt
.\.venv\Scripts\python.exe tools/island_preview.py --lens-demo
~~~

The lens demo starts open. Drag the header across the test lettering or collapse and drag the logo. Press **B** outside the text box to toggle BLUR and LENS. The demo reads its own artwork only. Keep the panel inside the test scene. This is the best mode for recording a presentation.

![GLIDE with the lens enabled in the test scene](images/glide-lens.png)

### Use the lens over Windows apps

Enable Windows transparency. Choose one of these launchers. This optical pass uses NumPy and OpenCV and needs no native library rebuild.

~~~powershell
.\.venv\Scripts\python.exe tools/island_preview.py --liquid
.\.venv\Scripts\python.exe tools/glide.py --enable-cursor --assistant --liquid
~~~

**Privacy and recording.** Only the explicit --liquid option reads desktop pixels. While open, it samples the rectangle immediately underneath the glass panel, processes it locally, and keeps one filtered frame in memory. It does not save images or send them to the assistant. To prevent the lens from sampling itself, Windows excludes the overlay from supported screen captures. The overlay can therefore be missing in screenshots, recordings and screen sharing. Use --lens-demo or omit --liquid when recording. The glass opens around the glider over 340 ms. The lens uses its final screen coordinates from the first frame so background details remain aligned. The glider retraces its path when you click away. Escape can reverse the motion in progress. Returning to the logo releases it and stops sampling. Without the display exclusion or with transparency disabled, the launcher falls back to the standard backdrop.

The implementation adapts the supplied Code Boss liquid glass example. It uses a rounded signed distance field, a 25 px circular bezel and displacement scale 90. Red, green and blue use relative scales of 1, 1.12 and 1.24. A 1.2 px smoothing pass on the map, 3 px blur after displacement and 165% saturation reproduce the reference optics. Geometry maps are cached, with the foreground painted separately. GLIDE retains its own corner radius and dark tint.

### Standard transparency check

This offscreen render shows the transparent fallback over a checkerboard. The pattern is visible at the corners and through the panel. The Windows compositor adds blur on supported systems.

![Expanded panel over a checkerboard](images/glide-assistant.png)

## Try the design without devices

On Windows, close earlier GLIDE sessions and run these commands from the project root. Build the small glass library once with the same MSVC and CMake setup used for the engine. The demo uses synthetic data. It never starts the engine, opens a microphone or camera, or sends a request.

~~~powershell
.\.venv\Scripts\python.exe -m pip install -r ai/requirements-island.txt
cmake -S . -B build
cmake --build build --config Release --target glide_glass --parallel
.\.venv\Scripts\python.exe tools/island_preview.py
~~~

Check the terminal for **GLIDE backdrop: Windows live glass**. Click the glider. Move the panel across the boundary between a dark and a light window. The material should change underneath the text. Click away and check that the logo has no rectangular surround. If the terminal reports **Clear overlay**, verify that build/bin/Release/glide_glass.dll exists and that Windows supports the live brush. If transparency is disabled in Windows, enable Transparency effects in Settings → Personalization → Colors and relaunch.

Click the microphone for a simulated request. Press Enter to simulate sending, then Y to preview the mode change. Type a general question to preview an answer. Click outside and move the pointer over the glider. The wings should keep moving gently while the launcher stays in place, even as simulated events arrive. Reopen the panel and check **… → Recent activity** for the latest events.

## Use your Windows session

After [desktop setup](24_UNIFIED_AND_GROQ.md), close the demo and run the following command.

~~~powershell
.\.venv\Scripts\python.exe tools/glide.py --enable-cursor --assistant
~~~

Omit --assistant to keep local commands only. Add --mode hand to start with hand tracking. Add --classic for the original OpenCV window. The launcher also falls back to that window if it cannot import Qt.

| Input | Effect |
| --- | --- |
| Ctrl+Shift+G | Arm or pause the cursor globally |
| Ctrl+Shift+Q | Emergency stop globally |
| Ctrl+Alt+Home | Center and recalibrate while active |
| A or microphone | Start a voice request. Wait for the listening prompt |
| / or click the field | Type a request. Enter submits it. Ordinary questions skip review by default |
| Enter during review | Send the displayed request to Groq within 30 seconds |
| Y during action review | Confirm within 10 seconds. Aim first for pointer actions |
| X | Discard a review, ignore a pending answer or stop speech |
| C | Recenter |
| Esc | Leave the field or detail view. From the menu or home, return to the logo |
| Enter or Space on the focused logo | Open the assistant |
| Q or **… → Quit Glide** | Exit GLIDE |

Focus the panel for single-key shortcuts. While typing, letters are text. Physical mouse input still pauses the pointer. Focus the panel before arming for action confirmations. When the panel is collapsed, normal voice and gesture control still work. Local actions do not require Groq. Cursor arming stays keyboard-only.

## What the panel shows

The header shows tracking and recent command feedback. The wave bars react to speech detection and animate during playback. The activity view keeps the last 30 observed transitions and command notices in memory. A recognized command is not proof that the target application accepted it. Review text and assistant replies are not stored in this activity list. The launcher still prints reviews and answers to its terminal.

On Windows 11 the library puts a rounded host backdrop brush behind the Qt controls. The compositor handles the blur, constrained to the actual glass shape. Qt owns the tint, highlights, transparent margins and shadow. The library follows the window position and display scale. This default mode does not read desktop images. Blur strength depends on the system. Use --liquid for the refracting rim. Without the optional library or compositor support the overlay stays transparent, with no native blur. The solid setting takes priority when Windows transparency is off.

Qt paints on the main thread. The desktop worker owns the camera, native connection, dialogue and input decisions. The panel samples the latest immutable state every 50 ms and drops expired or mismatched review keys. Repeated approvals cannot run the same proposal twice. Closing the panel signals the desktop loop to release input and shut down.
