"""GLIDE's native boundaries, independent of physical devices and API credentials."""
from io import BytesIO
import sys
from time import monotonic
import os
from pathlib import Path
from threading import Condition
from types import SimpleNamespace as NS
from unittest.mock import Mock

import numpy as np
import pytest

import agent_browser
import agent_local
import agent_mcp
import agent_workflow
import glide_native
import glide_assistant as gateway
from agent_policy import Plan, plan
from agent_runner import Runner
from agent_windows import Outcome
from voice.audio import glide_native_mic
from voice.handsfree import addressed


def test_real_capture_path_mute_and_reopen(monkeypatch):
    # Use the same 512-sample binary packet boundaries as the native worker.
    samples = np.linspace(-1, 1, 512, dtype="<f4")
    def spawn(name):
        assert name == "microphone"
        return Mock(stdin=BytesIO(), stdout=BytesIO(samples.tobytes() + b"short"))
    monkeypatch.setattr(glide_native_mic, "spawn", spawn)
    capture = glide_native_mic.RustCapture(start_stream=False)
    try:
        assert capture.start()
        np.testing.assert_array_equal(capture.pop_frame(1).samples, samples)
        old = capture._stream
        old.thread.join(1)
        assert not capture.check_callback_health()[0]
        assert capture.set_software_mute(True)
        assert capture.pop_frame(0) is None and old.proc.stdout.closed
        assert capture.set_software_mute(False) and capture.start()
        assert capture._stream is not old and capture.pop_frame(1).frame_index == 2
    finally:
        capture.stop()


@pytest.mark.parametrize("provider", ["ollama", "lmstudio", "gemini", "openai"])
def test_key_separation(monkeypatch, tmp_path, provider):
    monkeypatch.setattr(gateway, "ROOT", tmp_path)
    monkeypatch.setenv("GLIDE_PROVIDER", provider)
    monkeypatch.setenv("GLIDE_LLM_MODEL", "model:small")
    monkeypatch.setenv("GROQ_API_KEY", "not_forwarded_to_anyone")
    monkeypatch.setenv("OPENAI_API_KEY", "test_openai_credential")
    monkeypatch.setenv("GEMINI_API_KEY", "test_gemini_credential")
    local = provider in ("ollama", "lmstudio")
    factory = Mock()
    monkeypatch.setattr(gateway.http.client, "HTTPConnection" if local else "HTTPSConnection", factory)
    response = factory.return_value.getresponse.return_value
    response.status = 200
    response.read.return_value = b'{"choices":[{"message":{"content":"ok"}}]}'
    assert gateway.ask("question") == "ok"
    _, path, body, headers = factory.return_value.request.call_args.args
    assert path.endswith("/chat/completions")
    assert "not_forwarded" not in str(headers) + body
    if local:
        assert "Authorization" not in headers and factory.call_args.args[0].startswith("127.0.0.1:")
    else:
        assert headers["Authorization"] == f"Bearer test_{provider}_credential"


def test_control_changes_require_current_window(monkeypatch):
    reader = glide_native.ControlWatch.__new__(glide_native.ControlWatch)
    reader.watch = NS(session=1, condition=Condition(), previous=((1, 2), {"Search"}, hash("Home")), sampled_at=monotonic(),
                      latest=((1, 2), {"Help", "Password"}, hash("Home")))
    monkeypatch.setitem(sys.modules, "win32gui", NS(GetWindowText=lambda _: "Home"))
    monkeypatch.setattr(glide_native, "foreground", lambda: (1, 2))
    result = reader.compare(1, (1, 2), lambda: True)
    assert result.verified and "Help" in result.message and "Password" not in result.message
    assert not reader.compare(2, (1, 2), lambda: True).verified
    assert not reader.compare(1, (1, 3), lambda: True).verified


@pytest.mark.parametrize("text", ["Show me where the Settings button is", "Highlight the Settings button",
                                  "Point to the Settings control"])
def test_guide_is_not_a_click(text):
    assert plan(addressed(text)) == Plan("uia", "guide", "settings")


@pytest.fixture
def project_root():
    # The default macOS temp root is under /private, which the policy must reject.
    from tempfile import TemporaryDirectory
    with TemporaryDirectory(dir=Path(__file__).resolve().parent) as directory:
        yield Path(directory)


def test_project_tools_use_real_stdio_and_scope(project_root, monkeypatch):
    monkeypatch.setenv("GLIDE_PROJECT", str(project_root))
    (project_root / "README.md").write_text("Project overview")
    (project_root / "login.py").touch()
    (project_root / "index.ts").touch()
    session = agent_mcp.Session()
    try:
        def call(name):
            return session.call(name, {}, lambda: True)["summary"]
        assert call("project_readme") == "Project overview"
        assert "index.ts" in call("project_files") and "login.py" not in call("project_files")
        with pytest.raises(ValueError):
            agent_mcp.validate("project_readme", {"path": ".."})
        (project_root / "README.md").write_text("Password")
        with pytest.raises(ValueError):
            call("project_readme")
    finally:
        session.close()


def test_draft_history_is_session_scoped(monkeypatch):
    save = Mock(return_value=Outcome("Saved", True))
    monkeypatch.setattr(agent_local, "draft", save)
    runner = Runner()
    try:
        runner.workspace_session = (1, "head")
        for request in ("create a draft saying A", "append B to my draft", "undo last draft edit"):
            step = plan(addressed(request))
            assert not step.automatic
            assert runner.save(step, runner.workspace_session, lambda: True).verified
        assert [c.args[0] for c in save.call_args_list] == ["A", "A\nB", "A"]
        runner.workspace_session = (2, "head")
        assert not runner.save(plan("append C to my draft"), runner.workspace_session, lambda: True).verified
    finally:
        runner.close()


def test_ranked_background_search(monkeypatch):
    from agent_web import make
    step = make("play",{"role":"result","position":7},"Play seventh")
    request = Mock(side_effect=[{"started":True},{"ticket":"once","host":"example.org","destination":"","target":"Lesson"}, {"applied":True},{"ok":True}])
    assert agent_browser.automate(step, lambda: True, request, background=True).verified
    first = request.call_args_list[0]
    assert first.kwargs["background"] and first.kwargs["args"]["position"] == 7


@pytest.mark.parametrize("extra", ["", ',"arg":"unexpected"'])
def test_streamed_app_plan(monkeypatch, extra):
    def ask(*args, publish, **kw):
        raw = '{"seq":1,"op":"open_app","app":"chrome"}\n{"seq":2,"op":"open_app","app":"notepad"' + extra + '}'
        for i in range(1, len(raw), 8):
            publish(raw[:i])
        publish(raw)
        return raw
    binary = Path(os.getenv("GLIDE_TEST_PLANNER", str(glide_native.EXE)))
    if binary.is_file():
        monkeypatch.setattr(glide_native, "EXE", binary)
    else:
        worker = Mock()
        worker.call.return_value = {"rows": []}
        def feed(packet, **kwargs):
            if packet.get("finish"):
                return {"rows":[{"seq":i, "op":"open_app", "app":app}
                                for i, app in enumerate(("chrome", "notepad"), 1)]}
            return {"rows":[]}
        worker.call.side_effect = feed
        monkeypatch.setattr(glide_native, "Worker", lambda *a: worker)
    monkeypatch.setattr(agent_workflow, "ask", ask)
    planner = agent_workflow.NativePlan()
    request = "Prepare Chrome and Notepad"
    if extra:
        with pytest.raises(gateway.AssistantError):
            planner.propose(request, 5)
    else:
        workflow = planner.propose(request, 5)
        assert workflow.approval and [s.target for s in workflow.steps] == ["chrome","notepad"]


def test_tab_requires_confirmation_and_public_unique_title(monkeypatch):
    step = plan(addressed("Switch to the Gmail tab"))
    assert step.target == "switch" and not step.automatic
    monkeypatch.setattr(glide_native, "foreground", lambda: (7, 10))
    d = glide_native.Desktop()
    worker = d.worker = Mock()
    worker.call.side_effect = [{"window": [7, "chrome.exe", "Home"]},
                               {"authorize": "run", "step": 0, "label": "Gmail - Private"}]
    with pytest.raises(glide_native.Refused):
        d.run(step, lambda: True, (7, 10), "run", 0, 3)
    assert worker.call.call_count == 2


def test_reviewed_provider_cannot_change_mid_session(monkeypatch, tmp_path):
    import agent_requests
    monkeypatch.setattr(gateway, "ROOT", tmp_path)
    monkeypatch.setenv("GLIDE_PROVIDER", "groq")
    monkeypatch.setenv("GROQ_API_KEY", "never_forward_this_key")
    factory = Mock()
    monkeypatch.setattr(gateway.http.client, "HTTPSConnection", factory)
    with agent_requests.RequestPool(max_workers=1) as pool:
        pool.provider = "ollama"
        with pytest.raises(gateway.AssistantError, match="Restart"):
            pool.submit(gateway.ask, "hello").result()
    factory.assert_not_called()


def test_muting_drops_native_partial(monkeypatch):
    from voice.recognition import glide_native_stt
    worker = Mock()
    worker.call.side_effect = [{"id":1, "final":False, "text":"old"},
                               {"cleared":True}, {"id":2, "final":True, "text":"new"}]
    monkeypatch.setattr(glide_native_stt, "Worker", lambda *args: worker)
    speech = glide_native_stt.RustSpeech("cohere")
    speech.transcribe(np.zeros(1600), 100, turn="a", final=False)
    speech.reset()
    speech.transcribe(np.zeros(800), 50, turn="a")
    assert worker.call.call_args_list[1].args[0] == {"reset":True}
    assert worker.call.call_args.args[0]["samples"] == 800
