# GLIDE Island

Click outside the panel to fold it into a small floating island. Click the island to open it again. Drag the header or the island to move it. An outside click preserves unsent text. A pending review continues to expire on its original timer and cannot be confirmed while hidden.

Open the **…** menu for recent activity, keyboard shortcuts, collapse and quit. Use the back arrow to leave a subpage.

![Expanded assistant with tracking active](images/glide-assistant.png)

![Compact island while tracking](images/glide-island.png)
![Island showing speech capture](images/glide-listening.png)

The glider blinks, tilts and moves its wings with speech. While compact, the island widens for commands and listening, thinking or speaking. Hover to see tracking status. The two tracking icons distinguish head and hand mode. Green indicates normal operation, amber means paused and coral indicates lost tracking. Review prompts and errors reopen the full panel. Ordinary replies stay compact when you are working in another app.

## Try the design without devices

Run these commands from the project root. The demo uses synthetic data. It never starts the engine, opens a microphone or camera, or sends a request.

~~~powershell
.\.venv\Scripts\python.exe -m pip install -r ai/requirements-island.txt
.\.venv\Scripts\python.exe tools/island_preview.py
~~~

Click the microphone for a simulated request. Press Enter to simulate sending, then Y to preview the mode change. Type a general question to preview an answer. Collapse the panel and watch the simulated head and hand states change. Press A with the island focused to try the compact listening animation. The preview uses the same compact design as the live app. Look for PREVIEW in the expanded panel.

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
| / or click the field | Type a request. Enter opens the review |
| Enter during review | Send the displayed request to Groq within 30 seconds |
| Y during action review | Confirm within 10 seconds. Aim first for pointer actions |
| X | Discard a review, ignore a pending answer or stop speech |
| C | Recenter |
| Esc | Leave the field or a subpage, then collapse or expand |
| Q or **… → Quit Glide** | Exit GLIDE |

Focus the panel for single-key shortcuts. While typing, letters are text. Physical mouse input still pauses the pointer. Focus the panel before arming for action confirmations. When the panel is collapsed, normal voice and gesture control still work. Local actions do not require Groq. Cursor arming stays keyboard-only.

## What the island shows

The header shows tracking and recent command feedback. The wave bars react to speech detection and animate during playback. The activity view keeps the last 30 observed transitions and command notices in memory. A recognized command is not proof that the target application accepted it. Review text and assistant replies are not stored in this activity list. The launcher still prints reviews and answers to its terminal.

The panel uses a neutral tinted surface, a fine double rim and two light reflections. On Windows 11 build 22621 and newer it requests a transient acrylic backdrop from the desktop compositor. The exact blur depends on the OS and window compositor. A translucent smoke material works without native effects. Disabling Windows transparency before launch selects a solid surface. GLIDE never captures your screen to draw this effect.

Qt paints on the main thread. The desktop worker owns the camera, native connection, dialogue and input decisions. The panel samples the latest immutable state every 50 ms and drops expired or mismatched review keys. Repeated approvals cannot run the same proposal twice. Closing the panel signals the desktop loop to release input and shut down.
