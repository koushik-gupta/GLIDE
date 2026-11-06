# GLIDE V1-G1 Voice-Only Runtime Test

This procedure runs the existing isolated voice worker directly. It does **not** start the Rust daemon, C++ input engine, Python vision worker, camera, gaze tracking, or hand tracking.

## 1. Prepare the Python environment

From the repository root, activate the project's virtual environment and install the AI requirements if you have not already done so:

### Linux / WSL

```bash
source .venv-linux/bin/activate
python -m pip install -r ai/requirements.txt
```

### Windows PowerShell

```powershell
.\.venv-win\Scripts\Activate.ps1
python -m pip install -r ai\requirements.txt
```

The voice worker uses the configured Faster-Whisper model. The first run may download model assets, so allow time and ensure network access is available for that initial download.

## 2. Start voice-only mode

Run from the repository root:

### Linux / WSL

```bash
cd ai/src
python -u -m voice.worker_main
```

### Windows PowerShell

```powershell
Set-Location ai\src
python -u -m voice.worker_main
```

This invokes the existing V1-G1 voice worker directly. No supervisor PID is supplied, so it runs without the Rust supervisor watchdog. Its stdout remains the newline-delimited `GLIDE_VOICE_EVENT ` protocol stream; diagnostic logs are written to stderr.

To explicitly opt into the energy-based VAD fallback when the Silero VAD model cannot load, append `--allow-energy-vad-fallback`. This changes the VAD backend and should be recorded when reporting test results. Do not enable it for the normal Silero VAD test.

Optional worker settings:

- `--start-muted` starts with the microphone muted.
- `--model base.en` selects the Faster-Whisper model (default: `base.en`).
- `--compute-type int8` selects inference compute type (default: `int8`).
- `--cpu-threads 4` selects CPU thread count (default: `4`).

## 3. What to verify

1. The worker emits a `WORKER_READY` event.
2. Its listening state becomes `LISTENING` (not `DEGRADED_NO_MIC` or `MUTED`).
3. Speak a short sentence near the microphone. Expect `SPEECH_START`, `SPEECH_END`, then a `TRANSCRIPT` event containing the recognized text.
4. Check the reported device name and hardware mute status.
5. Check that no audio-device, VAD-model, or STT-model error is reported.

The event stream is intentionally machine-readable and may be verbose. Transcript content appears in the `transcript_raw` and `transcript_normalized` fields of a `GLIDE_VOICE_EVENT ` transcript event.

## 4. Stop the worker

Press Ctrl+C in the terminal. The worker's shutdown path stops audio capture, closes the STT provider, and emits its shutdown event.

## Important scope and safety

- This is a voice-worker isolation test, not a full V1-G1 supervisor integration test.
- It does not dispatch mouse, keyboard, gaze, or hand actions. V1-G1 remains observation-only.
- Because this direct test has no Rust supervisor, it does not validate Rust-to-worker control forwarding, supervisor restart limits, daemon REST mute/unmute endpoints, or integrated shutdown ordering.
- The worker's control protocol is read from stdin. This standalone procedure is intended for listening/transcription validation; use the integrated daemon for supervisor-controlled mute/unmute and control-bridge acceptance tests.
