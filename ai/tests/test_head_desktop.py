"""Exercise the desktop boundary without touching an OS cursor."""
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import head_desktop
from head import desktop
from head.pose import Pose
from input_client import CursorInfo


@pytest.fixture
def session(monkeypatch):
    client = Mock(spec=["query_displays", "query_cursor", "query_health", "paused", "resume", "pause", "move"])
    client.query_health.return_value = dict(backend_ready=True, bridge_active=True,
                                            bridge_center=False, bridge_epoch=5)
    client.query_cursor.return_value = CursorInfo(x=.25, y=.4, fresh=True, ok=True)
    client.paused = False
    client.move.return_value = True
    clock = [0.]
    monkeypatch.setattr(desktop, "time", SimpleNamespace(perf_counter=lambda: clock[0]))
    bridge = desktop.DesktopBridge(client)

    def tick(x=300., *, delay=0., lost=False, center=False):
        clock[0] += 1 / 15
        pose = Pose(clock[0] - delay, 0., 0., 0., .8, .5, .5, x, 200., 100.)
        bridge.step(None if lost else pose, center=center)

    return bridge, client, tick


def test_resume_loss_and_center(session):
    bridge, client, tick = session
    for _ in range(10):
        tick()
    assert bridge.status == "tracking"
    assert bridge.pointer.xy == (.25, .4)
    client.move.assert_not_called()
    tick(308.)
    assert client.move.call_args.args[0] > .25
    assert client.move.call_args.kwargs["source"] == "bridge-5"
    assert client.move.call_args.kwargs["wait"]
    tick(lost=True)
    tick(delay=.2)
    tick(310.)
    assert client.move.call_count == 1
    tick(center=True)
    assert client.move.call_args.args == (.5, .5)
    for _ in range(10):
        tick(310.)
    assert client.move.call_count == 2


def test_pause_and_resume_at_mouse(session):
    bridge, client, tick = session
    tick()
    info = client.query_health.return_value
    info.update(bridge_active=False, bridge_epoch=8)
    tick(center=True)
    client.pause.assert_called_once()
    client.paused = True
    client.query_cursor.return_value.x = .8
    info.update(bridge_active=True, bridge_epoch=13)
    tick()
    client.resume.assert_called_once()
    assert bridge.pointer.xy == (.8, .4)
    client.move.assert_not_called()


@pytest.mark.parametrize("fault", [dict(ok=False), dict(fresh=False), dict(x=float("nan")),
                                   dict(y=1.01), dict(display_id="other"), dict(physical_button_down=True)])
def test_unsafe_readback(session, fault):
    _, client, tick = session
    client.query_cursor.return_value = replace(client.query_cursor.return_value, **fault)
    with pytest.raises(RuntimeError):
        tick(center=True)
    client.move.assert_not_called()


def test_missing_gate_or_failed_move_aborts(session):
    _, client, tick = session
    client.move.return_value = False
    with pytest.raises(RuntimeError, match="rejected"):
        tick(center=True)
    client.query_health.return_value = {"backend_ready": True}
    with pytest.raises(RuntimeError, match="safety"):
        tick()
    assert client.move.call_count == 1


def test_override_racing_center_does_not_retry(session):
    bridge, client, tick = session
    active = client.query_health.return_value
    client.query_health.side_effect = [active, dict(active, bridge_epoch=8, bridge_active=False)]
    client.move.return_value = False
    tick(center=True)
    assert bridge.status == "paused"
    client.move.assert_called_once()


def test_disabled_without_opt_in(monkeypatch):
    monkeypatch.setattr(head_desktop, "sys", SimpleNamespace(platform="win32"))
    with pytest.raises(RuntimeError, match="enable-cursor"):
        head_desktop.run(SimpleNamespace(enable_cursor=False))


@pytest.mark.parametrize("x,y", [(-1280, 0), (1920, 0), (0, -720), (0, 1080)])
def test_secondary_resume_cross_and_center(session, x, y):
    from input_client import DisplayGeometry
    bridge, client, tick = session
    client.query_health.return_value.update(bridge_virtual=True)
    client.query_displays.return_value = [
        DisplayGeometry(width=1920, height=1080),
        DisplayGeometry("other", x, y, 1280, 720, 1.5, False)]
    client.query_cursor.return_value = CursorInfo(display_id="other", x=.25, y=.4, fresh=True, ok=True)
    for _ in range(7):
        tick()
    layout = bridge.layout
    assert bridge.sent == pytest.approx(((x-min(0,x)+.25*1279)/layout.w,
                                         (y-min(0,y)+.4*719)/layout.h))
    client.move.assert_not_called()
    for monitor in ("primary", "other"):
        target = layout.position(monitor, .5, .5)
        assert bridge._move(target)
        assert client.move.call_args.kwargs["display_id"] == "virtual"
        assert client.move.call_args.args == pytest.approx(target)
    tick(center=True)
    assert bridge.sent == pytest.approx(layout.position("other", .5, .5))
    tick(315.)
    assert bridge.status == "tracking"
    assert client.move.call_count == 3
    _, projected = layout.project((0 if x < 0 else 1, 0 if y < 0 else 1))
    assert layout.project(projected)[1] == pytest.approx(projected)
    assert projected != (0 if x < 0 else 1, 0 if y < 0 else 1)


@pytest.mark.parametrize("sign", [-1, 1])
def test_bridge_reduces_gain_beyond_seam_and_returns_without_recenter(session, sign):
    from input_client import DisplayGeometry
    bridge, client, tick = session
    client.query_health.return_value.update(bridge_virtual=True)
    client.query_displays.return_value = [
        DisplayGeometry(width=1920, height=1080),
        DisplayGeometry("other", 1920*sign, 0, 1920, 1080, 1., False)]
    client.query_cursor.return_value.x = .5
    for _ in range(10):
        tick()
    base = bridge.sent[0]
    for dx, low, high in [(6, .09, .16), (32, .48, .55), (56, .74, .76), (0, -.02, .02)]:
        for _ in range(25):
            tick(300+sign*dx)
        assert low <= sign*(bridge.sent[0]-base) <= high
        assert bridge.status == "tracking"
    assert client.query_cursor.call_count == 1
