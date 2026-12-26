# Phase 2.7 · Local voice preview

This is an independent microphone preview. It has no camera, IPC client, mouse or keyboard injection. “Pause”, “release” and mode switches are predictions only. To stop capture, focus the window and press Q or Esc or close it.

## Windows setup

From the repository root with the existing Python 3.11 environment, run

~~~powershell
.\.venv\Scripts\python.exe -m pip install -r ai/requirements-voice-preview.txt
.\.venv\Scripts\python.exe tools/voice_preview.py
~~~

The first launch downloads Faster-Whisper tiny.en. No key is required. For a fully offline launch pass --model with the path to a previously downloaded CTranslate2 Whisper model directory. Try --model base.en to retest the previous model. The preview now uses a single deterministic decoding pass, a fixed prompt listing all commands and no timestamp tokens. The prompt is independent of the trial target. If the microphone fails, check Windows microphone access for desktop apps. Run with --list-devices then select an input with --device INDEX. Capture requires mono 16 kHz. The preview uses Tk from the standard Windows Python installer.

## Try the commands

Wait for Listening. Say one phrase, then pause. The window shows the completed transcript, command or rejection reason, and elapsed milliseconds from the end of detected speech. Try click, double click, right click, hold, release, scroll up, scroll down, stop scrolling, center, pause tracking, resume tracking, head mode, hand mode, pause video and play video. No wake word is required. Ambient speech can trigger a prediction.

Press T to start a one-minute trial. Speak each command once near the start of its 3.5 second slot. Follow the last three prompts for silence and unrelated speech. One matching prediction and no extra accepted commands scores a hit. A miss counts even if speech detection never triggered. Negative slots count every accepted command as a false activation. Slots use speech onset, so a late result still belongs to its original prompt. Results close 4.5 seconds after the last slot. The terminal and results/voice JSON include predictions and summary metrics. Raw transcripts appear on screen only. Audio is held in memory and discarded.

## Optional Vosk comparison

For a quick comparison use the following commands. The Vosk package fetches and caches its small English model on first use. No API key is needed.

~~~powershell
.\.venv\Scripts\python.exe -m pip install vosk==0.3.45
.\.venv\Scripts\python.exe tools/voice_preview.py --engine compare
~~~

Verify the displayed microphone before pressing T. The terminal includes the device name, rejection counts, slots without a result and matches before filtering. A pre-filter match means exactly one recognized command candidate in the slot matching the prompt, even if rejected for timing or confidence. Only accepted predictions count towards accuracy. The JSON diagnostics show command candidates, confidence evidence and timings by prompt without storing arbitrary speech. The median across decoded results includes rejections. Busy and overlong events skipped before decoding have no latency. A grammar or prompt can bias results toward commands, so always run the negative prompts.

For manual setup, install the optional provider and extract a small English model from [Vosk models](https://alphacephei.com/vosk/models) outside the repository. Supply the folder containing am/final.mdl. For example, if the extracted folder is named vosk-model-small-en-us-0.15 in Downloads, run

~~~powershell
.\.venv\Scripts\python.exe -m pip install vosk==0.3.45
.\.venv\Scripts\python.exe tools/voice_preview.py --engine compare --vosk-model "$HOME\Downloads\vosk-model-small-en-us-0.15"
~~~

Compare mode sends the same segmented waveform to both engines in parallel. Use --engine vosk with the same path to measure standalone Vosk cost. Both modes use Silero from the Faster-Whisper package. Only the selected recognizers load. Repeat trials in quiet and with normal background noise. Run engines individually for CPU and memory comparison. The process CPU sample can exceed 100% on multiple cores. RSS is in MiB. Concurrent runs share resources and can increase latency.

## Decision rules and limits

Silero gates recognition with 96 ms minimum speech and 224 ms trailing silence. Capture buffers 600 ms. After a frame gap the segmenter resets and waits for quiet. Each recognizer accepts one in-flight clip and drops new clips while busy. The complete phrase must match a supported request, including optional polite introductions and endings. Vosk requires minimum word confidence of 0.75. Whisper uses mean segment log probability of at least -0.8 and no-speech probability below 0.55. These measures are different and need device testing. Repeated commands within 500 ms of the previous accepted command's end, speech over 4 seconds and decisions over 1.5 seconds late are rejected.

Median and p95 latency cover accepted decisions including endpoint detection. Median inference measures decoder work for all decoded clips. Neither measures desktop response. Before enabling actions, verify false activation rates, real command accuracy and impact on camera FPS. Desktop integration still needs pointer anchoring, explicit arming and safe release on interruption.

The existing cross-platform CI discovers ai/tests/test_voice_preview.py automatically. Run python -m pytest ai/tests/test_voice*.py -q in Bash or python -m pytest ai/tests -k voice -q with the full test environment.
