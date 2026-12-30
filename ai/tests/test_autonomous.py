"""Exercise the actual launch boundary without starting Windows devices."""
from types import SimpleNamespace as NS
from unittest.mock import Mock
from threading import Event

import pytest

import glide
import glide_assistant


@pytest.fixture
def host(monkeypatch, tmp_path):
    engine = tmp_path / "test.exe"
    engine.touch()
    args = NS(engine=engine, assistant=True, wake_word=False, voice_only=True,
              mode="head", rust_model="cohere", rust_vulkan=False, autonomous_timeout=30)
    link = NS(stop=Event(), allow_mouse=Event(), read=Mock(return_value=(-1, "")))
    client = Mock(backend_ready=True, paused=True, connected=True)
    control = Mock(mode="head", armed=False, assistant_active=True)
    control.hand.health.return_value = dict(hands_free=True, voice_controls=True, bridge_active=False)
    control.step.return_value = None
    monkeypatch.setattr(glide, "InputClient", Mock(return_value=client))
    monkeypatch.setattr(glide, "UnifiedControl", Mock(return_value=control))
    monkeypatch.setattr(glide, "stop_engine", Mock())
    monkeypatch.setattr(glide, "close_session", Mock())
    monkeypatch.setattr(glide_assistant, "_credentials",
                        lambda _: ("selected_only", glide_assistant.Routing()))
    monkeypatch.setenv("OPENAI_API_KEY", "unrelated")
    monkeypatch.setenv("GLIDE_PRIVATE", "Protected")
    monkeypatch.setitem(glide.sys.modules, "win32api", NS(GetAsyncKeyState=lambda _: 0))
    monkeypatch.setattr(glide.sys, "platform", "win32")
    monkeypatch.setattr(glide, "listen", Mock(side_effect=AssertionError("second recognizer")))
    core = Mock()
    core.poll.side_effect = [None, None, None, 0]
    runtime = Mock()
    runtime.poll.return_value = None
    spawn = Mock(side_effect=[core, runtime])
    monkeypatch.setattr(glide.subprocess, "Popen", spawn)
    return args, link, control, spawn, runtime


@pytest.mark.parametrize("mouse", [True, False])
def test_single_resident_until_disconnect(host, mouse):
    args, link, control, spawn, runtime = host
    if mouse:
        link.allow_mouse.set()
    glide.run(args, link)
    assert spawn.call_count == 2
    core, native = spawn.call_args_list
    assert "--hands-free" in core.args[0]
    assert "OPENAI_API_KEY" not in core.kwargs["env"]
    assert native.args[0][1:] == ["resident", "cohere", "cpu"]
    assert "selected_only" not in str(native.args)
    assert "stdout" not in native.kwargs
    env = native.kwargs["env"]
    assert env["GLIDE_PRIVATE"] == "Protected"
    assert env["GLIDE_PROVIDER_KEY"] == "selected_only"
    assert env["GLIDE_ALLOW_MOUSE"] == str(int(mouse))
    assert env["GLIDE_FAST_MODEL"] == glide_assistant.Routing.fast
    assert "OPENAI_API_KEY" not in env
    runtime.stdin.write.assert_not_called()
    runtime.stdin.close.assert_called_once()
    runtime.wait.assert_called_once()
    control.release.assert_called_once()
    assert control.step.call_count == 3
    glide.listen.assert_not_called()


def test_disarmed_session_never_starts_voice(host):
    args, link, control, spawn, _ = host
    control.assistant_active = False
    glide.run(args, link)
    assert spawn.call_count == 1
    control.release.assert_called_once()


def test_runtime_crash_releases_tracking_and_never_retries(host):
    args, link, control, spawn, runtime = host
    runtime.poll.return_value = 1
    with pytest.raises(RuntimeError, match="Native runtime exited"):
        glide.run(args, link)
    assert spawn.call_count == 2
    control.release.assert_called_once()
    runtime.stdin.close.assert_called_once()
