# GLIDE upgrade · Phase 0 engineering baseline

**Decision** — Use the voice integration snapshot for the upgrade. Physical Windows acceptance remains open. This report tracks [the upgrade plan](17_UPGRADE_IMPLEMENTATION_AND_VALIDATION.md), separate from the earlier documentation review.

## Source and scope

| Compared with architecture snapshot 682e97a7 | Commits ahead / behind | Decision |
| --- | --- | --- |
| Voice 59980598 | 2 / 0 | Both additions are upgrade documents. Keep the observation-only voice worker. |
| IPC 2c7bde0c | 121 / 0 | Integration history is present. Keep one Python input client and one native session. |
| Main 14e163f6 | 200 / 8 | The eight main-only commits affect README and docs only. Reconcile their wording at integration without replacing runtime files. |

The tracker owns acquisition and both landmark models. The hybrid worker selects hand or gaze and routes input through private IPC. C++ owns session validity and held inputs. Rust supervises the processes and hosts the React settings build. Voice records observations. Head control, new voice actions, cloud inference and the task agent remain outside this change.

## Findings and regression coverage

| Finding | Change and evidence |
| --- | --- |
| A partially curled middle finger could contribute time toward a later right press. A rapid repeat could lose the release frame. | Require one continuous eligible finger choice and retain fully open release evidence. Constant-size evidence replaces the growing candidate list. Test ambiguity, repeats, side swaps and idle takeover at 15, 30 and 60 Hz in ai/tests/test_phase0_input.py. |
| Middle-finger approach could leave a stationary hand in gaze mode. | Both eligible pinch approaches reclaim hand control. Deliberate simultaneous closure produces no press. |
| A refused target move could still send button down. | Require the target acknowledgement for each discrete press. Missing geometry, nonfinite coordinates and rejected moves fail closed. Continuous motion stays asynchronous. Exercise right press, release and pause over real IPC with the fake OS backend. |
| Windows could process Ctrl+Shift+G in both polling and the window message loop. | Registered pause uses the message path. The router still polls for emergency stop and restores pause polling when registration fails. The native D4 test exercises all three cases. |
| macOS compilation referenced an undeclared permission cache. | Query accessibility permission directly during construction. The macOS build compiles the affected backend. |
| Three audio tests used old device fakes or confused startup with steady-state timeout. | Resolve a concrete fake device index and check the exact startup deadline and first overdue callback. No microphone required. |
| Branch filters and test lists omitted upgrade work and voice coverage. | Shared Actions workflow on pushes and PRs runs all CTest and pytest suites, locked Rust checks and tests, a UI build, and headless vision profiles. Download the JUnit, CTest log, profile JSON and UI bundle from the run. Deployment and branch protection remain separate. |

## Measurements and limits

| Input and environment | Result | Interpretation |
| --- | --- | --- |
| Existing t1.csv, 1,883 samples | 15.07 FPS, p95 interval 80.223 ms, maximum 142.022 ms | 1,882 timestamp differences. The 478 right pinch or drag frames have no ground-truth intent labels. They cannot establish a false-click rate. |
| Linux sandbox, Python 3.12.16, synthetic hand, 10,000 iterations | Logic p95 0.042 ms, process CPU 99.1% of one core, ending RSS 34.05 MiB | Unpaced logic test with vision-only output. No camera, inference or native input. |
| Same sandbox, 100 blank 640×480 images | Hand p95 31.07 ms, face 9.74 ms, full iteration 38.41 ms, CPU 123.2% of one core, ending RSS 265.05 MiB | Real model calls with no detections. Startup included in first inference. Do not extrapolate to a tracked user. |
| [Hosted e7387dde run](https://github.com/koushik-gupta/GLIDE/actions/runs/51791334286), 50 acknowledged moves per OS | Linux p95 0.204 ms, Windows p95 16.293 ms | Round trip to C++ fake backend. This intermediate run also exposed the unavailable 0.10.14 vision wheel. The new shared pin is 0.10.21 with one OpenCV contrib package. |

The IPC sample includes scheduling and transport. It excludes display response. Run profiles on the same laptop and power settings before comparing changes. Prioritize measuring Windows press latency and the hand model on real hands. Report failure counts separately from frame timing. No measured camera-to-visible-input latency is available here.

## Reproduce on Windows x64

Use Python 3.11, VS 2022 C++ desktop tools with a Windows SDK, CMake 3.20+, Rust stable MSVC, WebView2, Node 22 and npm. Start PowerShell in the repository root. Use a fresh virtual environment. Stop on the first failed command.

~~~powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r ai/requirements-profile.txt
python -m pip check
cmake -S . -B build -A x64 -DBUILD_TESTING=ON
cmake --build build --config Debug --parallel
ctest --test-dir build -C Debug --no-tests=error --output-on-failure
python -m pytest ai/tests -ra --timeout=90
npm --prefix ui ci
npm --prefix ui run build
cargo check --locked --manifest-path daemon/Cargo.toml --all-targets
cargo test --locked --manifest-path daemon/Cargo.toml
python tools/phase0_profile.py --mode synthetic --frames 10000
python tools/phase0_profile.py --mode blank --frames 100
python tools/phase0_profile.py --mode camera --frames 1800 --camera 0
~~~

The camera command opens the selected camera, keeps images in memory and uses a simulated pointer. Capture includes waiting for the camera. Inference timings cover each model call. Logic covers the orchestrator with simulated output. The profile reports nearest-rank percentiles and the final resident set of this process only. Install ai/requirements.txt for the complete runtime including optional voice dependencies. Local model assets and microphone consent are separate from unit tests.

## Physical acceptance record

Use a disposable test desktop and an empty drawing canvas. Record commit, OS, CPU, RAM, camera, resolution, displays, scale and power mode. Stop the test if any held input fails to release. Leave the following checks open until observed on hardware.

- [ ] Record idle and five minutes of active tracking under normal and dim light. Compare fresh FPS with 25 FPS and separately measure p95 camera-to-input against 80 ms. Use synchronized instrumentation or external video and identify the measured endpoints.
- [ ] Label 30 left clicks, 30 right clicks and 10 rapid pairs. Include two minutes of open-hand rest, mixed finger closure and scrolling. Count misses, wrong buttons and unrequested clicks. Retain only consented observations.
- [ ] Verify Ctrl+Shift+G pauses once during a drag and releases the held button. Verify explicit resume. Check physical mouse takeover, camera disconnect, worker termination and watchdog recovery separately.
- [ ] Verify Ctrl+Shift+Q stops injection and releases buttons. Confirm stale queued movement cannot replay on restart. Repeat on a second display with mixed scaling.
- [ ] Attach dated results and unresolved errors. A green simulated run alone cannot close this gate.

If the new pinch logic regresses a labelled gesture, retain the trace and revert the affected change on the upgrade branch. Keep native stop and acknowledgement checks enabled. Avoid changing recognition thresholds from unlabelled CSV counts.
