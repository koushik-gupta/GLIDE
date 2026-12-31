"""Native floating GLIDE assistant. All Qt painting stays on the GUI thread."""
from collections import deque
from datetime import datetime
from time import monotonic

from PySide6.QtCore import Qt, QEvent, QPoint, QRect, QTimer, QRectF, QPointF, QVariantAnimation, QAbstractAnimation
from PySide6.QtGui import QPainter, QColor, QPen, QCursor, QGuiApplication, QPalette
from PySide6.QtWidgets import QMenu, QWidget, QAbstractButton, QLineEdit, QTextEdit, QGraphicsOpacityEffect, QApplication
from .art import (LIVE, INK, MUTED, font, rgba, waveform, listening_cue, shell, flight, draw_trail,
                  outline, draw_shell, glass_path, glider, LOGO_W, LOGO_H, WINGSPAN)
from . import platform_ui

W, H = 430, 340
CENTER = Qt.AlignCenter
LEFT = Qt.AlignLeft | Qt.AlignVCenter


def clear_cursor(dock, cursor, area):
    """Move a folded logo once, on the same display. Holding Ctrl pins it."""
    box = QRect(dock.x(), dock.y(), LOGO_W, LOGO_H)
    if not box.adjusted(-8, -8, 8, 8).contains(cursor):
        return dock
    for offset in (QPoint(0, -LOGO_H-36), QPoint(0, LOGO_H+36),
                   QPoint(-LOGO_W-36, 0), QPoint(LOGO_W+36, 0)):
        pos = bounded(dock + offset, LOGO_W, LOGO_H, area)
        if not box.translated(pos-dock).adjusted(-24, -24, 24, 24).contains(cursor):
            return pos
    return dock


def label(p, text, x, y, width, size=13, color=INK, align=LEFT, weight=500, spacing=0):
    p.setFont(font(size, weight, spacing))
    visible = p.fontMetrics().elidedText(text, Qt.ElideRight, int(width))
    bounds = QRectF(x, y-16, width, 32)
    p.setPen(QColor(0, 0, 0, 98))
    p.drawText(bounds.translated(0, 1), align, visible)
    p.setPen(QColor(color))
    p.drawText(bounds, align, visible)


def icon(p, kind, x, y, color):
    p.save()
    p.translate(x, y)
    p.setBrush(Qt.NoBrush)
    p.setPen(QPen(QColor(color), 1.65, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))

    def line(*xy):
        p.drawPolyline([QPointF(*xy[i:i+2]) for i in range(0, len(xy), 2)])

    if kind == "mic":
        p.drawRoundedRect(QRectF(-3.2, -9, 6.4, 12), 3.2, 3.2)
        p.drawArc(QRectF(-7, -7, 14, 14), 180*16, 180*16)
        line(0, 7, 0, 10)
    elif kind == "send":
        line(-6, 0, 0, -6, 6, 0)
        line(0, -6, 0, 7)
    elif kind == "more":
        p.setBrush(QColor(color))
        p.setPen(Qt.NoPen)
        for dx in (-6, 0, 6):
            p.drawEllipse(QPointF(dx, 0), 1.65, 1.65)
    elif kind == "back":
        line(4, -6, -2, 0, 4, 6)
    elif kind == "stop":
        p.setBrush(QColor(color))
        p.drawRoundedRect(QRectF(-5, -5, 10, 10), 1, 1)
    elif kind == "activity":
        p.drawArc(QRectF(-8, -8, 16, 16), 202*16, 302*16)
        line(-9, -7, -9, -2, -4, -2)
        line(0, -4, 0, 0, 3, 2)
    elif kind == "mouse":
        p.drawRoundedRect(QRectF(-6, -9, 12, 18), 6, 6)
        line(0, -5, 0, -2)
    elif kind == "keyboard":
        p.drawRoundedRect(QRectF(-10, -7, 20, 14), 3, 3)
        for i in range(-6, 7, 4):
            p.drawPoint(QPointF(i, -3))
            p.drawPoint(QPointF(i, 0))
        line(-4, 4, 4, 4)
    elif kind == "fold":
        line(-9, -3, -3, -3, -3, -9)
        line(9, 3, 3, 3, 3, 9)
        line(-9, -9, -3, -3)
        line(9, 9, 3, 3)
    elif kind == "power":
        p.drawArc(QRectF(-8, -8, 16, 16), 128*16, 284*16)
        line(0, -10, 0, -1)
    elif kind == "next":
        line(-2, -4, 2, 0, -2, 4)
    p.restore()


class Button(QAbstractButton):
    def __init__(self, parent, glyph, tooltip, callback, x, y, size=32):
        super().__init__(parent)
        self.setGeometry(x, y, size, size)
        self.setFocusPolicy(Qt.NoFocus)
        self.setCursor(Qt.PointingHandCursor)
        self.clicked.connect(callback)
        self.configure(glyph, tooltip)

    def configure(self, glyph, tooltip):
        self.glyph = glyph
        self.setAccessibleName(tooltip)
        self.setToolTip(tooltip)
        self.update()

    def enterEvent(self, event):
        self.update()

    def leaveEvent(self, event):
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        center = self.width()/2
        accent = self.glyph in ("mic", "send", "stop")
        if accent or self.underMouse():
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(INK) if accent else rgba("#ffffff", 28))
            p.drawEllipse(QPointF(center, center), center-1, center-1)
        icon(p, self.glyph, center, center, "#171918" if accent else INK if self.underMouse() else MUTED)


class MenuItem(QAbstractButton):
    """A focusable action on the same glass surface as the rest of Glide."""
    def __init__(self, parent, y, glyph, title, key, action):
        super().__init__(parent)
        self.glyph, self.key = glyph, key
        self.setText(title)
        self.setAccessibleName(title)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setCursor(Qt.PointingHandCursor)
        self.setGeometry(28, y, W-56, 48)
        self.clicked.connect(action)

    def enterEvent(self, event):
        self.update()

    def leaveEvent(self, event):
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        if self.isDown() or self.underMouse() or self.hasFocus():
            p.setBrush(rgba("#ffffff", 40 if self.isDown() else 23))
            p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 15, 15)
        p.translate(0, -4)
        shade = "#ffb9af" if self.glyph == "power" else INK
        icon(p, self.glyph, 26, 28, shade)
        label(p, self.text(), 54, 28, 236, 15, shade)
        right = self.width()-31
        if self.key:
            p.setBrush(rgba("#ffffff", 14))
            p.setPen(QPen(rgba("#ffffff", 43), 1))
            p.drawRoundedRect(QRectF(right-19, 16, 38, 24), 7, 7)
            label(p, self.key, right-19, 28, 38, 12, MUTED, CENTER)
        else:
            icon(p, "next", right, 28, MUTED)


def ease(value, start=0., end=1.):
    u = max(0., min(1., (value-start)/(end-start)))
    return u*u*(3-2*u)


def bounded(pos, width, height, area):
    return QPoint(max(area.left(), min(pos.x(), area.right()-width+1)),
                  max(area.top(), min(pos.y(), area.bottom()-height+1)))


CALIBRATION_FEEDBACK = frozenset({
    "Calibrating", "Calibrated", "Hold still", "Show your face", "Show your hand",
    "Paused · Ctrl+Shift+G to arm", "Voice only · Camera off", "Repeat calibrate",
    "Session changed · Try again", "Release the button first",
})


class Thought(QWidget):
    """Small, input-transparent companion window. The glider never resizes."""
    def __init__(self, owner):
        super().__init__(owner, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
                         | Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setFont(font(13, 600))
        self.text = ""
        self.started = 0.
        self.last = {}
        self.above = True

    def caption(self, text, now):
        # Transient captions must never enter the activity or deduplication history.
        self.text = self.fontMetrics().elidedText(text, Qt.ElideLeft, 330)
        self.started = now
        self.resize(self.fontMetrics().horizontalAdvance(self.text)+44, 55)
        self.place()
        self.show()
        self.update()

    def pulse(self, text, now, *, explicit=False):
        if not explicit and now - self.last.get(text, -10.) < 4:
            return
        self.last[text] = self.started = now
        self.text = text
        self.resize(self.fontMetrics().horizontalAdvance(text)+44, 55)
        self.place()
        self.show()
        self.update()

    def place(self):
        owner = self.parentWidget()
        area = owner.screen().availableGeometry()
        box = owner.geometry()
        self.above = box.top()-self.height() >= area.top()
        y = box.top()-self.height() if self.above else box.bottom()+1
        self.move(bounded(QPoint(box.center().x()-self.width()//2, y),
                          self.width(), self.height(), area))
        self.tail = box.center().x()-self.x()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        age = monotonic()-self.started
        opacity = ease(age, 0, .14)*(1-ease(age, 1.75, 2.1))
        p.setOpacity(opacity)
        sign = 1 if self.above else -1
        p.translate(0, (1-opacity)*4*sign)
        top = 2 if self.above else 18
        p.setPen(QPen(QColor(255, 255, 255, 95), 1))
        p.setBrush(QColor(21, 31, 37, 235))
        p.drawRoundedRect(QRectF(2, top, self.width()-4, 35), 17.5, 17.5)
        p.setBrush(QColor(91, 128, 118, 245))
        for dx, dy, r in ((-6, 24, 4), (0, 31, 2)):
            p.drawEllipse(QPointF(self.tail+dx, top+17.5+dy*sign), r, r)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(LIVE))
        p.drawEllipse(QPointF(17, top+17.5), 3, 3)
        p.setPen(QColor(INK))
        p.drawText(QRectF(27, top, self.width()-37, 35), LEFT, self.text)


def thought_text(old, v):
    # Only display short local labels, never search text, transcripts or replies.
    if v.event != old.event and v.message in CALIBRATION_FEEDBACK:
        return "Calibrating…" if v.message == "Calibrating" else v.message
    if v.activity and v.activity != old.activity:
        return v.activity
    if v.phase != old.phase and v.phase in ("review", "proposal"):
        return "Review request" if v.phase == "review" else "Confirm action"
    if v.event != old.event:
        label = {"microphone muted": "Mic off · Alt+Shift+Space", "listening locally": "Listening locally",
                 "please repeat": "Please repeat", "centered": "Centered", "calibrating": "Calibrating…",
                 "scroll up": "Scrolling up", "scroll down": "Scrolling down",
                 "stop scrolling": "Scrolling stopped", "contacting windows media": "Media control",
                 "release the button first": "Release the button first"}.get(v.message.lower())
        if label:
            return label
    if v.phase != "listening" and not v.activity and (old.mode, old.status) != (v.mode, v.status):
        return {"tracking": v.mode.title()+" tracking", "calibrating": "Calibrating…",
                "paused": "Controls paused", "voice only": "Voice ready"}.get(v.status)


class Island(QWidget):
    def __init__(self, link, *, preview=False, liquid=False, stage=None, start_collapsed=False):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setWindowTitle("GLIDE Assistant")
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.thought = Thought(self)
        self.link = link
        self.preview = preview
        self.avoid_cursor = False
        self.move_after = 0.
        self.lens_demo = stage is not None
        self.view = link.view
        self.collapsed = start_collapsed
        self.progress = 0. if start_collapsed else 1.
        self.drag = None
        self.dragged = False
        self.panel_offset = None
        self.placing = False
        self.page = ""
        self.energy = 0.
        self.t = monotonic() * .86
        self.log = deque(maxlen=30)
        self.last_event = ""
        self.until = 0.
        self.mouse_held = False
        self.backdrop = None
        self.resize(W+28, H+28)
        self.body = QWidget(self)
        self.body.setGeometry(14, 10, W, H)
        self.body.setAttribute(Qt.WA_NoSystemBackground)
        self.more = Button(self.body, "more", "Glide menu", self.open_menu, W-57, 14, 36)
        self.items = [
            MenuItem(self.body, 70, "activity", "Recent activity", "", self.toggle_history),
            MenuItem(self.body, 119, "keyboard", "Keyboard shortcuts", "", self.toggle_help),
            MenuItem(self.body, 168, "fold", "Back to logo", "Esc", self.toggle),
            MenuItem(self.body, 217, "mouse", "Allow mouse control", "On" if link.allow_mouse.is_set() else "Off", self.toggle_mouse),
            MenuItem(self.body, 271, "power", "Quit Glide", "Q", self.close),
        ]
        self.edit = QLineEdit(self.body)
        self.edit.setFocusPolicy(Qt.ClickFocus)
        self.edit.setGeometry(40, 265, 302, 44)
        self.edit.setMaxLength(4000)
        self.edit.setFont(font(15))
        self.edit.setPlaceholderText("Ask Glide anything…")
        self.edit.setAccessibleName("Type a question or request")
        self.edit.setStyleSheet("background: transparent; color: #fafaf7; border: 0; selection-background-color: #565b59;")
        palette = self.edit.palette()
        palette.setColor(QPalette.PlaceholderText, QColor("#f0f3f3"))
        self.edit.setPalette(palette)
        self.edit.textChanged.connect(self.refresh_button)
        self.edit.returnPressed.connect(self.submit)
        self.setFocusPolicy(Qt.StrongFocus)
        self.primary = Button(self.body, "mic", "Ask with voice  ·  A", self.submit, 356, 265, 44)
        self.readout = QTextEdit(self.body)
        self.readout.setReadOnly(True)
        self.readout.setFocusPolicy(Qt.NoFocus)
        self.readout.setStyleSheet("""
            QTextEdit {border: none; background: transparent; color: #edefed; selection-background-color: #494e4b;}
            QScrollBar:vertical {width: 5px; background: transparent;}
            QScrollBar::handle:vertical {background: #656867; border-radius: 2px; min-height: 24px;}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {height:0;}
        """)
        self.readout.viewport().setAutoFillBackground(False)
        self.fade = QGraphicsOpacityEffect(self.body)
        self.body.setGraphicsEffect(self.fade)
        self.fade.setEnabled(False)
        self.anim = QVariantAnimation(self)
        self.anim.setDuration(340)
        self.anim.setStartValue(0.)
        self.anim.setEndValue(1.)
        self.anim.setCurrentTime(0 if start_collapsed else self.anim.duration())
        self.anim.valueChanged.connect(self.advance)
        self.anim.finished.connect(self.finish_transition)
        self.intro = None
        if start_collapsed:
            self.intro = QVariantAnimation(self)
            self.intro.setDuration(840)
            self.intro.setStartValue(0.)
            self.intro.setEndValue(1.)
            self.intro.valueChanged.connect(lambda _: self.update())
        self.outside = QTimer(self)
        self.outside.timeout.connect(self.check_outside)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(50)
        area = QGuiApplication.primaryScreen().availableGeometry()
        self.dock = QPoint(area.right()-LOGO_W-22, area.bottom()-LOGO_H-64)
        if self.collapsed:
            self.setGeometry(QRect(self.dock.x(), self.dock.y(), LOGO_W, LOGO_H))
            self.setCursor(Qt.PointingHandCursor)
        else:
            self.setGeometry(self.panel_rect(area))
        self.backdrop = platform_ui.create_backdrop(self, liquid, stage)
        self.destroyed.connect(self.backdrop.close)
        if stage is not None:
            stage.compare.connect(self.toggle_lens)
        self.sync()

    def refresh_button(self):
        glyph = "send" if self.edit.text().strip() else "mic"
        if self.view.phase in ("speaking", "thinking", "review", "proposal", "observing", "confirmation"):
            glyph = "stop"
        self.primary.configure(glyph, {"send": "Send message", "mic": "Ask with voice  ·  A",
                                       "stop": "Cancel or stop speech  ·  X"}[glyph])

    def post(self, key, text=""):
        # Check against what the user actually saw, even between timer ticks.
        return self.link.post(key, text, shown=self.view.identity)

    def submit(self):
        if self.page or self.collapsed:
            return
        if self.view.phase in ("speaking", "thinking", "review", "proposal", "observing", "confirmation"):
            self.post(88)
        elif self.view.phase in ("idle", "reply") and self.view.ready and self.view.assistant:
            text = self.edit.text().strip()
            if self.post(0 if text else 65, text):
                self.edit.clear()
                self.edit.clearFocus()

    def sync(self):
        self.setAccessibleName("Open Glide" if self.collapsed else "Glide assistant")
        if self.collapsed:
            if not self.anim.state().value:
                self.body.hide()
            return
        self.body.show()
        for item in self.items:
            item.setVisible(self.page == "menu")
        if QApplication.platformName() == "windows" and not self.outside.isActive():
            self.mouse_held = platform_ui.mouse_down()
            self.outside.start(16)
        v = self.view
        reading = self.page != "menu" and (bool(self.page) or v.phase in ("reply", "speaking", "review", "proposal", "error", "observing", "confirmation"))
        self.readout.setVisible(reading)
        editing = not self.page and v.phase in ("idle", "reply") and v.assistant and v.ready
        self.edit.setVisible(editing)
        self.primary.setVisible(editing or (not self.page and v.phase in ("speaking", "thinking", "review", "proposal", "observing", "confirmation")))
        self.more.configure("back" if self.page else "more", "Back" if self.page else "Glide menu")
        self.refresh_button()
        if reading:
            size = 13 if self.page == "keys" else 15
            self.readout.document().setDefaultFont(font(size))
            self.readout.setGeometry(25, 69, W-50, 245 if self.page or v.phase == "error" else 174)
            if self.page == "activity":
                text = "\n\n".join(self.log) or "No events yet."
            elif self.page == "keys":
                text = ("Ctrl + Shift + G       Arm or pause control\n\nCtrl + Shift + Q       Emergency stop\n\n"
                        "Ctrl + Alt + Home    Center cursor\n\nA    Ask Glide         C    Center cursor\n\n"
                        "Enter    Submit typed text       Y    Confirm\n\nX    Cancel or stop speech       Q    Quit\n\n/    Type a request     Esc    Back or collapse")
            else:
                text = v.detail
                if v.hands_free and v.activity and not v.assistant and v.phase in ("reply", "speaking"):
                    text = v.activity + "\n\n" + text
                if v.phase == "proposal":
                    text = v.detail[:1].upper() + v.detail[1:] + "\n\nPress Y to approve or X to cancel."
                    if v.detail in ("click", "double click", "right click", "hold"):
                        text += " Aim first. This uses your current cursor position."
            if self.readout.toPlainText() != text:
                self.readout.setPlainText(text)

    def toggle_mouse(self):
        permission = self.link.allow_mouse
        if permission.is_set():
            permission.clear()
        else:
            permission.set()
        item = self.items[3]
        item.key = "On" if permission.is_set() else "Off"
        item.setAccessibleName(f"{item.text()} {item.key}")
        item.update()

    def toggle_history(self):
        if self.view.paused_tasks:
            menu = QMenu(self)
            history = menu.addAction("Recent activity")
            menu.addSeparator()
            for task_id, goal in self.view.paused_tasks:
                action = menu.addAction("Cancel paused task · " + goal.replace("&", "&&"))
                action.setData(task_id)
            selected = menu.exec(self.items[0].mapToGlobal(self.items[0].rect().bottomLeft()))
            menu.deleteLater()
            if selected is None:
                return
            if selected != history:
                self.post(-2, selected.data())
                return
        self.page = "" if self.page == "activity" else "activity"
        self.sync()
        self.update()

    def toggle_help(self):
        self.page = "" if self.page == "keys" else "keys"
        self.sync()
        self.update()

    def open_menu(self):
        self.page = "" if self.page else "menu"
        self.setFocus()
        self.sync()
        self.update()

    def showEvent(self, event):
        super().showEvent(event)
        if self.intro and self.intro.currentTime() == 0:
            self.intro.start()
        QTimer.singleShot(0, self, self.place_glass)

    def place_glass(self):
        if self.backdrop and not self.placing and not self.collapsed and self.width() == W+28:
            self.backdrop.place(self)

    def moveEvent(self, event):
        super().moveEvent(event)
        if self.thought.isVisible():
            self.thought.place()
        self.place_glass()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.place_glass()

    def hideEvent(self, event):
        self.thought.hide()
        self.backdrop.hide()
        super().hideEvent(event)

    def dismiss(self):
        if (self.isVisible() and not self.collapsed and self.drag is None
                and QApplication.activePopupWidget() is None):
            self.toggle()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.ActivationChange and hasattr(self, "outside"):
            if self.isActiveWindow():
                self.place_glass()
            else:
                self.dismiss()

    def check_outside(self):
        pressed = platform_ui.mouse_down()
        if pressed and not self.mouse_held:
            point = self.mapFromGlobal(QCursor.pos())
            if not outline(self.width(), self.height()).contains(QPointF(point)):
                self.dismiss()
        self.mouse_held = pressed

    def panel_rect(self, area):
        # Grow inward from the logo, including when it was dragged to an edge.
        x = self.dock.x()
        y = self.dock.y()
        if self.panel_offset is not None:
            pos = bounded(self.dock+self.panel_offset, W+28, H+28, area)
            return QRect(pos.x(), pos.y(), W+28, H+28)
        if x + LOGO_W//2 > area.center().x():
            x -= W+28-LOGO_W
        if y + LOGO_H//2 > area.center().y():
            y -= H+28-LOGO_H
        pos = bounded(QPoint(x, y), W+28, H+28, area)
        return QRect(pos.x(), pos.y(), W+28, H+28)

    def origin(self):
        center = QPointF(LOGO_W/2, LOGO_H/2)
        if self.width() == LOGO_W:
            return center
        # At fractional display scales the panel and launcher can be half
        # a physical pixel apart. Snap the path endpoint to the raster grid.
        scale = self.devicePixelRatioF()
        offset = (self.dock-self.pos()) * scale
        return center + QPointF(offset)/scale

    def glass_rect(self):
        # Only animate the visible aperture. The lens keeps its full, screen-
        # aligned texture, so desktop details never stretch or change scale.
        full = QRectF(14, 10, W, H)
        u = ease(self.progress, 0., .82)
        if u == 1.:
            return full
        start = QRectF(0, 0, 68, 38)
        start.moveCenter(self.origin())
        start = start.intersected(full)
        return QRectF(*(a + (b-a)*u for a, b in zip(start.getRect(), full.getRect())))

    def advance(self, value):
        self.progress = value
        self.fade.setOpacity(ease(value, .71, 1.))
        if self.backdrop.material == "glass":
            self.backdrop.place(self)
        self.update()

    def finish_transition(self):
        self.body.setAttribute(Qt.WA_TransparentForMouseEvents, self.collapsed)
        self.fade.setEnabled(False)
        if self.collapsed:
            self.body.hide()
            self.backdrop.hide()
            self.page = ""
            self.dock = bounded(self.dock, LOGO_W, LOGO_H, self.screen().availableGeometry())
            self.setGeometry(self.dock.x(), self.dock.y(), LOGO_W, LOGO_H)
            self.setCursor(Qt.PointingHandCursor)
        self.sync()
        self.update()

    def toggle(self):
        self.thought.hide()
        if self.intro and self.intro.state() == QAbstractAnimation.Running:
            self.intro.setCurrentTime(self.intro.duration())
        reversing = bool(self.anim.state().value)
        self.collapsed = not self.collapsed
        self.fade.setOpacity(ease(self.progress, .71, 1.))
        self.fade.setEnabled(True)
        self.body.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        if self.collapsed:
            self.outside.stop()
            self.edit.clearFocus()
            self.setFocus()
        elif not reversing:
            self.dock = self.pos()
            self.page = ""
            self.unsetCursor()
            # Both moveEvent and resizeEvent can fire here. Sample just once,
            # at the settled coordinates, before the first visible frame.
            self.placing = True
            try:
                self.setGeometry(self.panel_rect(self.screen().availableGeometry()))
            finally:
                self.placing = False
            self.place_glass()
            self.sync()
        else:
            self.sync()
        direction = QAbstractAnimation.Direction
        self.anim.setDirection(direction.Backward if self.collapsed else direction.Forward)
        if not reversing:
            self.anim.start()

    def record(self, message):
        self.log.appendleft(datetime.now().strftime("%H:%M") + "     " + message)
        self.last_event = message
        self.until = monotonic() + 2.3
        if self.page == "activity":
            self.sync()

    def tick(self):
        if self.link.done.is_set() and not self.link.error:
            self.close()
            return
        v = self.link.view
        old = self.view
        self.view = v
        if old.paused_tasks != v.paused_tasks:
            title = f"Recent activity · {len(v.paused_tasks)} paused" if v.paused_tasks else "Recent activity"
            self.items[0].setText(title)
            self.items[0].setAccessibleName(title)
        if v.phase == "confirmation" and old.identity != v.identity:
            self.page = ""
            if self.collapsed:
                self.toggle()
        now = monotonic()
        self.t = now * .86
        self.link.ui_pulse = (now, self.collapsed, v.phase)
        if self.collapsed and self.isVisible() and self.progress == 0:
            if (self.avoid_cursor and now >= self.move_after and self.drag is None
                    and not self.anim.state().value and not (self.intro and self.intro.state().value)
                    and not QApplication.mouseButtons()
                    and not QApplication.keyboardModifiers() & Qt.ControlModifier):
                pos = clear_cursor(self.pos(), QCursor.pos(), self.screen().availableGeometry())
                if pos != self.pos():
                    self.move_after = now + 1.5
                    self.dock = pos
                    self.panel_offset = None
                    self.move(pos)
            text = thought_text(old, v)
            if v.hands_free and not v.assistant and v.detail and v.event != old.event:
                self.thought.caption(v.detail.splitlines()[0], now)
            elif v.hands_free and not v.assistant and v.activity and v.activity != old.activity:
                self.thought.caption(v.activity, now)
            elif v.voice_preview and old.voice_preview != v.voice_preview:
                self.thought.caption(v.voice_preview, now)
            elif text:
                self.thought.pulse(text, now, explicit=v.event != old.event and v.message in CALIBRATION_FEEDBACK)
            elif old.voice_preview and not v.voice_preview:
                self.thought.hide()
                self.thought.text = ""
            if self.thought.isVisible():
                if now - self.thought.started >= 2.1 or v.phase == "listening":
                    self.thought.hide()
                else:
                    self.thought.update()
        self.energy += (v.level-self.energy)*.36
        if (old.mode, old.status) != (v.mode, v.status):
            self.record(v.mode.title()+"  ·  "+v.status.capitalize())
        if v.event != old.event and v.message:
            self.record(v.message.capitalize())
        if (v.identity, v.ready, v.assistant) != (old.identity, old.ready, old.assistant):
            # Never redirect Enter from a menu choice to an incoming review.
            if v.phase == "error":
                self.page = ""
            if old.phase != v.phase and v.phase not in ("starting", "idle"):
                self.record(v.phase.capitalize())
            self.sync()
        if (not self.collapsed and self.backdrop.material == "liquid"
                and now >= getattr(self, "next_sample", 0)):
            # Limit desktop capture independently of animation and input polling.
            self.place_glass()
            self.next_sample = monotonic() + .09
        self.update()

    def mousePressEvent(self, event):
        if self.anim.state().value:
            return
        if not self.collapsed and not outline(self.width(), self.height()).contains(event.position()):
            self.dismiss()
        elif event.button() == Qt.LeftButton and (self.collapsed or event.position().y() < 75):
            self.drag = event.globalPosition().toPoint()-self.pos()
            self.dragged = False

    def mouseMoveEvent(self, event):
        if self.drag is not None:
            pos = event.globalPosition().toPoint()-self.drag
            if self.dragged or (pos-self.pos()).manhattanLength() > 4:
                self.dragged = True
                screen = QGuiApplication.screenAt(event.globalPosition().toPoint()) or self.screen()
                area = screen.availableGeometry()
                pos = bounded(pos, self.width(), self.height(), area)
                self.dock = pos if self.collapsed else bounded(
                    self.dock + (pos-self.pos()), LOGO_W, LOGO_H, area)
                self.panel_offset = None if self.collapsed else pos-self.dock
                self.move(pos)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton:
            activate = self.drag is not None and not self.dragged and self.collapsed
            self.drag = None
            if activate:
                self.toggle()

    def toggle_lens(self):
        self.backdrop.bend = not self.backdrop.bend
        self.backdrop.hide()
        self.place_glass()
        self.update()

    def keyPressEvent(self, event):
        if event.isAutoRepeat() or event.modifiers() & (Qt.ControlModifier | Qt.AltModifier):
            return
        k = event.key()
        if k == Qt.Key_B and self.lens_demo:
            self.toggle_lens()
        elif self.collapsed and k in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space, Qt.Key_Escape):
            self.toggle()
        elif k == Qt.Key_Escape:
            if self.edit.hasFocus():
                self.edit.clearFocus()
            elif self.page and self.page != "menu":
                self.open_menu()
            else:
                self.toggle()
        elif k == Qt.Key_Slash and self.edit.isVisible():
            self.edit.setFocus()
        elif self.page == "menu" and k in (Qt.Key_Up, Qt.Key_Down, Qt.Key_Return, Qt.Key_Enter):
            selected = next((i for i, item in enumerate(self.items) if item.hasFocus()), None)
            if k in (Qt.Key_Return, Qt.Key_Enter):
                if selected is not None:
                    self.items[selected].click()
            else:
                delta = 1 if k == Qt.Key_Down else -1
                index = (0 if delta == 1 else -1) if selected is None else selected+delta
                self.items[index % len(self.items)].setFocus()
        elif k == Qt.Key_Q:
            self.close()
        elif k == Qt.Key_A and self.view.ready and self.view.assistant:
            if self.collapsed:
                self.toggle()
            self.post(65)
        elif k == Qt.Key_C:
            self.post(67)
        elif k == Qt.Key_X:
            self.post(88)
        elif not self.page and not self.collapsed and not self.anim.state().value:
            if k == Qt.Key_Y and self.view.phase in ("proposal", "review"):
                self.post(89)

    def closeEvent(self, event):
        self.anim.stop()
        if self.intro:
            self.intro.stop()
        self.backdrop.close()
        self.link.stop.set()
        self.outside.stop()
        self.timer.stop()
        super().closeEvent(event)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        # Replace every pixel, including transparent margins left by a larger
        # animation frame. Never ask DWM to paint the Qt window's full rectangle.
        p.setCompositionMode(QPainter.CompositionMode_Source)
        p.fillRect(self.rect(), Qt.transparent)
        p.setCompositionMode(QPainter.CompositionMode_SourceOver)
        v = self.view
        phase = v.phase
        if self.intro and self.intro.state() == QAbstractAnimation.Running:
            self.paint_intro(p, self.intro.currentValue())
            return
        u = self.progress
        home = not self.page and phase in ("starting", "idle", "listening", "thinking")
        if u > 0:
            self.paint_glass(p)
        if home:
            p.save()
            p.setOpacity(ease(u, .68, 1.))
            draw_trail(p, 14+W/2, 130, self.t, self.energy)
            p.restore()
        # Menus and replies have no resting mascot. Let it travel back out of
        # the glass as the text disappears, without crossing readable content.
        if home or u < .78:
            p.save()
            if not home:
                p.setOpacity(1-ease(u, .53, .78))
            flight(p, self.origin(), QPointF(14+W/2, 130), ease(u), self.t, phase, self.energy)
            p.restore()
        if self.collapsed and u == 0 and phase == "listening":
            listening_cue(p, self.t, self.energy, v.detail.startswith("Preparing"))
        if self.collapsed and u == 0 and v.ambient and phase in ("idle", "reply"):
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(LIVE))
            radius = 3.0 + 2.5 * min(1., self.energy)
            p.drawEllipse(QPointF(self.width()/2+24, self.height()/2-12), radius, radius)
        if self.collapsed and u == 0 and phase == "observing":
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#ffc560"))
            p.drawEllipse(QPointF(self.width()/2+24, self.height()/2-12), 4, 4)
        if u <= .71:
            return
        p.setOpacity(ease(u, .71, 1.))
        p.translate(14, 10)
        tint = {"paused": "#f0ca85", "lost": "#ff9f90"}.get(v.status, LIVE)
        titles = {"menu": "Glide menu", "keys": "Keyboard shortcuts", "activity": "Recent activity", "reply": "Glide",
                  "review": "Share with Groq?", "speaking": "Speaking", "proposal": "Review action",
                  "confirmation": "Confirm action", "observing": "Notepad · Local only", "error": "Session stopped"}
        if v.mic_state == "interrupt":
            titles["speaking"] = "Speaking · Say Glide stop"
        title = titles.get(self.page or phase, "Glide")
        label(p, title, 28, 33, W-105, 19, INK, weight=600, spacing=-.5)
        if title == "Glide":
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(tint))
            p.drawEllipse(QPointF(98, 33), 3, 3)
            state = v.mode.title()+" · "+v.status.capitalize()
            if phase in ("idle", "reply") and v.hands_free:
                if v.mic_state == "muted":
                    state = "Mic off · Alt+Shift+Space"
                elif v.voice_preview and phase == "reply":
                    state = v.voice_preview
                elif v.ambient:
                    state = "Listening · Ask another" if phase == "reply" else "Listening locally"
                    if self.until > monotonic() and self.last_event == "Please repeat":
                        state = "Please repeat · Listening"
                    if v.mic_state == "speech":
                        state = "Listening…"
                elif v.mic_state in ("quiet_wait", "decoding", "playback"):
                    state = {"quiet_wait": "Waiting for quiet", "decoding": "Recognizing…",
                             "playback": "Finishing speech…"}[v.mic_state]
                else:
                    state = "Voice paused or unavailable"
            elif phase == "idle" and self.until > monotonic() and self.last_event:
                state = self.last_event
            label(p, state, 110, 33, 177 if self.preview else 253, 12, MUTED)
        if self.preview:
            badge = "PREVIEW"
            if self.lens_demo:
                badge = "LENS" if self.backdrop.bend else "BLUR"
            label(p, badge, W-138, 33, 77, 10, MUTED, spacing=1.2)
        if self.page == "menu":
            p.setBrush(rgba("#071018", 65))
            p.setPen(QPen(rgba("#ffffff", 44), 1))
            p.drawRoundedRect(QRectF(22, 68, W-44, 198), 23, 23)
            p.drawRoundedRect(QRectF(22, 270, W-44, 52), 22, 22)
            for y in (118, 167, 216):
                p.drawLine(82, y, W-46, y)
        if self.page or phase == "error":
            return
        if phase in ("starting", "idle", "listening", "thinking"):
            title = {"starting": "Getting ready…", "idle": "How can I help?" if v.assistant else "Glide is ready",
                     "listening": "Listening…", "thinking": "Thinking…"}[phase]
            prompt = "Say “Hey Glide” or press A to talk" if v.assistant else "Local commands are available"
            if v.hands_free:
                prompt = v.voice_preview or ("Listening locally · Just ask" if v.ambient else state)
            sub = {"starting": "Starting local voice recognition",
                   "idle": "Press A to simulate voice or type below" if self.preview else prompt,
                   "listening": v.detail, "thinking": v.activity or "Waiting for your assistant"}[phase]
            if phase == "idle" and v.hands_free and not v.assistant and v.activity:
                title, _, sub = v.activity.partition(" · ")
            if phase == "idle" and v.voice_preview:
                title = "Listening…"
            label(p, title, 12, 195, W-24, 27, INK, CENTER, 600, -.75)
            label(p, sub, 15, 226, W-30, 14, MUTED, CENTER)
        elif phase == "speaking":
            waveform(p, W-207 if self.preview else W-130, 32, self.t, .9, phase)

        p.setBrush(rgba("#0d1720", 101))
        p.setPen(QPen(rgba("#ffffff", 125 if self.edit.hasFocus() else 48), 1.1))
        p.drawRoundedRect(QRectF(20, 255, W-40, 64), 32, 32)
        if phase in ("listening", "starting"):
            waveform(p, W/2-24, 287, self.t, self.energy, phase)
        elif not (v.ready and v.assistant) or phase in ("thinking", "speaking", "review", "proposal", "observing", "confirmation"):
            instruction = {"review": "Y to share with Groq · X cancel",
                           "proposal": "Y to confirm", "thinking": "X to cancel",
                           "confirmation": "Say confirm or cancel", "observing": "X to stop reading", "speaking": "X to stop speech"}.get(phase, "Say “hand mode” or “head mode”")
            label(p, instruction, 43, 287, 253, 14, INK)
            if phase in ("review", "proposal"):
                seconds = max(0, int(v.expiry/1000-monotonic()+1))
                label(p, f"{seconds}s", 300, 287, 42, 13, MUTED, Qt.AlignRight | Qt.AlignVCenter)

    def paint_intro(self, p, u):
        # Start as a small fold, catch air, then land on the live idle pose.
        size = .14 + .86*ease(u, 0., .38)
        rise = 7*(1-ease(u, 0., .50)) - 4*(ease(u, .20, .54)-ease(u, .54, 1.))
        flick = ease(u, .31, .60)-ease(u, .60, .97)
        p.setOpacity(ease(u, 0., .16))
        glider(p, LOGO_W/2, LOGO_H/2+rise, WINGSPAN*size, self.t, self.view.phase,
               .55*flick, docked=1., folded=1-ease(u, .17, .78), wake=ease(u, .42, .65))

    def paint_glass(self, p):
        p.save()
        rect = self.glass_rect()
        reading = bool(self.page) or self.readout.isVisible()
        material = self.backdrop.material
        p.setOpacity(ease(self.progress, 0., .33))
        if material == "liquid":
            if self.backdrop.frame.isNull():
                material = "clear"
            else:
                p.save()
                p.setClipPath(glass_path(rect))
                p.drawImage(14, 10, self.backdrop.frame)
                p.restore()
        if self.progress < .82:
            draw_shell(p, rect, material, reading)
        else:
            p.drawPixmap(0, 0, shell(self.width(), self.height(), self.devicePixelRatioF(),
                                     material, reading))
        p.restore()
