"""Run local Windows worker checks without a model request or desktop action."""
import argparse
import subprocess
from pathlib import Path
import sys
from time import monotonic

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ai" / "src"))

from glide_native import EXE, Worker, voice_installed


def check_agent():
    subprocess.run([EXE, "check"], check=True, timeout=15)


def check_desktop():
    from glide_native import foreground
    worker = Worker("desktop")
    try:
        hwnd, _ = foreground()
        window = worker.call({"op":"window"}).get("window")
        if not window or window[0] != hwnd:
            raise RuntimeError("Keep a normal application in front and retry")
    finally:
        worker.close()


def check_voice(model, vulkan):
    if not voice_installed(model):
        raise RuntimeError("Install the voice pack with python tools/build_native.py --install-voice " + model)
    subprocess.run([EXE, "check-voice", model, "vulkan" if vulkan else "cpu"], check=True, timeout=120)


def check_mic():
    subprocess.run([EXE, "check-mic"], check=True, timeout=20)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", choices=("cohere","moonshine"), default="cohere")
    parser.add_argument("--vulkan", action="store_true")
    parser.add_argument("--mic", action="store_true", help="Open the default microphone twice and discard samples")
    args = parser.parse_args()
    if not EXE.is_file():
        parser.error("Build the native Windows helper first.")
    tests = [("agent", check_agent), ("UIA", check_desktop),
             ("voice pack", lambda: check_voice(args.model, args.vulkan))]
    if args.mic:
        tests.append(("microphone and mute", check_mic))
    failures = 0
    for label, test in tests:
        start = monotonic()
        try:
            test()
            print(f"PASS {label} ({monotonic()-start:.2f}s)")
        except Exception as exc:
            print(f"FAIL {label} ({type(exc).__name__})", str(exc) if isinstance(exc, RuntimeError) else "")
            failures += 1
    return int(bool(failures))


if __name__ == "__main__":
    sys.exit(main())
