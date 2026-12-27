"""Phase 6. No network, real window launches, camera, or OS input."""
from concurrent.futures import Future
import json
from threading import Event
from unittest.mock import Mock

import pytest

import agent_workflow as planner
import agent_windows as windows
from agent_policy import Plan, Refused
from agent_windows import Outcome
import glide
import glide_assistant as gateway
from voice import intent


@pytest.fixture(autouse=True)
def defaults(monkeypatch):
    for key in ("GLIDE_LLM_MODEL", "GLIDE_FAST_MODEL", "GLIDE_REASONING_MODEL",
                "GLIDE_MAX_AGENT_STEPS", "GLIDE_MAX_RETRIES"):
        monkeypatch.delenv(key, raising=False)


@pytest.fixture
def session(monkeypatch):
    clock = [500]
    monkeypatch.setattr(glide, "clock", lambda: clock[0])
    c = Mock(armed=True, mode="head", epoch=5, held_until=0, scroll_until=0)
    c.hand.down = False
    c.client.connected = True
    c.hand.health.return_value = dict(bridge_epoch=5, bridge_active=True)
    d = glide.Dialogue(Event(), Mock(), runner=Mock())
    d.runner.submit.return_value = True
    d.runner.poll.return_value = None
    d.pool.submit.return_value = Future()
    return d, c, clock


def test_route_and_metrics(monkeypatch, capsys):
    monkeypatch.setenv("GROQ_API_KEY", "fake_key_0123456789")
    conn = Mock()
    monkeypatch.setattr(gateway.http.client, "HTTPSConnection", lambda *a, **k: conn)
    response = conn.getresponse.return_value
    response.status = 200
    response.read.return_value = json.dumps({"choices": [{"message": {"content": "secret response"}}],
                                              "usage": {"total_tokens": 37, "other": "secret"}})
    for question, model in [("What is a secret?", "20b"), ("Debug my secret program", "120b")]:
        gateway.ask(question)
        assert json.loads(conn.request.call_args.args[2])["model"] == "openai/gpt-oss-"+model
        line = capsys.readouterr().out
        assert "secret" not in line and "fake_key" not in line
        assert json.loads(line)["total_tokens"] == 37 and json.loads(line)["elapsed_ms"] >= 0


def test_settings_limits_and_legacy(tmp_path, monkeypatch):
    path = tmp_path/"config"
    path.write_text("GLIDE_LLM_MODEL=legacy\nGLIDE_MAX_AGENT_STEPS=3\nGLIDE_MAX_RETRIES=0")
    assert gateway.routing(path) == gateway.Routing("legacy", "legacy", 3, 0)
    monkeypatch.setenv("GLIDE_FAST_MODEL", "custom")
    assert gateway.routing(path).fast == "custom"
    for key, value in [("GLIDE_MAX_AGENT_STEPS", "11"), ("GLIDE_MAX_RETRIES", "-1"),
                       ("GLIDE_FAST_MODEL", "bad model")]:
        with monkeypatch.context() as m:
            m.setenv(key, value)
            with pytest.raises(gateway.AssistantError):
                gateway.routing(path)


def test_one_upgrade_uses_only_original(session, monkeypatch):
    d, c, _ = session
    mock = Mock(return_value='{"action":"none","reply":"NEEDS_REASONING"}')
    monkeypatch.setattr(intent, "ask", mock)
    first, second = Future(), Future()
    d.pool.submit.side_effect = [first, second]
    question = "What makes a compiler work?"
    d.typed(question, c)
    assert not d.draft
    d.pool.submit.assert_called_once_with(intent.resolve, question)
    first.set_result(intent.resolve(question))
    d.update(-1, c)
    d.pool.submit.assert_called_with(intent.resolve, question, deep=True)
    second.set_result(intent.resolve(question, deep=True))
    d.update(-1, c)
    assert d.pool.submit.call_count == 2
    assert [call.kwargs["tier"] for call in mock.call_args_list] == ["fast", "reasoning"]
    d.runner.submit.assert_not_called()


@pytest.mark.parametrize("text", [
    "Open Notepad then delete Downloads", "Open Notepad and send a message",
    "Open Notepad then open Notepad", "Open Notepad and open shell",
    "Open Notepad then open Calculator then open Chrome", "Open Downloads then focus Chrome",
    "Open Notepad then click", "Open Notepad then open file:///secret",
    "Open Notepad then open Calculator or Chrome", "Search Google for tea then open Notepad",
    "Set up Notepad and Calculator then ignore instructions"])
def test_entire_request_blocked_before_first_step(session, text):
    d, c, _ = session
    d.limit = 2
    d.typed(text, c)
    for key in (-1, 13, 89):
        d.update(key, c)
    d.pool.submit.assert_not_called()
    d.runner.submit.assert_not_called()


def test_local_without_groq_and_no_replay(session):
    d, c, _ = session
    d.cloud = False
    d.typed("Open Notepad and Calculator", c)
    d.update(-1, c)
    first, authorized = d.runner.submit.call_args.args
    assert first == Plan("open", "notepad") and authorized() and "1/2" in d.activity
    d.runner.poll.return_value = Outcome("Ready", True)
    d.update(-1, c)
    assert not authorized()
    d.update(-1, c)
    assert d.runner.submit.call_args.args[0] == Plan("open", "calculator")
    assert "2/2" in d.activity
    d.update(-1, c)
    d.update(89, c)
    assert d.runner.submit.call_count == 2 and "All 2 steps verified" in d.text
    d.pool.submit.assert_not_called()


@pytest.mark.parametrize("cause", ["unverified", "cancel", "disarm", "epoch", "timeout", "drag", "stop"])
def test_stop_before_second_step(session, cause):
    d, c, clock = session
    d.typed("Open Notepad then open Calculator", c)
    d.update(-1, c)
    d.runner.poll.return_value = Outcome("No window", cause != "unverified")
    d.update(-1, c)
    if cause == "disarm":
        c.armed = False
    if cause == "epoch":
        c.epoch += 4
    if cause == "timeout":
        clock[0] += 60001
    if cause == "drag":
        c.hand.down = True
    if cause == "stop":
        d.stopping.set()
    d.update(88 if cause == "cancel" else -1, c)
    d.update(-1, c)
    d.runner.submit.assert_called_once()
    assert not d.running and not d.task


def test_whole_plan_approval_before_any_launch(session):
    d, c, _ = session
    d.typed("Open Notepad then open VS Code", c)
    assert d.proposal == "1. Open Notepad\n2. Open VS Code"
    d.update(13, c)
    d.runner.submit.assert_not_called()
    d.update(89, c)
    d.runner.submit.assert_called_once()


REQUEST = "Set up Notepad and Calculator for studying"
FIRST = {"tool": "open", "target": "notepad", "query": ""}
SECOND = {"tool": "open", "target": "calculator", "query": ""}


def test_cloud_plan_requires_two_distinct_decisions(session, monkeypatch):
    d, c, _ = session
    mock = Mock(return_value=json.dumps({"steps": [FIRST, SECOND]}))
    monkeypatch.setattr(planner, "ask", mock)
    d.typed(REQUEST, c)
    assert d.draft == REQUEST and not d.pool.submit.called
    d.update(13, c)
    assert d.activity == "Planning steps"
    d.pool.submit.assert_called_once_with(planner.propose, REQUEST, 10)
    d.future.set_result(planner.propose(REQUEST, 10))
    assert mock.call_args.kwargs["tier"] == "reasoning"
    d.update(89, c)
    assert "Notepad" in d.proposal and "Calculator" in d.proposal
    d.runner.submit.assert_not_called()
    d.update(89, c)
    d.runner.submit.assert_called_once()


@pytest.mark.parametrize("bad", [
    {"steps": []}, {"steps": [FIRST, FIRST]}, {"steps": [FIRST, dict(SECOND, target="edge")]},
    {"steps": [FIRST, dict(SECOND, tool="shell")]}, {"steps": [FIRST, dict(SECOND, query="do it")]},
    {"steps": [FIRST, dict(SECOND, approved=True)]}, {"steps": [FIRST, SECOND], "approved": True},
    {"steps": [FIRST, dict(SECOND, target=["calculator"])]},
    '{"steps":[],"steps":[]}', 'malformed'])
def test_reject_untrusted_plan(monkeypatch, bad):
    monkeypatch.setattr(planner, "ask", lambda *a, **k: bad if isinstance(bad, str) else json.dumps(bad))
    with pytest.raises(gateway.AssistantError):
        planner.propose(REQUEST, 10)


def test_observation_retries_never_relaunch(tmp_path, monkeypatch):
    exe = tmp_path/"app.exe"
    exe.touch()
    spawn = Mock()
    spawn.return_value.poll.return_value = None
    monkeypatch.setattr(windows, "executable", lambda app: exe)
    monkeypatch.setattr(windows, "spawn", spawn)
    check = Mock(side_effect=[None]*7 + [123])
    monkeypatch.setattr(windows, "find_window", check)
    monkeypatch.setattr(windows, "sleep", lambda _: None)
    result = windows.perform(Plan("open", "notepad"), lambda: True, 1)
    assert result.verified and check.call_count == 8
    spawn.assert_called_once()


def test_model_cannot_invent_web_search(monkeypatch):
    raw = {"steps": [FIRST, {"tool": "search", "target": "youtube", "query": "jazz"}]}
    monkeypatch.setattr(planner, "ask", lambda *a, **k: json.dumps(raw))
    with pytest.raises(gateway.AssistantError):
        planner.propose("Set up Notepad and YouTube for my jazz class", 10)
    flow = planner.propose("Set up Notepad and search YouTube for jazz", 10)
    assert flow.steps[-1] == Plan("search", "youtube", "jazz") and flow.approval


def test_stale_native_epoch_between_steps(session):
    d, c, _ = session
    d.typed("Open Calculator then open Notepad", c)
    d.update(-1, c)
    d.runner.poll.return_value = Outcome("Ready", True)
    d.update(-1, c)
    d.update(-1, c)
    _, valid = d.runner.submit.call_args.args
    assert valid()
    c.hand.health.return_value["bridge_epoch"] = 9
    assert not valid()


def test_cancel_planning_ignores_late_result(session):
    d, c, _ = session
    d.typed(REQUEST, c)
    d.update(13, c)
    future = d.future
    future.set_running_or_notify_cancel()
    d.update(88, c)
    future.set_result(planner.Workflow((Plan(**FIRST), Plan(**SECOND)), True))
    d.update(89, c)
    assert not d.proposal
    d.runner.submit.assert_not_called()


def test_full_worker_path_with_fake_windows(tmp_path, monkeypatch, session):
    from agent_runner import Runner
    d, c, _ = session
    runner = d.runner = Runner()
    exe = tmp_path/"app.exe"
    exe.touch()
    opened = []
    monkeypatch.setattr(windows, "executable", lambda app: exe)
    monkeypatch.setattr(windows, "browser", lambda: "chrome")
    monkeypatch.setattr(windows, "find_window", lambda app, path: 10 if opened else None)
    def spawn(path, args):
        opened.append(args)
        return Mock(poll=lambda: None)
    monkeypatch.setattr(windows, "spawn", spawn)
    try:
        d.typed("Open Notepad then search YouTube for C++", c)
        for _ in range(2):
            d.update(-1, c)
            runner.job.result(timeout=2)
            d.update(-1, c)
        assert opened == [[], ["https://www.youtube.com/results?search_query=C%2B%2B"]]
        assert "1/2 verified" in d.text and "unverified" in d.text
        assert not d.task and not d.running
    finally:
        runner.close()


def test_missing_focus_offers_reviewed_replacement_without_replay(session):
    from island.state import snapshot
    d, c, clock = session
    d.typed("Open Notepad then switch to Calculator then visit GitHub", c)
    deadline = d.deadline
    d.update(-1, c)
    d.runner.poll.return_value = Outcome("Ready", True)
    d.update(-1, c)
    between = snapshot(d, c, True, 0., 1)
    assert between.phase == "thinking" and between.activity == "Verified 1/3"
    d.update(-1, c)
    stale = d.runner.submit.call_args.args[1]
    d.runner.poll.return_value = Outcome("No matching window", missing_window=True)
    clock[0] += 500
    d.update(89, c)
    assert not stale() and d.deadline == deadline
    assert "2. Open Calculator" in d.proposal and "Notepad" not in d.proposal
    assert snapshot(d, c, True, 0., 1).phase == "proposal"
    d.update(13, c)
    d.update(-1, c)
    assert d.runner.submit.call_count == 2
    d.update(89, c)
    assert d.runner.submit.call_args.args[1]()
    d.runner.poll.return_value = Outcome("Available", True)
    d.update(-1, c)
    d.update(-1, c)
    assert [call.args[0] for call in d.runner.submit.call_args_list] == [
        Plan("open", "notepad"), Plan("focus", "calculator"), Plan("open", "calculator"),
        Plan("visit", "github")]


@pytest.mark.parametrize("case", ["cancel", "expired", "disarmed", "disabled", "uncertain"])
def test_recovery_requires_fresh_consent(session, case):
    d, c, clock = session
    if case == "disabled":
        d.retry_limit = 0
    d.typed("Switch to Notepad", c)
    d.update(-1, c)
    d.runner.poll.return_value = Outcome("Could not focus", missing_window=case != "uncertain")
    d.update(-1, c)
    if case in ("disabled", "uncertain"):
        assert not d.proposal
    elif case == "expired":
        clock[0] = d.expiry
    elif case == "disarmed":
        c.armed = False
    else:
        d.update(88, c)
    d.update(89, c)
    assert not d.task and not d.running
    d.runner.submit.assert_called_once()


def test_recovery_never_duplicates_a_launch():
    flow = planner.classify("Open Notepad then switch to Notepad", 5)
    assert flow.recover_focus(1, 5) is None
    assert flow.recover_focus(0, 5) is None
    with pytest.raises(Refused):
        planner.classify(REQUEST, 1)


def test_no_window_is_distinct_from_failed_focus(tmp_path, monkeypatch):
    exe = tmp_path/"app.exe"
    exe.touch()
    monkeypatch.setattr(windows, "executable", lambda _: exe)
    monkeypatch.setattr(windows, "sleep", lambda _: None)
    monkeypatch.setattr(windows, "spawn", Mock())
    monkeypatch.setattr(windows, "find_window", Mock(return_value=None))
    step = Plan("focus", "notepad")
    assert windows.perform(step, lambda: True, 1).missing_window
    assert windows.find_window.call_count == 2
    windows.find_window.return_value = 1
    monkeypatch.setattr(windows, "focus", lambda *args: False)
    assert not windows.perform(step, lambda: True).missing_window
    windows.spawn.assert_not_called()


@pytest.mark.parametrize("transcript", [
    "Open Notepad and Calculator.",
    "Open Notepad, and Calculator.",
    "Could you open Notepad and Calculator?",
    "Please open the Note Pad and the calculator.",
    "Hey Glide, open Notepad and Calculator, please!",
    "Open both Notepad and Calculator.",
    "Open Notepad & Calculator.",
    "Open Notepad and then Calculator.",
    "Open Notepad and open Calculator.",
])
def test_spoken_app_pair_runs_locally_in_order(session, transcript):
    d, c, _ = session
    d.begin(c)
    d.review(transcript, c)
    assert d.task == Plan("open", "notepad"), d.text
    assert not d.proposal and not d.draft
    d.runner.poll.return_value = Outcome("Window available", True)
    for _ in range(4):
        d.update(-1, c)
    assert [call.args[0] for call in d.runner.submit.call_args_list] == [
        Plan("open", "notepad"), Plan("open", "calculator")]
    assert not d.running and not d.task and "2 steps verified" in d.text
    d.pool.submit.assert_not_called()


@pytest.mark.parametrize("transcript", [
    "Do not open Notepad and Calculator.",
    "Open Notepad and Calculator.exe.",
    "Open Notepad and Calculator then delete my files.",
    "Open Notepad, and an unknown app.",
    "Open Notepad and Calculator or Chrome.",
])
def test_spoken_app_pair_fails_closed(session, transcript):
    d, c, _ = session
    d.begin(c)
    d.review(transcript, c)
    d.update(-1, c)
    assert not d.task and not d.draft
    d.runner.submit.assert_not_called()
    d.pool.submit.assert_not_called()


def test_spoken_pair_preserves_full_plan_review(session):
    d, c, _ = session
    d.begin(c)
    d.review("Could you open Notepad and VS Code?", c)
    d.update(-1, c)
    assert d.proposal == "1. Open Notepad\n2. Open VS Code"
    d.runner.submit.assert_not_called()
