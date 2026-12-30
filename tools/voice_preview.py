"""GLIDE local voice lab. Microphone only, no desktop actions."""
import argparse
import json
from pathlib import Path
from queue import Empty, Queue
from statistics import mean
import sys
from threading import Event, Thread
import time

import psutil

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ai/src"))
from voice import languages
from voice.commands import COMMANDS
from voice.recognition.vosk_stt import DEFAULT_MODEL
from voice.preview import GRACE, PROMPTS, SLOT, Trial, listen
from voice.schemas import now_monotonic_ms as clock


def live_test(args):
    """Use the production audio loop without a planner, speaker, logger or input client."""
    from voice.session_log import protected
    args.desktop = args.hands_free = args.live_voice = args.live_captions = True
    args.question, args.ambient_enabled, args.follow_until = Event(), Event(), 0
    args.ambient_enabled.set()
    stop, events = Event(), Queue(maxsize=64)
    thread = Thread(target=listen, args=(args, stop, events), daemon=True)
    print("Recognition backend", getattr(args, "voice_backend", "python"))
    print("Live mic check · No actions or cloud requests. Ctrl+C to exit.")
    thread.start()
    try:
        while thread.is_alive() or not events.empty():
            try:
                kind, *values = events.get(timeout=.2)
            except Empty:
                continue
            if kind == "partial":
                hint = values[0]
                print(f"Preview {hint.revision} · {hint.caption or hint.label}", flush=True)
            elif kind == "turn":
                turn = values[0]
                text = "[hidden]" if protected(turn.text) else turn.text
                print(f"Final · {text} · {clock()-turn.end} ms after speech", flush=True)
                args.follow_until = clock() + 12000
            elif kind == "unclear":
                print("Low confidence. Please repeat.", flush=True)
            elif kind in ("ready", "notice", "offline", "error"):
                print(kind, values[0], flush=True)
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        thread.join(2)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", choices=("whisper", "vosk", "compare"), default="whisper")
    parser.add_argument("--model", help="Whisper model name or local directory")
    parser.add_argument("--vosk-model", type=Path, help="Local directory. Vosk downloads its small English model when omitted.")
    parser.add_argument("--device", type=int, help="PortAudio input index")
    parser.add_argument("--list-devices", action="store_true")
    parser.add_argument("--live", action="store_true", help="Test hands-free voice and previews without desktop control")
    languages.options(parser)
    profile = parser.add_mutually_exclusive_group()
    profile.add_argument("--enroll-voice", action="store_true", help="Record three samples for a local voice profile")
    profile.add_argument("--forget-voice", action="store_true", help="Delete the current Windows voice profile")
    args = parser.parse_args()
    if args.voice_backend == "rust":
        parser.error("For native microphone diagnostics use tools/check_native.py --mic")
    if args.enroll_voice or args.forget_voice:
        from voice.owner import Owner, PROFILE
        if args.forget_voice:
            PROFILE.unlink(missing_ok=True)
            print("Local voice profile removed.")
        else:
            if sys.platform != "win32":
                parser.error("Enrollment requires Windows.")
            try:
                Owner(enroll=True).enroll(args.device)
            except Exception as exc:
                parser.error(f"Enrollment failed ({type(exc).__name__}). Check the optional packages, network and microphone. Try again in a quiet room.")
        return
    languages.configure(args, parser, args.live)
    if args.list_devices:
        import sounddevice
        print(sounddevice.query_devices())
        return
    if args.live:
        if args.engine != "whisper":
            parser.error("Use --voice-backend with --live. The --engine comparison is a separate lab.")
        return live_test(args)
    args.engines = ("vosk", "whisper") if args.engine == "compare" else (args.engine,)

    import tkinter as tk
    root = tk.Tk()
    root.title("GLIDE   /   Voice lab")
    root.configure(bg="#101923", padx=26, pady=20)

    def label(text="", size=12, color="#ccd8e3"):
        widget = tk.Label(root, text=text, font=("Segoe UI", size), fg=color,
                          bg="#101923", anchor="w", justify="left", wraplength=660)
        widget.pack(fill="x", pady=4)
        return widget

    label("GLIDE     /     VOICE PREVIEW     •     NO DESKTOP ACTIONS", 13, "#6ae9bd")
    status = label("Loading models… First launch may download selected models.")
    meter = label()
    prompt = label("Waiting for microphone", 19, "#ffd88a")
    outputs = {name: label(name.upper() + "   /   —", 13) for name in args.engines}
    label("   ·   ".join(COMMANDS), 11, "#93acc0")
    summary = label()
    label("T    Guided trial       /       Q or Esc    Close microphone and exit", 11)
    root.minsize(710, 400)

    process = psutil.Process()
    process.cpu_percent()
    stop = Event()
    events = Queue(maxsize=64)
    worker = Thread(target=listen, args=(args, stop, events), daemon=True)
    microphone = ""
    ready = False
    trial = None
    samples = []
    sampled = 0
    speech = 0.

    def begin(event):
        nonlocal trial
        if ready and trial is None:
            trial = Trial(clock() + 2000, args.engines)
            samples.clear()
            summary.configure(text="Speak once per prompt, then wait for the next one.")

    def finish():
        scores = trial.summary()
        report = dict(engines=scores, input_device=microphone, device_index=args.device,
                      whisper_model=Path(args.model).name if "whisper" in args.engines else None,
                      vosk_model=(args.vosk_model.name if args.vosk_model else DEFAULT_MODEL)
                      if "vosk" in args.engines else None,
                      mean_process_cpu_pct=round(mean(x for x, _ in samples), 1) if samples else None,
                      peak_sampled_rss_mb=max((y for _, y in samples), default=None))
        # Keep terminal output shareable. Full per-prompt timing is in the file.
        compact = {name: {k: v for k, v in score.items() if k not in
                          ("diagnostics", "rejected", "accepted_by_prompt")}
                   for name, score in scores.items()}
        print(json.dumps({**report, "engines": compact}), flush=True)
        lines = [f"{name}   {r['correct']}/{len(COMMANDS)} correct    {r['matched_before_filters']} matched before filters\n"
                 f"{r['false_activations']} false activations    "
                 f"median {r['median_latency_ms'] if r['median_latency_ms'] is not None else '—'} ms"
                 for name, r in scores.items()]
        try:
            folder = ROOT / "results/voice"
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / f"voice_{time.time_ns()}.json"
            path.write_text(json.dumps(report, indent=2), encoding="utf-8")
            print("Saved", path)
            lines.append(f"Saved in results/voice/{path.name}")
        except OSError as exc:
            lines.append(f"Save failed. See terminal. {exc}")
        summary.configure(text="\n".join(lines))

    def poll():
        nonlocal ready, trial, sampled, speech, microphone
        while True:
            try:
                kind, *data = events.get_nowait()
            except Empty:
                break
            if kind == "ready":
                microphone = data[0]
                ready = True
                status.configure(text=f"Listening   /   {data[0]}")
                prompt.configure(text="Try a command or press T")
            elif kind == "level":
                speech = data[0]
            elif kind == "result":
                name, onset, raw, decision = data
                if trial:
                    trial.record(name, onset, decision)
                verdict = decision.command.upper() or "Ignored • " + decision.reason
                detail = (f"{decision.latency_ms} ms   {decision.evidence}"
                          if decision.inference_ms >= 0 else "")
                outputs[name].configure(text=f"{name.upper()}    {raw[:65]}\n{verdict}    {detail}",
                                        fg="#6ae9bd" if decision.command else "#ffb997")
            elif kind == "notice":
                summary.configure(text=data[0])
            elif kind == "error":
                ready, trial = False, None
                status.configure(text=data[0][:350], fg="#ffaf9a")
                prompt.configure(text="Voice unavailable • close and retry")
                print(data[0], file=sys.stderr)
        now = clock()
        if now - sampled >= 500:
            cpu, rss = process.cpu_percent(), round(process.memory_info().rss / 2**20, 1)
            sampled = now
            if trial and trial.start <= now < trial.end:
                samples.append((cpu, rss))
            meter.configure(text=f"Speech probability {speech:.0%}     CPU {cpu:.1f}%     RAM {rss} MiB")
        if trial:
            if now < trial.start:
                prompt.configure(text="Get ready…")
            elif now < trial.end:
                i = (now - trial.start) // SLOT
                prompt.configure(text=f"{i+1} / {len(PROMPTS)}     {PROMPTS[i]}")
            elif now < trial.end + GRACE:
                prompt.configure(text="Scoring…")
            else:
                finish()
                trial = None
                prompt.configure(text="Trial complete • T to repeat")
        if stop.is_set():
            root.quit()
        else:
            root.after(40, poll)

    root.bind("<Key>", lambda e: begin(e) if e.keysym.lower() == "t" else
              root.quit() if e.keysym.lower() in ("q", "escape") else None)
    root.protocol("WM_DELETE_WINDOW", root.quit)
    worker.start()
    try:
        poll()
        root.mainloop()
    finally:
        stop.set()
        worker.join(timeout=2)
        root.destroy()


if __name__ == "__main__":
    main()
