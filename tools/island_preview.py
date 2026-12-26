"""Interactive island demo with synthetic activity and no device or network access."""
import argparse
from dataclasses import replace
from math import sin
from pathlib import Path
import sys
from time import monotonic

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ai" / "src"))

from island.app import launch
from island.state import View


def demo(link):
    link.view = View("idle", ready=True, assistant=True, status="tracking")
    since = monotonic()
    question = ""
    while not link.stop.wait(.05):
        now = monotonic()
        age = now - since
        v = link.view
        key, text = link.read()
        phase, detail = v.phase, v.detail
        if key == 88:
            phase, detail = "idle", ""
        elif key == 67:
            v = replace(v, message="Centered · demo", event=v.event+1)
        elif phase in ("idle", "reply"):
            if text:
                phase, detail = "review", text
            elif key == 65:
                phase, detail = "listening", "Simulating a voice request"
            elif age > 6:
                v = replace(v, mode="hand" if v.mode == "head" else "head")
                since = now
        elif phase == "listening" and age > 2.6:
            phase, detail = "review", "Could you switch to hand mode?"
        elif phase == "review" and key == 13:
            question = detail.lower()
            phase, detail = "thinking", ""
        elif phase == "thinking" and age > 1.6:
            if "hand mode" in question or "head mode" in question:
                phase, detail = "proposal", "hand mode" if "hand mode" in question else "head mode"
            else:
                phase = "speaking"
                detail = ("This is a simulated reply. Your message stayed on this device. "
                          "Try asking for hand mode to see an action review.")
        elif phase == "speaking" and age > 3:
            phase = "reply"
        elif phase == "proposal" and key == 89:
            v = replace(v, mode=detail.split()[0])
            phase, detail = "reply", "Preview complete. No desktop input was sent."
        elif phase in ("review", "proposal") and now*1000 >= v.expiry:
            phase, detail = "idle", ""
        if phase != v.phase:
            since = now
            v = replace(v, expiry=int(now*1000)+(30000 if phase == "review" else 10000))
        level = .55+.45*sin(now*11) if phase in ("listening", "speaking") else 0.
        link.view = replace(v, phase=phase, detail=detail, level=level)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    lens = parser.add_mutually_exclusive_group()
    lens.add_argument("--lens-demo", action="store_true", help="Move the lens over a local test pattern")
    lens.add_argument("--liquid", action="store_true",
                      help="Refract pixels behind the panel locally. Excludes GLIDE from screen recordings.")
    args = parser.parse_args()
    sys.exit(launch(demo, preview=True, liquid=args.liquid, lens_demo=args.lens_demo))
