# Windows hand cursor

Close the virtual preview and head launcher first. Use the primary display and keep your mouse available. Build this branch with the same x64 Visual Studio environment used for the bridge cursor. The launcher checks the engine's hand permissions and refuses an incompatible build.

~~~powershell
cmake -S . -B build -A x64
cmake --build build --config Release --target gestureflow_core --parallel
.\.venv\Scripts\python.exe tools/hand_desktop.py --enable-cursor
~~~

Start with movement only. The status window opens paused. Put your pointer in a blank area, release physical buttons, show your open hand and press Ctrl+Shift+G. Hold still briefly to anchor. Move the index finger's middle joint (PIP) to steer. The default smoothing is 90 ms and the dead zone is 0.015. Use Ctrl+Alt+Home to centre while active. Physical mouse activity pauses the session. Ctrl+Shift+Q stops it globally. Q or Esc exits from the focused status window.

## Test buttons in a blank drawing

Quit the first session, then run

~~~powershell
.\.venv\Scripts\python.exe tools/hand_desktop.py --enable-cursor --enable-clicks
~~~

1. Activate with Ctrl+Shift+G. Briefly pinch thumb to index and reopen for a single click.
2. Keep pinching until the panel shows holding, then move to draw a line. The native left button goes down after about 250 ms of confirmed closure. Reopen to drop. Check that moving again leaves no line.
3. Pinch thumb to middle with index extended, then reopen for a right click.
4. Repeat a drag and hide your hand, pause or move the physical mouse. Verify the button releases and a fresh gesture is required. A release can complete a drop at the current location. Practise away from files and controls.

The controller uses a private engine session. Each toggle or centre invalidates previously queued input. The native engine rejects button requests unless explicitly enabled. A held button is released if camera-loop health polls stop for about 450 ms plus polling time, even if the IPC heartbeat continues. Keyboard and wheel commands are blocked in hand mode. The virtual hand lab remains separate.
