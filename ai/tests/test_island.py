"""Exercise production widgets without a display, camera, cloud or native host."""
from dataclasses import replace
import os
from threading import Event
from unittest.mock import Mock

import pytest

from glide import Dialogue
from island.state import Link, View, snapshot


@pytest.fixture(scope="module")
def app():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


@pytest.fixture
def panel(app):
    from island.window import Island
    link = Link()
    link.view = View("idle", status="tracking", ready=True, assistant=True)
    w = Island(link)
    w.show()
    w.timer.stop()
    app.processEvents()
    yield w
    w.close()
    app.processEvents()


def test_typed_request_requires_separate_review():
    pool = Mock()
    pool.submit.return_value.done.return_value = False
    d = Dialogue(Event(), pool)
    c = Mock(armed=False, held_until=0, scroll_until=0, mode="head", message="Ready")
    c.hand.down = False
    d.typed("   How do I drag?  ", c)
    d.update(0, c)
    view = snapshot(d, c, True, .8, 2)
    assert (view.phase, view.detail, view.level, view.status) == ("review", "How do I drag?", .8, "paused")
    pool.submit.assert_not_called()
    d.update(13, c)
    assert snapshot(d, c, True, 0, 3).phase == "thinking"
    pool.submit.assert_called_once()
    d.update(88, c)
    pool.submit.return_value.cancel.assert_called_once()
    c.hand.down = True
    d.typed("busy", c)
    assert not d.draft
    c.hand.down = False
    d.begin(c)
    assert snapshot(d, c, True, .4, 4).phase == "listening"
    d.typed("collision", c)
    assert not d.draft


def test_stale_and_duplicate_approvals(monkeypatch):
    link = Link()
    link.view = View("proposal", "hand mode", expiry=321)
    before = link.view.identity
    assert link.post(89, shown=before)
    link.view = replace(link.view, expiry=322)
    assert not link.post(89, shown=before)
    assert link.read() == (-1, "")
    assert link.post(89, shown=link.view.identity)
    monkeypatch.setattr("island.state.monotonic", lambda: 1e12)
    assert link.read() == (-1, "")
    link.stop.set()
    assert not link.post(89, shown=link.view.identity)


def test_typing_is_not_a_shortcut(panel):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    edit = panel.edit
    QTest.mouseClick(edit, Qt.LeftButton)
    QTest.keyClicks(edit, "QAXYC and question")
    assert panel.link.read() == (-1, "")
    assert not panel.link.stop.is_set()
    QTest.keyClick(edit, Qt.Key_Return)
    assert panel.link.read() == (0, "QAXYC and question")
    assert panel.link.read() == (-1, "")
    panel.link.view = replace(panel.view, phase="review", detail="QAXYC and question")
    panel.tick()
    assert panel.readout.toPlainText() == "QAXYC and question"
    QTest.keyClick(panel, Qt.Key_Return)
    assert panel.link.read() == (13, "")


def test_collapse_reopen_keyboard_and_history(panel):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    panel.toggle()
    panel.anim.setCurrentTime(220)
    assert panel.collapsed and not panel.body.isVisible()
    assert panel.grab().width() < 400 * panel.devicePixelRatioF()
    panel.link.view = replace(panel.view, message="left click", event=1)
    panel.tick()
    assert "Left click" in panel.log[0]
    panel.link.view = replace(panel.view, phase="proposal", detail="click")
    panel.tick()
    QTest.keyClick(panel, Qt.Key_Y)
    assert panel.link.read() == (-1, "")
    panel.anim.setCurrentTime(220)
    assert not panel.collapsed and panel.body.isVisible()
    assert "current cursor" in panel.readout.toPlainText()
    panel.toggle_history()
    assert "Left click" in panel.readout.toPlainText()
    QTest.keyClick(panel, Qt.Key_Y)
    assert panel.link.read() == (-1, "")
    panel.toggle_history()
    QTest.keyClick(panel, Qt.Key_Y)
    assert panel.link.read() == (89, "")
    panel.link.view = replace(panel.view, phase="idle")
    QTest.keyClick(panel, Qt.Key_Y)
    assert panel.link.read() == (-1, "")
    panel.tick()
    QTest.keyClick(panel, Qt.Key_G, Qt.ControlModifier | Qt.ShiftModifier)
    assert panel.link.read() == (-1, "")
    panel.primary.click()
    assert panel.link.read() == (65, "")
    panel.link.done.set()
    panel.tick()
    assert panel.link.stop.is_set()


@pytest.mark.parametrize("phase", ["starting", "idle", "listening", "thinking", "speaking",
                                    "review", "proposal", "reply", "error"])
def test_render_and_restrict_local_mode(panel, phase):
    panel.link.view = View(phase, "<b>Plain text</b>", ready=True, assistant=False)
    panel.tick()
    assert not panel.grab().isNull()
    assert not panel.edit.isVisible()
    if phase == "reply":
        assert panel.readout.toPlainText() == panel.view.detail
    if phase in ("speaking", "thinking", "review", "proposal"):
        panel.primary.click()
        assert panel.link.read() == (88, "")


def test_session_failure_stays_visible(panel):
    from island.app import serve
    serve(panel.link, Mock(side_effect=RuntimeError("Camera unavailable")))
    panel.tick()
    assert panel.link.done.is_set()
    assert panel.isVisible()
    assert "Camera unavailable" in panel.readout.toPlainText()
