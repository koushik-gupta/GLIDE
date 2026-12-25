# GLIDE Phase 1 · Head tracking preview

The preview draws a virtual pointer inside a 960 × 540 window. The application cursor stays under your control. Run this tool separately from the desktop worker to avoid opening the webcam twice. It has no IPC connection, mouse injection, click gesture or cloud requirement. Live handoff to the native input engine belongs to Phase 2.

## Run on Windows

From the repository root with Python 3.11 x64 and an interactive desktop, use the existing environment or create a new one with the first command.

~~~powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r ai/requirements-profile.txt
.\.venv\Scripts\python.exe tools/head_preview.py --compare-gaze --trace session-01.csv
~~~

Omit both options for head-only preview with no trace. Choose a different camera with `--camera 1`. Keep the preview focused and sit in a comfortable position. Hold still until the dot turns green. Turn right, then tilt your face up and check both directions. The preview mirrors its camera feed once.

| Key | Operation |
| --- | --- |
| B | Switch directly between bridge and absolute. Hold still for a new neutral. |
| M | Cycle absolute, relative, bridge and optional gaze. Starts the new mode at centre and cancels the trial. |
| C | Centre the pointer in bridge, absolute or relative mode. Hold still briefly to set neutral. This ends any active test and releases clutch. |
| R | Relearn head neutral at the current pointer. In gaze mode reset the percentile calibration. |
| Space | Toggle clutch. Move the head back to neutral while frozen, then press again and hold still. |
| + / − | Change head sensitivity in 0.1 increments and restart calibration. |
| [ / ] | Decrease / increase vertical gain by 0.1 without changing horizontal travel. Hold still briefly to rearm at the current position. |
| J | Measure stationary jitter over 10 seconds. Try this away from centre. |
| T | Start or restart a nine-target trial once tracking is active. |
| Q or Escape | Close and release the camera. |

Calibrate gaze by looking around the window for a few seconds. Gaze uses the existing adaptive iris mapper with blink suppression. Head-only mode disables hand and iris inference. In comparison mode the extra iris processing can affect timings.

## Compare bridge movement with head rotation

Run `python tools/head_preview.py --mode bridge --debug`. The yellow ring marks landmark 168 between the eyes. Move that point slightly across the mirrored image. Leaning moves the pointer too. Pose quality still gates tracking. The nose axes in absolute mode show orientation estimated from eight landmarks.

Bridge mode uses the outer eye-corner distance in pixels at calibration as a fixed scale. Each eye span corresponds to 90 horizontal or 75 vertical controller units. With default gains and dead bands, moving from neutral to an edge takes about 21% of that span horizontally or 11% vertically. These are displacement settings, not measured head angles. Press R after changing seating distance.

Run T and J, then press B, hold still and repeat under the same lighting and distance. Compare hits, availability and RMS jitter. Each trial's `motion_range_p05_p95` reports the 95th minus 5th percentile for yaw, pitch and bridge coordinates during valid tracking. Lower angular ranges with similar accuracy suggest less turning. Check whether this requires more leaning or increases drift. Press Q to save debug results.

## Motion contract

The estimator accepts a timestamped TrackerFrame. Eight FaceMesh landmarks and an approximate rigid reference determine pose using SQPnP and iterative refinement. Model coordinates increase right, down and away from the camera. Positive yaw moves right and positive pitch moves down. Roll is diagnostic. Normalized landmark centre measures translation independently. The estimated focal length defaults to the larger image dimension. Supply a measured value using `--focal-px` for the current resolution. The camera model assumes centred principal point and negligible lens distortion.

Reject failed frames, clipped or degenerate geometry, eye span below 32 px, excessive rotation and poor projection fit. Quality is 1 minus RMS reprojection error divided by 20% of the eye span, floored at zero. The default entry score is 0.40. Once tracking, the cutoff falls to 0.35 until loss. Set `--min-confidence` to change the entry score. The difference is capped at 0.05 and 12.5% of the configured score. Zero-quality samples are always rejected. CSV rows include the active cutoff and raw quality even for rejected scores. Missing or invalid geometry has a blank quality field. Facial proportions, motion blur and expressions can affect it.

The controller waits for 200 ms within a two-degree radius. Stale, invalid or out-of-order samples freeze motion. In absolute mode, a dropout or camera gap of up to one second from the last valid pose preserves neutral. The first returning frame holds position, then filtered movement resumes. Longer gaps, clutch, explicit recentering and implausible steps require fresh calibration at the held position. Relative mode recalibrates after any loss. Smoothing uses elapsed time. Movement is limited to 9% of normalized travel per sample and 2.5 normalized units per second.

- **Absolute** maps filtered angles around the calibrated neutral to a fixed pointer anchor. With default settings, moving outward from neutral takes about 18.9° horizontally or 8.4° vertically to reach an edge from centre. Each axis has its own moving dead band to absorb tremor at any position. A second neutral band removes the residual offset on return. Reversing direction may therefore require about 0.9° of movement.
- **Relative** accumulates angular changes outside a moving dead zone. Faster changes increase gain up to the acceleration limit. Use clutch to return to neutral without reversing the cursor.

Tune with `--gain-x 1.0 --gain-y 1.6 --sensitivity 1.0 --dead-zone 0.45 --smoothing-ms 65 --acceleration 0.65`. These are session settings. The preview never changes the production profile.

Use `python tools/head_preview.py --debug` for a side-by-side view. This enables CSV and JSON logging in `results/head_tracking/`. Press J while pointing at a troublesome spot and compare RMS jitter with tracking availability. If vertical motion overshoots, lower the gain with [. If fine corrections feel sticky, try `--dead-zone 0.35`. Changing gain cancels an active trial. Press T to restart.

## Evidence and choice of default

Run `python tools/head_benchmark.py` inside the environment. An independent pinhole projection uses the same reference shape as the solver, 0.2 px Gaussian noise and a fixed seed. The ten-second path contains rest, a 12° turn, return, horizontal translation, occlusion and reappearance at a different angle.

| Simulated FPS | Mean absolute yaw error | Relative return error | Absolute return error | First recovery step, both |
| --- | ---: | ---: | ---: | ---: |
| 15 | 0.175° | 0.001053 | 0 | 0 |
| 30 | 0.177° | 0.009994 | 0 | 0 |
| 60 | 0.183° | 0.001482 | 0 | 0 |

Distances use coordinates normalized by each canvas dimension. Return error compares the six-second position to the start. Absolute is the provisional default because it returned to centre consistently in this test. The benchmark tests projection and filtering. Matching reference shapes omit individual facial variation. These numbers cannot establish user pointing accuracy.

Run `python -m pytest ai/tests/test_head.py -q` for motion, pose, scoring and lifecycle regression tests. The vision CI jobs additionally load the astronaut fixture from the scikit-image 0.25.2 wheel and run `python tools/head_smoke.py`. All eight scale, brightness and mesh combinations returned poses locally. This fixture checks the landmark interface on a still photo.

## Live acceptance still pending

1. Run the three modes under the same camera position and resolution. Use normal and dim lighting at two measured distances. Vary the order across sessions. Use a new trace name for each condition.
2. Press T and aim at each ring for three seconds. The final second per ring contributes to the score. The console reports hits within 35 px, valid frames, total scored frames and median error among valid frames. Missing frames sampled during the scoring window count as misses. These are frame-level metrics. Record any camera stalls separately.
3. Between trials, repeat the neutral hold, recenter, clutch and hand-over-camera tests. Check for drift, freezes, reacquisition jumps, fatigue and the need to reposition. Compare lost frames and accuracy together.
4. Record the hardware, distance, light, sensitivity, mode, trial scores and observed issues. Review the default before enabling native output.

The optional CSV contains timestamps, orientation, quality, face centre, pointer position, target index, state and sensitivity. No images or audio are written. Treat motion traces as private and keep them out of source control. Existing files are protected from overwrite.
