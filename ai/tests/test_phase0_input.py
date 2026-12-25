"""Click safety regressions. No camera, desktop injection or OS socket required."""
from unittest.mock import Mock

import pytest

from gaze_mouse import HandController
from gestures import PinchFSM
from main_hybrid import IpcMouseAdapter
from synth import make_hand_landmarks


@pytest.mark.parametrize("fps", [15, 30, 60])
def test_stationary_middle_pinch_reclaims_hand_and_releases_once(fps):
    hand = HandController()
    events = []
    for i in range(2 * fps):
        closed = fps <= i < fps + fps // 2
        points = make_hand_landmarks((320, 240), d_middle_palm=.19 if closed else .8)
        result = hand.step(points, i / fps)
        if i == fps - 1:
            assert result.mode == "GAZE"
        if closed:
            assert result.mode == "HAND" and result.inhibit_gaze
        assert not (result.left_down_edge or result.left_up_edge)
        if result.right_down_edge:
            events.append("down")
        if result.right_up_edge:
            events.append("up")
    assert events == ["down", "up"]
    assert hand.active_button is None


def test_ambiguous_middle_cannot_contribute_to_right_hold():
    fsm = PinchFSM()
    fsm.update(0, .8, .8, True)
    assert fsm.update(.03, .5, .18, True) is None
    assert fsm.update(.09, .5, .18, True) is None
    assert fsm.update(.14, .95, .18, True) is None
    assert fsm.update(.24, .95, .18, True) == "right_down"


def test_finger_switch_needs_its_own_confirmation():
    fsm = PinchFSM()
    fsm.update(0, .8, .8, True)
    assert fsm.update(.02, .8, .18, True) is None
    assert fsm.update(.08, .2, .8, True) is None
    assert fsm.update(.12, .2, .8, True) is None
    assert fsm.update(.18, .2, .8, True) == "left_down"


def test_release_frame_rearms_fast_second_right_click():
    fsm = PinchFSM()
    sequence = [(0, .8), (.05, .1), (.15, .1), (.2, .8), (.28, .8),
                (.32, .1), (.42, .1), (.5, .8), (.58, .8)]
    assert [event for t, d in sequence if (event := fsm.update(t, .8, d, True))] == [
        "right_down", "right_up", "right_down", "right_up"
    ]


def test_missing_open_and_blocked_pose_never_accumulate_pending_clicks():
    fsm = PinchFSM()
    for i in range(1000):
        assert fsm.update(i / 30, .8, .15, True) is None
    assert fsm.update(34, .8, .8, True) is None
    assert fsm.update(34.05, .8, .15, False) is None
    assert fsm.update(34.15, .8, .15, True) is None


@pytest.mark.parametrize("side", ["left", "right"])
@pytest.mark.parametrize("outcome", ["missing", "rejected", "accepted"])
def test_press_requires_acknowledged_position(side, outcome):
    client = Mock(displays=[], connected=False)
    mouse = IpcMouseAdapter(ipc_client=client)
    if outcome != "missing":
        mouse._resolve_display_and_normalized = Mock(return_value=("primary", .3, .4, 30, 40))
        client.move.return_value = outcome == "accepted"
    pos = mouse.press_at(side, 30, 40)
    if outcome != "missing":
        client.move.assert_called_once_with(.3, .4, display_id="primary", wait=True)
    assert mouse.last_button_ok is (outcome == "accepted")
    if outcome == "accepted":
        assert pos == (30, 40)
        client.set_button.assert_called_once_with(mouse._map_button(side), True, wait=True)
    else:
        client.set_button.assert_not_called()


def test_simultaneous_closure_never_fires_either_button():
    fsm = PinchFSM()
    fsm.update(0, .8, .8, True)
    for tick in range(1, 10):
        assert fsm.update(tick / 30, .15, .14, True) is None


def test_nonfinite_position_cannot_trigger_a_click():
    client = Mock(displays=[], connected=False)
    mouse = IpcMouseAdapter(ipc_client=client)
    mouse.press_at("right", float("nan"), 40)
    assert not mouse.last_button_ok
    client.move.assert_not_called()
    client.set_button.assert_not_called()
