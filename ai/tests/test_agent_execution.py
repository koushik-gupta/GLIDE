"""Exercise the real workflow boundary without acting on the desktop."""
from pathlib import Path
from unittest.mock import Mock
import os

import pytest

import agent_runner
import glide_native
from agent_execution import Execution
from agent_policy import Plan, Refused
from agent_runner import Runner
from agent_windows import Outcome
from agent_workflow import Workflow


@pytest.fixture
def native(monkeypatch):
    binary = Path(os.environ.get("GLIDE_TEST_NATIVE", glide_native.EXE))
    if not binary.is_file():
        pytest.skip("Build the native runtime to exercise the pipe")
    monkeypatch.setattr(glide_native, "EXE", binary)
    runner = Runner()
    runner.desktop = Mock()
    runner.workspace_session = (17, "head")
    runner.retries = 2
    try:
        yield runner
    finally:
        runner.close()


def run(runner, step):
    assert runner.submit(step, lambda: True)
    return runner.job.result(timeout=6)


def test_verified_prefix_then_new_read_then_browser(native, monkeypatch):
    opening = Plan("open", "notepad")
    read = Plan("mcp", "list_apps", "{}")
    replacement = Plan("mcp", "system_status", "{}")
    web = Plan("web", "outline")
    native.browser = Mock()
    native.browser.run.return_value = Outcome("page", True)
    perform = Mock(return_value=Outcome("window", True))
    monkeypatch.setattr(agent_runner, "perform", perform)
    native.mcp.call = Mock(side_effect=[{"names": [], "limited": False}, {"cpu": 0}])
    native.prepare(Workflow((opening, read, web), reviewed=True))
    assert run(native, opening).verified
    assert run(native, read).observation == "empty"
    assert run(native, replacement).verified
    assert run(native, web).verified
    assert native.execution.index == 3 and native.execution.closed
    assert not native.submit(web, lambda: True)
    perform.assert_called_once()
    native.browser.run.assert_called_once()


def test_missing_focus_recovery(native, monkeypatch):
    focus = Plan("focus", "notepad")
    native.prepare(Workflow((focus,)))
    perform = Mock(side_effect=[Outcome("absent", missing_window=True), Outcome("opened", True)])
    monkeypatch.setattr(agent_runner, "perform", perform)
    assert run(native, focus).missing_window
    assert run(native, Plan("open", "notepad")).verified
    assert perform.call_count == 2


def test_uncertain_action_cannot_be_replayed(native, monkeypatch):
    step = Plan("open", "notepad")
    native.prepare(Workflow((step,)))
    perform = Mock(return_value=Outcome("unknown"))
    monkeypatch.setattr(agent_runner, "perform", perform)
    assert not run(native, step).verified
    assert not native.submit(step, lambda: True)
    perform.assert_called_once()


def test_session_revoked_between_steps(native, monkeypatch):
    a, b = Plan("open", "notepad"), Plan("open", "calculator")
    native.prepare(Workflow((a, b)))
    perform = Mock(return_value=Outcome("opened", True))
    monkeypatch.setattr(agent_runner, "perform", perform)
    assert run(native, a).verified
    native.workspace_session = (18, "head")
    with pytest.raises(Refused):
        run(native, b)
    perform.assert_called_once()


def test_bad_ack_never_reaches_executor(monkeypatch):
    worker = Mock()
    worker.call.side_effect = [{"run": "one"}, {"verified": True}]
    monkeypatch.setattr(glide_native, "Worker", lambda mode: worker)
    perform = Mock()
    monkeypatch.setattr(agent_runner, "perform", perform)
    runner = Runner()
    runner.desktop = Mock()
    runner.workspace_session = (2, "head")
    step = Plan("open", "notepad")
    try:
        runner.prepare(Workflow((step,)))
        with pytest.raises(Refused):
            run(runner, step)
        perform.assert_not_called()
        assert "notepad" not in str(worker.call.call_args_list)
        assert runner.execution.closed
    finally:
        runner.close()


def test_stop_before_worker_creation(monkeypatch):
    spawn = Mock()
    monkeypatch.setattr(glide_native, "Worker", spawn)
    step = Plan("open", "notepad")
    task = Execution(Workflow((step,)), (1, "head"), 1)
    with pytest.raises(Refused):
        task.dispatch(step, lambda: False)
    spawn.assert_not_called()


def test_dynamic_menu_tracks_backends_and_binds_arguments(monkeypatch):
    import json
    import agent_dynamic
    from glide_assistant import AssistantError

    runner = Runner()
    runner.mcp.tools = Mock(return_value=[])
    try:
        assert list(runner.interactions()) == []
        runner.desktop = Mock()
        runner.browser = Mock()
        actions = list(runner.interactions())
        assert not any(target == "changes" for _, target, _ in actions)
        assert {tool for tool, _, _ in actions} == {"uia", "web"}
        step = Plan("uia", "guide", "Settings")
        assert step.label == "Highlight control · Settings"
        request = "Show Settings"
        menu = agent_dynamic.capabilities(request, runner, lambda: True)
        selected = next(i for i, (_, _, binding) in enumerate(menu)
                        if binding[:2] == (step.tool, step.target))
        def propose(query):
            monkeypatch.setattr(agent_dynamic, "ask", lambda *a, **kw: json.dumps(
                {"steps": [{"id": selected, "arguments": {"query": query}}]}))
            return agent_dynamic.plan(request, 4, runner)
        flow = propose("Settings")
        assert flow.steps == (step,) and flow.approval
        with pytest.raises(AssistantError):
            propose("unrequested")
        runner.browser = None
        assert all(tool != "web" for tool, _, _ in runner.interactions())
    finally:
        runner.close()


def test_cancel_while_tool_running_discards_late_result(native, monkeypatch):
    from threading import Event
    started, release = Event(), Event()
    def blocked(*args):
        started.set()
        release.wait(5)
        return Outcome("late result", True)
    monkeypatch.setattr(agent_runner, "perform", blocked)
    a, b = Plan("open", "notepad"), Plan("open", "calculator")
    native.prepare(Workflow((a, b)))
    task = native.execution
    assert native.submit(a, lambda: True)
    try:
        assert started.wait(5)
        native.cancel()
    finally:
        release.set()
    with pytest.raises(Refused):
        native.job.result(timeout=5)
    assert task.index == 0 and task.closed
    assert not native.submit(b, lambda: True)
