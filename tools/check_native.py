"""Run local Windows worker checks without a model request or desktop action."""
import argparse
from pathlib import Path
import sys
from time import monotonic

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ai" / "src"))

from glide_native import EXE, Worker, voice_installed


def check_planner():
    worker = Worker("planner")
    try:
        row = {"seq": 1, "op": "open_app", "app": "notepad"}
        chunks = ['{"seq":1,"op":"open_', 'app","app":"notepad"}\n']
        if (worker.call({"chunk":chunks[0]}) != {"rows":[]}
                or worker.call({"chunk":chunks[1]}) != {"rows":[row]}
                or worker.call({"finish":True}) != {"rows":[]}):
            raise RuntimeError("Unexpected planner output")
    finally:
        worker.close()


def check_execution():
    from agent_execution import Execution
    from agent_policy import Plan
    from agent_windows import Outcome
    from agent_workflow import Workflow
    # Exercise the protocol only. No tool is invoked.
    workflow = Workflow((Plan("open", "notepad"), Plan("open", "calculator")))
    task = Execution(workflow, (1, "check"), 0)
    try:
        for step in workflow.steps:
            task.dispatch(step, lambda: True)
            task.result(step, Outcome("simulated", True), lambda: True)
        if task.index != len(workflow.steps) or not task.closed:
            raise RuntimeError("Incomplete execution acknowledgement")
    finally:
        task.close()


def check_agent():
    from agent_autonomy import Agent, End
    from agent_policy import Plan
    from agent_windows import Outcome
    from agent_workflow import Workflow
    from types import SimpleNamespace
    # No runner or provider is allowed to execute during this protocol check.
    workflow = Workflow((Plan("open", "notepad"), Plan("open", "calculator")))
    agent = Agent("Prepare Notepad and Calculator", SimpleNamespace(closed=False), 2, 0, local=workflow)
    try:
        proposal = agent.advance()
        for index in range(2):
            if not isinstance(proposal, Workflow) or proposal.steps != workflow.steps[index:]:
                raise RuntimeError("Agent lost its pending task")
            proposal = agent.advance(Outcome("simulated", True))
        if not isinstance(proposal, End) or not proposal.success or agent.verified != 2:
            raise RuntimeError("Agent did not finish the simulated task")
    finally:
        agent.close()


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
    import numpy as np
    from voice.recognition.glide_native_stt import RustSpeech
    if not voice_installed(model):
        raise RuntimeError("Install the voice pack with python tools/build_native.py --install-voice " + model)
    decoder = RustSpeech(model, vulkan)
    try:
        for turn in range(2):
            decoder.transcribe(np.zeros(8192, dtype="<f4"), 512, turn=turn, final=False)
            decoder.transcribe(np.zeros(16384, dtype="<f4"), 1024, turn=turn)
            decoder.reset()
    finally:
        decoder.close()


def check_mic():
    from voice.audio.glide_native_mic import RustCapture
    mic = RustCapture(start_stream=False)
    try:
        for _ in range(2):
            if not mic.set_software_mute(False) or not mic.start() or mic.pop_frame(4) is None:
                raise RuntimeError("No microphone packet")
            if not mic.set_software_mute(True) or mic.stream_active or mic.pop_frame(0) is not None:
                raise RuntimeError("Capture did not stop cleanly")
    finally:
        mic.stop()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", choices=("cohere","moonshine"), default="cohere")
    parser.add_argument("--vulkan", action="store_true")
    parser.add_argument("--mic", action="store_true", help="Open the default microphone twice and discard samples")
    args = parser.parse_args()
    if not EXE.is_file():
        parser.error("Build the native Windows helper first.")
    tests = [("planner", check_planner), ("execution", check_execution), ("agent", check_agent), ("UIA", check_desktop),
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
