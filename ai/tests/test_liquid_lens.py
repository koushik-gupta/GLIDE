"""Optical tests on synthetic inputs and a native Windows CI smoke test."""
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import numpy as np
import pytest

from island.lens import Desktop, Lens, displacement, maps, refract


@pytest.mark.parametrize("width,height", [(430, 340), (178, 62), (310, 62)])
def test_inward_profile_and_channel_order(width, height):
    field = displacement(width, height, 36)
    row = height//2
    assert not field[row, width//2].any()
    assert field[row, 3, 0] > field[row, 9, 0] > field[row, 16, 0] > 0
    # Even-height pills straddle the optical centre between two rows.
    assert abs(field[row-1:row+1, 3, 1].mean()) < .01
    assert np.allclose(field[:, :, 0], -field[:, ::-1, 0], atol=.001)
    assert np.allclose(field[:, :, 1], -field[::-1, :, 1], atol=.001)
    assert np.all(field[11, 11] > 0)
    red, green, blue = maps(width, height, 36)
    assert blue[0][row, 3, 0] > green[0][row, 3, 0] > red[0][row, 3, 0]
    assert maps(width, height, 36)[0] is red


def test_lens_bends_a_line_that_plain_blur_does_not():
    rgb = np.zeros((100, 180, 3), np.uint8)
    rgb[:, 17:23] = 220
    rgb[:, 89:94] = 180
    bent = refract(rgb, 36)
    plain = refract(rgb, 36, bend=False)
    assert bent[50, 3, 0] > plain[50, 3, 0] + 60
    assert np.array_equal(bent[40:60, 62:118], plain[40:60, 62:118])
    assert np.any(bent[50, :20, 0] != bent[50, :20, 2])


def test_no_sampling_when_exclusion_is_lost(monkeypatch):
    from PySide6.QtCore import QRect
    import ctypes
    api = Mock()
    api.GetWindowDisplayAffinity.return_value = False
    monkeypatch.setattr(ctypes, "windll", Mock(user32=api), raising=False)
    window = Mock()
    window.winId.return_value = 42
    window.screen.return_value.geometry.return_value = QRect(0, 0, 900, 600)
    desktop = Desktop(window)
    assert desktop.sample(window, QRect(10, 0, 180, 62)).isNull()
    assert desktop.closed
    window.screen.return_value.grabWindow.assert_not_called()


def test_source_closed_only_once():
    source = Mock()
    lens = Lens(source)
    lens.close()
    lens.close()
    source.release.assert_called_once()


def test_demo_never_samples_desktop(monkeypatch):
    from PySide6.QtCore import Qt, QPoint
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    from island.stage import Stage
    from island.state import Link, View
    from island.window import Island

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(Desktop, "__init__", Mock(side_effect=AssertionError("Desktop used")))
    stage = Stage()
    stage.show()
    link = Link()
    link.view = View("idle", ready=True, assistant=True)
    w = Island(link, preview=True, stage=stage)
    w.move(stage.geometry().center()-w.rect().center())
    w.dock = w.geometry().bottomRight()-QPoint(111, 63)
    w.show()
    app.processEvents()
    w.place_glass()
    bent = w.backdrop.frame
    assert not bent.isNull()
    QTest.keyClick(w, Qt.Key_B)
    assert not w.backdrop.bend and w.backdrop.frame != bent
    QTest.keyClick(stage, Qt.Key_B)
    assert w.backdrop.frame == bent
    w.move(w.x()+25, w.y())
    app.processEvents()
    assert w.backdrop.frame != bent
    current = w.backdrop.frame
    before = w.geometry()
    w.toggle()
    w.anim.setCurrentTime(75)
    assert w.geometry() == before and w.backdrop.frame == current
    w.anim.setCurrentTime(0)
    w.tick()
    assert w.backdrop.frame.isNull()
    w.toggle()
    assert w.backdrop.frame.size() == bent.size()
    w.anim.setCurrentTime(55)
    w.dismiss()
    w.anim.setCurrentTime(45)
    assert not w.backdrop.frame.isNull()
    w.toggle()
    w.anim.setCurrentTime(w.anim.duration())
    w.more.click()
    w.tick()
    assert w.page == "menu" and w.backdrop.frame.size() == bent.size()
    w.close()
    assert w.backdrop.frame.isNull()
    stage.close()


@pytest.mark.skipif(os.name != "nt" or os.getenv("GITHUB_ACTIONS") != "true",
                    reason="Requires a Windows Actions runner")
def test_windows_lens_over_synthetic_window():
    # Exercise the opt-in path only on the hosted test desktop. Report no pixels.
    root = Path(__file__).resolve().parents[2]
    env = dict(os.environ, PYTHONPATH=str(root / "ai" / "src"), QT_QPA_PLATFORM="windows")
    subprocess.run([sys.executable, "-c", """
from PySide6.QtWidgets import QApplication, QWidget
from PySide6.QtTest import QTest
from island import platform_ui
from island.state import Link
from island.window import Island
app = QApplication([])
platform_ui.windows_material = lambda: "glass"
scene = QWidget()
scene.resize(630, 460)
scene.setStyleSheet("background: #cf3232")
scene.show()
QTest.qWait(250)
w = Island(Link(), liquid=True)
w.move(scene.geometry().center()-w.rect().center())
w.show()
QTest.qWait(450)
assert w.backdrop.material == "liquid"
assert not w.backdrop.frame.isNull()
first = w.backdrop.frame.pixelColor(55, 86)
scene.setStyleSheet("background: #3260cf")
QTest.qWait(450)
second = w.backdrop.frame.pixelColor(55, 86)
assert first.red() > first.blue() + 100 and second.blue() > second.red() + 100
print("Live lens followed both controlled background colours")
w.toggle()
QTest.qWait(500)
assert w.backdrop.frame.isNull()
w.toggle()
assert not w.backdrop.frame.isNull()
QTest.qWait(500)
w.more.click()
QTest.qWait(150)
assert w.page == "menu" and not w.backdrop.frame.isNull()
print("Live lens restored before motion and retained in menu")
w.close()
scene.close()
"""], cwd=root, env=env, check=True, timeout=30)
