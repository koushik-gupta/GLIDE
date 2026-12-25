# Phase 2.6 · Hand tracking and virtual drag preview

Close other camera sessions. In PowerShell from the repository root, use the Python 3.11 environment from the Bridge preview.

~~~powershell
.\.venv\Scripts\python.exe tools/hand_preview.py --mode pip
~~~

For a new environment install dependencies with `python -m pip install -r ai/requirements-profile.txt`. This tool uses one mirrored webcam and one hand. No native engine, desktop cursor, real click or face inference is needed.

## Virtual cards

The preview starts with the pointer over card 1. Hold your hand still to calibrate, then open thumb, index and middle fingers until the panel shows ready.

- Touch thumb to index and reopen to select a card. A confirmed pinch grabs the card at the current pointer offset.
- Keep the pinch closed for at least 250 ms after confirmation. Move your hand about one fifth of a palm length to begin dragging. When the status shows dragging, move the card into the green area. Reopen to drop. Holding in place and releasing counts as one click.
- Touch thumb to middle finger with the index extended and separate. Reopen to change the card colour. This simulates a right click.
- Press D to reset the cards. Space, mode changes, clipped pinch landmarks or tracking loss cancel the grab and restore the original card position. Open your fingers before grabbing again.

Pointing uses the selected landmark. During a drag, the reference switches to the filtered wrist, index base and middle finger base with weights 20%, 35% and 45%. The switch rebases movement so the cursor stays in place. The CSV records button, dragging and action. Session summaries count actions outside guided trials. P counts index pinch confirmations, including holds, separately from completed clicks. None of these gestures reach Windows.

## First session

Keep the full hand visible, extend the index finger and hold still for about 0.6 seconds. The blue dot marks the raw reference. The yellow ring marks the filtered point. The virtual pointer turns green when ready. Move your hand to steer, then press Space to freeze while you reposition. Press Space again and hold still.

| Key | Action |
| --- | --- |
| 1, 2, 3 | Index tip (8), middle joint (6), base (5) |
| 4 | Palm centroid (0, 5, 9, 13, 17) |
| 5 | Weighted index using 50% tip, 30% distal joint, 20% middle joint |
| M | Cycle modes and centre |
| C / R | Centre and recalibrate / recalibrate at current point |
| F | Toggle precision with 40% gain and no acceleration |
| + / - | Change sensitivity by 0.1 |
| J | Hold still away from centre for 10 seconds |
| T | Follow nine targets, three seconds each |
| K | Calibrate pinch distance for this session. Hold open for two seconds, then pinch and hold for two seconds. Keep the middle finger separate. |
| P | Follow five OPEN and PINCH ONCE prompts over 15 seconds |
| Q / Escape | Close camera and save summary |

Switching modes, changing settings, clutching or recalibrating cancels the current trial. Finish one test before starting the next. Run J and T for each mode in the same lighting and at the same distance. Repeat in reverse order to check for practice effects. Compare RMS jitter alongside availability, median error, target completion, frame hit rate and FPS. PIP is the default following the live pointing comparison. Press K before P to tune pinch contact. After calibration, reopen your hand and wait for tracking to resume. A rejected calibration keeps your prior threshold.

T uses the Bridge preview's 960 × 540 canvas and 35 px radius. The final second per target is scored. A hit requires median valid error within the radius. Missing samples count against frame hits. A target with no valid samples misses. P counts simulated events inside each 1.5 second pinch window and unexpected events during open windows. Fully separate thumb and index between prompts. A missed cue can reflect user timing. This is a prompted exercise, not independently labelled gesture accuracy.

## Tuning and limitations

Run `--help` for camera, gain, sensitivity, acceleration, smoothing and pinch settings. Increase `--smoothing-ms` from 90 to 110 if shaky. Increase `--dead-zone` from 0.015 to 0.025 for more resistance to tremor. A larger zone can hide small movements.

The adaptive One Euro filters smooth each landmark in image space. The speed estimate and cursor deltas use smoothed palm size. Neutral calibration estimates the 85th percentile of reference movement in palm units. The adaptive contribution is capped at 0.06. The controller limits travel per update and freezes on invalid geometry, stale frames or loss. A short interruption reanchors the next sample. A gap above 350 ms requires fresh calibration. Handedness and motion checks reduce swaps, but cannot uniquely identify two hands of the same side.

The pinch detector uses approximate landmark depth, palm scale, index joint geometry and middle finger separation. It requires visible opening, at least two close samples spanning 60 ms and reopening before repeating. The distance uses half weight on estimated depth and separately rejects large depth gaps. The cursor freezes during closing and release. A sustained left pinch with deliberate palm travel enables dragging. Loss cancels pending events. The JSON pinch report includes minimum distance ratios, blocked frame counts and closing frames per prompt. Block counts can overlap natural movement before contact. They do not establish the cause of a miss by themselves. The trial does not send mouse commands.

Local CSV telemetry and JSON summaries are stored under `results/hand_tracking/`. The CSV logs camera pixel references, normalized cursor coordinates, state, scale, pinch and timings. Camera plus processing time includes image acquisition. No photos or video are saved. Run `python -m pytest ai/tests/test_hand_tracking.py -q` for synthetic tests.

## Edge tracking

The preview pads each horizontal side by 8% for hand detection and maps coordinates back to the real image. Use `--no-edge-padding` to compare the original camera crop. In PIP mode keep your wrist, index base, index middle joint and middle finger base visible. Peripheral fingers may extend slightly beyond the frame. Pinch detection disarms if its required landmarks leave the image and requires reopening. The panel and CSV report the reason for any freeze. The session JSON counts lost frames by reason under `per_mode`.
