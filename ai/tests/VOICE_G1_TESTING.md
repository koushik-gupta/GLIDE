# GLIDE Voice V1-G1 test guide

Run from the repository root after installing the AI test dependencies:

```bash
python -m pytest ai/tests/test_voice_g1_schema.py ai/tests/test_voice_g1_transport.py ai/tests/test_voice_g1_capture.py ai/tests/test_voice_g1_runtime.py ai/tests/test_voice_g1_worker.py ai/tests/test_voice_g1_recognition.py ai/tests/test_voice_g1.py -q
```

Run the full Python suite:

```bash
python -m pytest ai/tests -q
```

Run the focused voice suite with verbose test names:

```bash
python -m pytest ai/tests/test_voice_g1_*.py -vv
```

The voice tests are designed to be deterministic and hardware-independent:
- PortAudio is replaced with fakes; no physical microphone is opened.
- ONNX and faster-whisper are mocked where inference behavior is under test.
- Worker lifecycle tests use in-memory streams and fake capture/STT providers.
- No real child voice worker, camera, native input engine, or OS input dispatch is started by the focused unit tests.

Environment-dependent checks still need a separate manual/integration pass on Windows and Linux/WSL: actual microphone enumeration and mute transitions, WASAPI/PortAudio behavior, compatible Silero ONNX assets, local faster-whisper model availability, Rust supervisor process lifecycle, and end-to-end vision/native IPC.

The test suite is not a claim that the runtime has passed. These files define the checks; execute them after pulling the branch and installing dependencies.
