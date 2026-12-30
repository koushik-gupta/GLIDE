"""Exercise the real workflow boundary without acting on the desktop."""
from unittest.mock import Mock

import pytest

import agent_runner
import glide_native
from agent_execution import Execution
from agent_policy import Plan, Refused
from agent_runner import Runner
from agent_workflow import Workflow


def run(runner, step):
    assert runner.submit(step, lambda: True)
    return runner.job.result(timeout=6)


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
