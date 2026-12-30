"""Exercise production widgets without a display, camera, cloud or native host."""
from dataclasses import replace
import os
from threading import Event
from unittest.mock import Mock

import pytest

from glide import Dialogue
from island.state import Link, View, snapshot


def settle(panel):
    panel.anim.setCurrentTime(0 if panel.collapsed else panel.anim.duration())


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


def test_typed_request_sends_once():
    pool = Mock()
    pool.submit.return_value.done.return_value = False
    d = Dialogue(Event(), pool)
    c = Mock(armed=False, held_until=0, scroll_until=0, mode="head", message="Ready")
    c.hand.down = False
    d.typed("   How do I drag?  ", c)
    d.update(0, c)
    view = snapshot(d, c, True, .8, 2)
    assert (view.phase, view.level, view.status) == ("thinking", .8, "paused")
    pool.submit.assert_called_once()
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


@pytest.mark.parametrize("discard", ["keyboard", "button", "timeout"])
def test_discard_returns_home_and_accepts_next_request(panel, monkeypatch, discard):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    pool = Mock()
    d = Dialogue(Event(), pool)
    c = Mock(armed=False, held_until=0, scroll_until=0, mode="head", message="Ready")
    c.hand.down = False
    d.review_questions = True
    d.review("Private draft")
    panel.link.view = snapshot(d, c, True, 0, 0)
    panel.tick()
    assert panel.readout.isVisible()
    if discard == "timeout":
        monkeypatch.setattr("glide.clock", Mock(return_value=d.expiry))
        key = 13  # Even Enter at the deadline must discard.
    else:
        if discard == "keyboard":
            QTest.keyClick(panel, Qt.Key_X)
        else:
            panel.primary.click()
        key, _ = panel.link.read()
        assert key == 88
    notice = d.update(key, c)
    c.message = notice
    panel.link.view = snapshot(d, c, True, 0, 1)
    panel.tick()
    assert panel.view.phase == "idle"
    assert panel.last_event == "Discarded locally."
    assert not panel.readout.isVisible() and panel.edit.isVisible()
    assert not d.draft and not d.expiry and d.session is None
    panel.edit.setText("Next question")
    panel.primary.click()
    key, text = panel.link.read()
    assert (key, text) == (0, "Next question")
    d.typed(text, c)
    assert snapshot(d, c, True, 0, 2).phase == "review"
    pool.submit.assert_not_called()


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
    assert panel.link.read() == (-1, "")
    QTest.keyClick(panel, Qt.Key_Y)
    assert panel.link.read() == (89, "")


def test_collapse_reopen_keyboard_and_history(panel):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    panel.toggle()
    settle(panel)
    assert panel.collapsed and not panel.body.isVisible()
    assert panel.grab().width() < 400 * panel.devicePixelRatioF()
    panel.link.view = replace(panel.view, message="left click", event=1)
    panel.tick()
    assert "Left click" in panel.log[0]
    panel.link.view = replace(panel.view, phase="proposal", detail="click")
    panel.tick()
    QTest.keyClick(panel, Qt.Key_Y)
    assert panel.link.read() == (-1, "")
    assert panel.collapsed
    QTest.mouseClick(panel, Qt.LeftButton)
    settle(panel)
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


def test_outside_click_hides_without_sending_or_losing_text(panel, monkeypatch):
    from island import platform_ui
    from island.window import QCursor
    from PySide6.QtCore import QPoint
    held = False
    point = panel.mapToGlobal(panel.rect().center())
    monkeypatch.setattr(platform_ui, "mouse_down", lambda: held)
    monkeypatch.setattr(QCursor, "pos", lambda: point)
    panel.edit.setText("Unsent draft")
    held = True
    panel.check_outside()
    point = panel.mapToGlobal(QPoint(-10, -10))
    panel.check_outside()
    assert not panel.collapsed  # A drag that began inside.
    held = False
    panel.check_outside()
    held = True
    panel.check_outside()
    assert panel.collapsed
    settle(panel)
    panel.toggle()
    settle(panel)
    assert panel.edit.isVisible() and panel.edit.text() == "Unsent draft"
    assert panel.link.read() == (-1, "")
    assert not panel.link.stop.is_set()


def test_focus_loss_and_menu(panel, app):
    from PySide6.QtWidgets import QWidget
    panel.activateWindow()
    app.processEvents()
    panel.more.click()
    app.processEvents()
    assert panel.page == "menu" and all(i.isVisible() for i in panel.items)
    assert not panel.edit.isVisible()
    panel.items[0].click()
    assert panel.page == "activity"
    panel.more.click()
    assert not panel.page
    panel.activateWindow()
    app.processEvents()
    panel.more.click()
    assert panel.page == "menu"
    other = QWidget()
    other.show()
    other.activateWindow()
    app.processEvents()
    assert panel.collapsed and not panel.link.stop.is_set()
    other.close()
    settle(panel)
    panel.toggle()
    settle(panel)
    panel.more.click()
    panel.items[-1].click()
    assert panel.link.stop.is_set()


def test_menu_keyboard_navigation(panel, app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    panel.activateWindow()
    app.processEvents()
    panel.more.click()
    QTest.keyClick(panel, Qt.Key_Down)
    assert panel.items[0].hasFocus()
    QTest.keyClick(app.focusWidget(), Qt.Key_Down)
    assert panel.items[1].hasFocus()
    panel.link.view = replace(panel.view, phase="review", detail="A new voice request")
    panel.tick()
    QTest.keyClick(app.focusWidget(), Qt.Key_Return)
    assert panel.link.read() == (-1, "")
    assert panel.page == "keys" and "Ctrl" in panel.readout.toPlainText()
    QTest.keyClick(panel, Qt.Key_Escape)
    assert not panel.page
    panel.more.click()
    QTest.keyClick(panel, Qt.Key_Escape)
    assert panel.collapsed


def test_launcher_unfolds_once_then_matches_normal_idle(app):
    from island.window import Island
    w = Island(Link(), start_collapsed=True)
    w.timer.stop()
    w.backdrop.place = Mock()
    w.show()
    app.processEvents()
    w.t = .5
    bounds = w.geometry()
    widths = []
    for ms in (0, 160, 390, 540, 839, 840):
        w.intro.setCurrentTime(ms)
        image = w.grab().toImage()
        widths.append(sum(any(image.pixelColor(x, y).alpha() > 80 for y in range(image.height()))
                          for x in range(image.width())))
        assert w.geometry() == bounds and w.collapsed and not w.body.isVisible()
        if ms == 839:
            last = image
    assert 0 == widths[0] < widths[1] < widths[2] < widths[3] < widths[4]
    assert abs(widths[-1]-widths[-2]) <= 1
    assert last.pixelColor(last.rect().center()) == image.pixelColor(image.rect().center())
    w.backdrop.place.assert_not_called()
    w.hide()
    w.show()
    assert not w.intro.state().value and w.grab().toImage() == image
    w.toggle()
    settle(w)
    w.toggle()
    settle(w)
    assert w.grab().toImage() == image
    w.close()


def test_click_during_launcher_intro_opens_immediately(app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from island.window import Island
    w = Island(Link(), start_collapsed=True)
    w.show()
    app.processEvents()
    w.intro.setCurrentTime(240)
    QTest.mouseClick(w, Qt.LeftButton)
    assert not w.collapsed and w.anim.state().value and not w.intro.state().value
    settle(w)
    assert w.body.isVisible()
    w.dismiss()
    settle(w)
    assert w.collapsed and not w.intro.state().value
    w.close()


def test_quiet_start_and_activity(app):
    from PySide6.QtCore import Qt, QSize
    from PySide6.QtTest import QTest
    from island.window import Island
    w = Island(Link(), start_collapsed=True)
    w.timer.stop()
    w.backdrop.place = Mock()
    w.show()
    app.processEvents()
    w.intro.setCurrentTime(w.intro.duration())
    before = w.geometry()
    assert before.size() == QSize(112, 64)
    area = w.screen().availableGeometry()
    assert area.contains(before) and before.top() > area.center().y()
    QTest.mouseMove(w, w.rect().center())
    for i, phase in enumerate(("idle", "listening", "thinking", "speaking",
                               "reply", "review", "proposal", "error"), 1):
        w.link.view = replace(w.view, phase=phase, detail="Private request",
                              level=.8, message="Scroll down", event=i)
        w.tick()
        assert w.geometry() == before and w.collapsed and not w.body.isVisible()
        assert not w.anim.state().value
        image = w.grab().toImage()
        assert image.pixelColor(0, 0).alpha() == 0
        assert image.pixelColor(image.rect().center()).alpha() > 0
    assert any("Scroll down" in event for event in w.log)
    w.backdrop.place.assert_not_called()
    w.close()


def test_animated_logo_keeps_hit_area_and_eye_cues(panel, monkeypatch):
    panel.toggle()
    settle(panel)
    bounds = panel.geometry()
    frames = []
    for moment in (0., .8, 2.2, 3.8):
        monkeypatch.setattr("island.window.monotonic", lambda: moment)
        panel.tick()
        assert panel.geometry() == bounds
        frames.append(panel.grab().toImage())
    assert all(im != frames[0] for im in frames[1:])
    for phase in ("review", "error"):
        panel.link.view = replace(panel.view, phase=phase)
        panel.tick()
        assert panel.grab().toImage() != frames[-1]


@pytest.mark.parametrize("corner", ["topLeft", "topRight", "bottomLeft", "bottomRight"])
def test_same_glider_follows_reversible_glass_at_all_corners(panel, corner):
    from PySide6.QtCore import Qt, QRectF
    from PySide6.QtGui import QPixmap, QPainter
    from island.window import bounded

    panel.toggle()
    settle(panel)
    area = panel.screen().availableGeometry()
    panel.dock = bounded(getattr(area, corner)(), panel.width(), panel.height(), area)
    panel.move(panel.dock)
    panel.t = 1.1
    logo = panel.grab()
    panel.toggle()
    target = panel.geometry()
    # At the instant of opening the same pixels are still at the dock.
    first = panel.grab()
    expected = QPixmap(first.size())
    expected.setDevicePixelRatio(first.devicePixelRatio())
    expected.fill(Qt.transparent)
    p = QPainter(expected)
    p.drawPixmap(panel.dock-target.topLeft(), logo)
    p.end()
    assert first.toImage() == expected.toImage()
    full = QRectF(14, 10, 430, 340)
    half = panel.anim.duration()//2
    panel.anim.setCurrentTime(half)
    mid = panel.glass_rect()
    assert full.contains(mid) and 112 < mid.width() < 430
    assert mid.contains(panel.origin())
    assert panel.geometry() == target
    opening = panel.grab().toImage()
    panel.dismiss()
    assert panel.anim.currentTime() == half
    assert panel.grab().toImage() == opening
    panel.anim.setCurrentTime(half//2)
    assert panel.glass_rect().width() < mid.width()
    panel.toggle()
    settle(panel)
    assert panel.glass_rect() == full and panel.geometry() == target
    panel.toggle()
    panel.anim.setCurrentTime(half)
    assert panel.grab().toImage() == opening
    settle(panel)
    assert panel.pos() == panel.dock and panel.grab().toImage() == logo.toImage()


def test_drag_logo_and_click_to_open(panel):
    from PySide6.QtCore import Qt, QPoint
    from PySide6.QtTest import QTest
    panel.toggle()
    settle(panel)
    start = panel.pos()
    center = panel.rect().center()
    QTest.mousePress(panel, Qt.LeftButton, pos=center)
    QTest.mouseMove(panel, center-QPoint(16, 10))
    QTest.mouseRelease(panel, Qt.LeftButton, pos=center)
    assert panel.collapsed and panel.pos() == start-QPoint(16, 10)
    dock = panel.pos()
    QTest.mouseClick(panel, Qt.LeftButton)
    settle(panel)
    assert panel.screen().availableGeometry().contains(panel.geometry())
    assert not panel.collapsed and panel.body.isVisible()
    panel.more.click()
    panel.items[2].click()
    settle(panel)
    assert panel.collapsed and panel.pos() == dock


def test_dismissed_reviews_cannot_be_confirmed(panel):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    for phase, key in [("review", Qt.Key_Return), ("proposal", Qt.Key_Y)]:
        panel.link.view = replace(panel.view, phase=phase, detail="click")
        panel.tick()
        if panel.collapsed:
            QTest.mouseClick(panel, Qt.LeftButton)
        settle(panel)
        assert not panel.collapsed
        panel.dismiss()
        settle(panel)
        panel.tick()
        QTest.keyClick(panel, key)
        assert panel.link.read() == (-1, "")
        # Enter can open the logo, but must never send the hidden draft.
        assert panel.collapsed == (key != Qt.Key_Return)
        settle(panel)
        if not panel.collapsed:
            panel.dismiss()
            settle(panel)


def test_glass_material_and_silhouette(app):
    from island.art import shell
    for material in ("clear", "solid", "glass"):
        image = shell(206, 90, 1.5, material).toImage()
        assert image.pixelColor(0, 0).alpha() == 0
        alpha = image.pixelColor(154, 60).alpha()
        assert 0 < alpha <= 255 and (alpha == 255) == (material == "solid")


@pytest.mark.parametrize("material", ["glass", "clear"])
def test_pattern_shows_through_panel(panel, material):
    from PySide6.QtGui import QPainter, QImage, QColor
    panel.backdrop.material = material
    layer = panel.grab()
    assert layer.hasAlphaChannel()
    scale = panel.devicePixelRatioF()
    def composite():
        board = QImage(layer.size(), QImage.Format_ARGB32_Premultiplied)
        board.setDevicePixelRatio(scale)
        board.fill(QColor("#edefd8"))
        p = QPainter(board)
        p.fillRect(0, 0, panel.width()//2, panel.height(), QColor("#96b078"))
        p.drawPixmap(0, 0, layer)
        p.end()
        return board
    result = composite()
    assert result.pixelColor(0, 0).name() == "#96b078"
    assert result.pixelColor(layer.width()-1, 0).name() == "#edefd8"
    # Compare the unobstructed glass on either side of the original edge.
    cx = panel.width()//2
    left, right = [result.pixelColor(round((cx+d)*scale), round(22*scale)) for d in (-10, 10)]
    assert 30 < right.red() - left.red() < 70


def test_native_layer_follows_outline_and_is_released_once(panel):
    b = panel.backdrop
    b.material = "glass"
    b.dll = Mock()
    b.handle = 42
    scale = panel.devicePixelRatioF()
    b.place(panel)
    call = b.dll.glide_place.call_args.args
    assert call[2:6] == (round(14*scale)+1, round(10*scale)+1,
                         round(430*scale)-2, round(340*scale)-2)
    panel.toggle()
    panel.anim.setCurrentTime(panel.anim.duration()//2)
    mid = b.dll.glide_place.call_args.args
    assert 0 < mid[4] < call[4] and 0 < mid[5] < call[5]
    settle(panel)
    assert b.dll.glide_place.call_args.args[1] is None
    panel.toggle()
    settle(panel)
    assert b.dll.glide_place.call_args.args[2:6] == call[2:6]
    panel.hide()
    assert b.dll.glide_place.call_args.args[1] is None
    panel.close()
    b.close()
    b.dll.glide_destroy.assert_called_once_with(42)


def test_failed_placement_uses_transparency(panel):
    b = panel.backdrop
    b.material = "glass"
    b.dll = Mock()
    b.handle = 1
    b.dll.glide_place.return_value = 0
    b.place(panel)
    assert b.material == "clear" and not b.handle
    b.dll.glide_destroy.assert_called_once_with(1)


@pytest.mark.skipif(os.name != "nt" or os.getenv("GITHUB_ACTIONS") != "true",
                    reason="Exercise the CMake DLL on a Windows Actions runner")
def test_windows_desktop_backdrop():
    # The rest of this suite uses the offscreen plugin. Give the native smoke
    # test its own GUI thread and process so it exercises real HWND creation.
    import subprocess
    import sys
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    env = dict(os.environ, PYTHONPATH=str(root / "ai" / "src"), QT_QPA_PLATFORM="windows")
    subprocess.run([sys.executable, "-c", """
from pathlib import Path
from PySide6.QtWidgets import QApplication
from PySide6.QtTest import QTest
from island import platform_ui
from island.state import Link
from island.window import Island
app = QApplication([])
platform_ui.DLL_PATH = Path("build/bin/Debug/glide_glass.dll").resolve()
assert platform_ui.DLL_PATH.is_file()
# Exercise creation even if the runner's personalization setting is off.
platform_ui.windows_material = lambda: "glass"
panel = Island(Link())
panel.show()
QTest.qWait(250)
initial = panel.backdrop.handle
print("Windows glass host initialized:", bool(initial))
panel.toggle()
QTest.qWait(500)
assert panel.backdrop.handle == initial
panel.move(80, 80)
app.processEvents()
assert panel.backdrop.handle == initial
panel.close()
assert panel.backdrop.handle is None
"""], check=True, cwd=root, env=env, timeout=30)


def test_wake_cue_animates_without_expanding(panel):
    panel.toggle()
    settle(panel)
    bounds = panel.geometry()
    def strip(phase, detail, t):
        panel.link.view = replace(panel.view, phase=phase, detail=detail, level=.8)
        panel.tick()
        panel.t = t
        assert panel.collapsed and panel.geometry() == bounds
        return panel.grab().toImage().copy(36, 56, 40, 8)
    idle = strip("idle", "", 1.)
    preparing = strip("listening", "Preparing microphone...", 1.)
    ready = strip("listening", "Speak now", 1.)
    assert idle != preparing and preparing != ready and idle != ready
    assert ready != strip("listening", "Speak now", 1.2)
    assert idle == strip("idle", "", 1.)


def test_minimized_thought_expires_without_focus_or_resize(panel, monkeypatch):
    from PySide6.QtCore import Qt
    clock = [200.]
    monkeypatch.setattr("island.window.monotonic", lambda: clock[0])
    panel.toggle()
    settle(panel)
    rect = panel.geometry()
    panel.link.view = replace(panel.view, status="calibrating")
    panel.tick()
    bubble = panel.thought
    assert bubble.isVisible() and "Calibrating" in bubble.text
    assert bubble.windowFlags() & Qt.WindowTransparentForInput
    assert bubble.windowFlags() & Qt.WindowDoesNotAcceptFocus
    clock[0] += .5
    panel.link.view = replace(panel.view, status="tracking")
    panel.tick()
    assert bubble.text == "Head tracking"
    clock[0] += 2.2
    panel.tick()
    assert not bubble.isVisible() and panel.geometry() == rect
    panel.link.view = replace(panel.view, phase="thinking", activity="Opening VS Code")
    panel.tick()
    assert bubble.text == "Opening VS Code" and bubble.isVisible()
    panel.toggle()
    assert not bubble.isVisible()


def test_repeat_calibration_is_visible_even_within_cooldown(panel):
    panel.toggle()
    settle(panel)
    for i, message in enumerate(("Calibrating", "Calibrated", "Calibrating",
                                 "Paused · Ctrl+Shift+G to arm"), 1):
        panel.link.view = replace(panel.view, event=i, message=message)
        panel.tick()
        assert panel.thought.isVisible()
        assert panel.thought.text.startswith(message)


def test_expanded_panel_after_voice_and_task(panel):
    for detail in ("A spoken answer", "Notepad opened"):
        for phase in ("thinking", "speaking", "reply", "idle"):
            panel.link.view = View(phase, detail, ready=True, assistant=True,
                                   hands_free=True, ambient=phase in ("reply", "idle"),
                                   mic_state="ready")
            panel.tick()
            panel.grab()
            assert panel.link.ui_pulse[1:] == (False, phase)
            assert panel.edit.isVisible() == (phase in ("reply", "idle"))
            if phase == "reply":
                assert panel.readout.toPlainText() == detail
            if phase == "idle":
                assert not panel.readout.isVisible()
    panel.edit.setText("Next question")
    panel.submit()
    assert panel.link.read() == (0, "Next question")


def test_cursor_avoidance_on_negative_display(panel, monkeypatch):
    from PySide6.QtCore import QRect, QPoint
    from island.window import clear_cursor, LOGO_W, LOGO_H
    area = QRect(-1600, -100, 1600, 900)
    for pos in (area.topLeft(), area.bottomRight()-QPoint(LOGO_W-1, LOGO_H-1)):
        pointer = pos + QPoint(LOGO_W//2, LOGO_H//2)
        moved = clear_cursor(pos, pointer, area)
        box = QRect(moved.x(), moved.y(), LOGO_W, LOGO_H)
        assert area.contains(box) and not box.contains(pointer)
        assert clear_cursor(moved, pointer, area) == moved
    panel.toggle()
    settle(panel)
    old = panel.pos()
    monkeypatch.setattr("island.window.QCursor.pos", lambda: old + QPoint(45, 28))
    panel.tick()
    assert panel.pos() == old
    panel.avoid_cursor = True
    panel.tick()
    assert panel.pos() != old


def test_mouse_permission_is_off_by_default_and_visible(panel):
    panel.open_menu()
    item = next(i for i in panel.items if i.text() == "Allow mouse control")
    assert item.isVisible() and item.key == "Off" and not panel.link.allow_mouse.is_set()
    item.click()
    assert panel.link.allow_mouse.is_set() and item.key == "On"
    item.click()
    assert not panel.link.allow_mouse.is_set()


def test_voice_confirmation_expands_to_show_real_target(panel):
    panel.toggle()
    settle(panel)
    detail = "Say confirm or cancel · Close tab · Report"
    panel.link.view = View("confirmation", detail=detail)
    panel.tick()
    settle(panel)
    assert not panel.collapsed and panel.readout.toPlainText() == detail
