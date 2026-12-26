"""Native floating GLIDE assistant. All Qt painting stays on the GUI thread."""
from collections import deque
from datetime import datetime
from time import monotonic

from PySide6.QtCore import Qt, QEvent, QTimer, QRectF, QPointF, QPropertyAnimation, QEasingCurve
from PySide6.QtGui import QPainter, QColor, QPen, QCursor, QGuiApplication, QPalette
from PySide6.QtWidgets import QWidget, QAbstractButton, QLineEdit, QTextEdit, QMenu, QApplication
from .art import LIVE, INK, MUTED, font, rgba, waveform, shell, flight, glider, outline
from . import platform_ui

W, H = 430, 340
CENTER = Qt.AlignCenter
LEFT = Qt.AlignLeft | Qt.AlignVCenter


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
    elif kind == "head":
        for sx in (-1, 1):
            for sy in (-1, 1):
                line(sx*8, sy*4, sx*8, sy*8, sx*4, sy*8)
        p.drawEllipse(QPointF(0, -1), 3.2, 4)
    elif kind == "hand":
        line(-4, 6, -9, 0, -7, -2, -4, 0, -4, -7, -2, -7, -2, -2,
             -2, -9, 1, -9, 1, -2, 1, -7, 4, -7, 4, 0, 4, -4, 7, -4, 7, 3, 4, 8, -2, 8, -4, 6)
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


class Island(QWidget):
    def __init__(self, link, *, preview=False, liquid=False, stage=None):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setWindowTitle("GLIDE Assistant")
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.link = link
        self.preview = preview
        self.lens_demo = stage is not None
        self.view = link.view
        self.collapsed = False
        self.drag = None
        self.dragged = False
        self.page = ""
        self.energy = 0.
        self.t = 0.
        self.log = deque(maxlen=30)
        self.last_event = ""
        self.until = 0.
        self.setMouseTracking(True)
        self.hovered = False
        self.mouse_held = False
        self.backdrop = None
        self.resize(W+28, H+28)
        self.body = QWidget(self)
        self.body.setGeometry(14, 10, W, H)
        self.body.setAttribute(Qt.WA_NoSystemBackground)
        self.more = Button(self.body, "more", "Glide menu", self.open_menu, W-57, 14, 36)
        self.menu = QMenu(self)
        self.menu.setStyleSheet("""
            QMenu {background:#242727; color:#fafaf7; padding:6px; border:1px solid #515453;}
            QMenu::item {padding:8px 22px; border-radius:7px;}
            QMenu::item:selected {background:#404342;}
            QMenu::separator {background:#555857; height:1px; margin:5px;}
        """)
        self.menu.addAction("Recent activity", self.toggle_history)
        self.menu.addAction("Keyboard shortcuts", self.toggle_help)
        self.menu.addAction("Collapse to island", self.toggle)
        self.menu.addSeparator()
        self.menu.addAction("Quit Glide", self.close)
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
        self.anim = QPropertyAnimation(self, b"geometry", self)
        self.anim.setDuration(220)
        self.anim.setEasingCurve(QEasingCurve.OutCubic)
        self.anim.finished.connect(self.sync)
        self.outside = QTimer(self)
        self.outside.timeout.connect(self.check_outside)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(50)
        area = QGuiApplication.primaryScreen().availableGeometry()
        self.move(area.center().x()-self.width()//2, area.top()+6)
        self.anchor = self.geometry().center().x()
        self.backdrop = platform_ui.create_backdrop(self, liquid, stage)
        self.destroyed.connect(self.backdrop.close)
        if stage is not None:
            stage.compare.connect(self.toggle_lens)
        self.sync()

    def refresh_button(self):
        glyph = "send" if self.edit.text().strip() else "mic"
        if self.view.phase in ("speaking", "thinking", "review", "proposal"):
            glyph = "stop"
        self.primary.configure(glyph, {"send": "Review message", "mic": "Ask with voice  ·  A",
                                       "stop": "Cancel or stop speech  ·  X"}[glyph])

    def post(self, key, text=""):
        # Check against what the user actually saw, even between timer ticks.
        return self.link.post(key, text, shown=self.view.identity)

    def submit(self):
        if self.page:
            return
        if self.view.phase in ("speaking", "thinking", "review", "proposal"):
            self.post(88)
        elif self.view.phase in ("idle", "reply") and self.view.ready and self.view.assistant:
            text = self.edit.text().strip()
            if self.post(0 if text else 65, text):
                self.edit.clear()
                self.edit.clearFocus()

    def sync(self):
        self.body.setVisible(not self.collapsed and not self.anim.state().value)
        if not self.collapsed and QApplication.platformName() == "windows" and not self.outside.isActive():
            self.mouse_held = platform_ui.mouse_down()
            self.outside.start(16)
        v = self.view
        reading = bool(self.page) or v.phase in ("reply", "speaking", "review", "proposal", "error")
        self.readout.setVisible(reading)
        editing = not self.page and v.phase in ("idle", "reply") and v.assistant and v.ready
        self.edit.setVisible(editing)
        self.primary.setVisible(editing or (not self.page and v.phase in ("speaking", "thinking", "review", "proposal")))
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
                        "Enter    Send          Y    Confirm action\n\nX    Cancel or stop speech       Q    Quit\n\n/    Type a request     Esc    Back or collapse")
            else:
                text = v.detail
                if v.phase == "proposal":
                    text = v.detail.capitalize() + "\n\nPress Y to approve or X to cancel."
                    if v.detail in ("click", "double click", "right click", "hold"):
                        text += " Aim first. This uses your current cursor position."
            if self.readout.toPlainText() != text:
                self.readout.setPlainText(text)

    def toggle_history(self):
        self.page = "" if self.page else "activity"
        self.sync()
        self.update()

    def toggle_help(self):
        self.page = "" if self.page == "keys" else "keys"
        self.sync()
        self.update()

    def open_menu(self):
        if self.page:
            self.toggle_history()
        else:
            point = self.more.mapToGlobal(self.more.rect().bottomRight())
            point.setX(point.x() - self.menu.sizeHint().width())
            self.menu.popup(point)

    def showEvent(self, event):
        super().showEvent(event)
        QTimer.singleShot(0, self, self.place_glass)

    def place_glass(self):
        if self.backdrop:
            self.backdrop.place(self)

    def moveEvent(self, event):
        super().moveEvent(event)
        self.place_glass()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.place_glass()

    def hideEvent(self, event):
        self.backdrop.hide()
        super().hideEvent(event)

    def dismiss(self):
        if (self.isVisible() and not self.collapsed and self.drag is None
                and QApplication.activePopupWidget() is None):
            self.toggle()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.ActivationChange and hasattr(self, "menu"):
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

    def compact_text(self):
        v = self.view
        if v.phase in ("review", "proposal", "error", "listening", "thinking", "speaking", "starting"):
            return {"review": "Review request", "proposal": "Review action",
                    "error": "Session stopped"}.get(v.phase, v.phase.capitalize())
        if self.until > monotonic():
            return self.last_event
        if self.hovered or v.status not in ("tracking", "paused"):
            return v.mode.title()+" · "+v.status.capitalize()
        return ""

    def reshape(self):
        if self.collapsed:
            title = self.compact_text()
            width = min(346, 162+max(72, len(title)*8)) if title else 178
            w, h = width+28, 90
        else:
            w, h = W+28, H+28
        if self.anim.state().value and self.anim.endValue().width() == w:
            return
        if self.width() == w and not self.anim.state().value:
            return
        self.anim.stop()
        area = self.screen().availableGeometry()
        rect = self.geometry()
        rect.setRect(max(area.left(), min(self.anchor-(w-1)//2, area.right()-w+1)),
                     max(area.top(), min(rect.y(), area.bottom()-h+1)), w, h)
        self.anim.setStartValue(self.geometry())
        self.anim.setEndValue(rect)
        self.anim.start()

    def toggle(self):
        self.collapsed = not self.collapsed
        self.hovered = False
        self.body.hide()
        if self.collapsed:
            self.page = ""
            self.outside.stop()
            self.edit.clearFocus()
            self.setCursor(Qt.PointingHandCursor)
        else:
            self.unsetCursor()
        self.reshape()

    def enterEvent(self, event):
        if self.collapsed:
            self.hovered = True
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.hovered = False
        super().leaveEvent(event)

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
        self.t = monotonic() * .86
        self.energy += (v.level-self.energy)*.36
        if (old.mode, old.status) != (v.mode, v.status):
            self.record(v.mode.title()+"  ·  "+v.status.capitalize())
        if v.event != old.event and v.message:
            self.record(v.message.capitalize())
        if (v.identity, v.ready, v.assistant) != (old.identity, old.ready, old.assistant):
            if v.phase in ("listening", "review", "proposal", "reply", "speaking", "error"):
                self.page = ""
                if self.collapsed and v.phase in ("review", "proposal", "error"):
                    self.toggle()
            if old.phase != v.phase and v.phase not in ("starting", "idle"):
                self.record(v.phase.capitalize())
            self.sync()
        if self.collapsed and self.drag is None:
            self.reshape()
        if self.backdrop.material == "liquid":
            self.place_glass()
        self.update()

    def mousePressEvent(self, event):
        if not outline(self.width(), self.height()).contains(event.position()):
            self.dismiss()
        elif event.button() == Qt.LeftButton and (self.collapsed or event.position().y() < 75):
            self.drag = event.globalPosition().toPoint()-self.pos()
            self.dragged = False

    def mouseMoveEvent(self, event):
        if self.drag is not None and not self.anim.state().value:
            pos = event.globalPosition().toPoint()-self.drag
            if self.dragged or (pos-self.pos()).manhattanLength() > 4:
                self.dragged = True
                area = self.screen().availableGeometry()
                self.move(max(area.left(), min(pos.x(), area.right()-self.width()+1)),
                          max(area.top(), min(pos.y(), area.bottom()-self.height()+1)))
                self.anchor = self.geometry().center().x()

    def mouseReleaseEvent(self, event):
        if self.drag is not None and not self.dragged and self.collapsed:
            self.toggle()
        self.drag = None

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
        elif k == Qt.Key_Escape:
            if self.edit.hasFocus():
                self.edit.clearFocus()
            elif self.page:
                self.toggle_history()
            else:
                self.toggle()
        elif k == Qt.Key_Slash and self.edit.isVisible():
            self.edit.setFocus()
        elif k == Qt.Key_Q:
            self.close()
        elif k == Qt.Key_A and self.view.ready and self.view.assistant:
            self.post(65)
        elif k == Qt.Key_C:
            self.post(67)
        elif k == Qt.Key_X:
            self.post(88)
        elif not self.page and not self.collapsed and not self.anim.state().value:
            if k == Qt.Key_Y and self.view.phase == "proposal":
                self.post(89)
            elif k in (Qt.Key_Return, Qt.Key_Enter) and self.view.phase == "review":
                self.post(13)

    def closeEvent(self, event):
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
        reading = not self.collapsed and (bool(self.page) or self.readout.isVisible())
        p.setCompositionMode(QPainter.CompositionMode_SourceOver)
        material = self.backdrop.material
        if material == "liquid":
            if self.backdrop.frame.isNull():
                material = "clear"
            else:
                p.save()
                p.setClipPath(outline(self.width(), self.height()))
                p.drawImage(14, 10, self.backdrop.frame)
                p.restore()
        p.drawPixmap(0, 0, shell(self.width(), self.height(), self.devicePixelRatioF(),
                                  material, reading))
        p.translate(14, 10)
        v = self.view
        phase = v.phase
        tint = {"paused": "#f0ca85", "lost": "#ff9f90"}.get(v.status, LIVE)
        if self.collapsed or self.anim.state().value:
            w, y = self.width()-28, (self.height()-28)/2
            title = self.compact_text()
            mood = v.status if phase in ("idle", "reply") else phase
            # Keep the same companion in flight throughout the size transition.
            opening = (self.height()-90)/(H+28-90)
            glider(p, 42+(W/2-42)*opening, 31+89*opening, 52+82*opening,
                   self.t, mood, self.energy)
            p.setOpacity(max(0, 1-opening*5))
            if title and w > 208:
                label(p, title, 82, y, w-162, 14, INK, weight=600)
                waveform(p, w-71, y, self.t, self.energy, mood)
            else:
                waveform(p, 76, y, self.t, self.energy, mood)
                icon(p, v.mode, w-32, y, MUTED)
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(tint))
                p.drawEllipse(QPointF(w-20, y-9), 3, 3)
            return

        titles = {"keys": "Keyboard shortcuts", "activity": "Recent activity", "reply": "Glide",
                  "review": "Review your request", "speaking": "Speaking", "proposal": "Review action",
                  "error": "Session stopped"}
        title = titles.get(self.page or phase, "Glide")
        label(p, title, 28, 33, W-105, 19, INK, weight=600, spacing=-.5)
        if title == "Glide":
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(tint))
            p.drawEllipse(QPointF(98, 33), 3, 3)
            state = v.mode.title()+" · "+v.status.capitalize()
            if phase == "idle" and self.until > monotonic() and self.last_event:
                state = self.last_event
            label(p, state, 110, 33, 177 if self.preview else 253, 12, MUTED)
        if self.preview:
            badge = "PREVIEW"
            if self.lens_demo:
                badge = "LENS" if self.backdrop.bend else "BLUR"
            label(p, badge, W-138, 33, 77, 10, MUTED, spacing=1.2)
        if self.page or phase == "error":
            return
        if phase in ("starting", "idle", "listening", "thinking"):
            flight(p, W/2, 120, self.t, phase, self.energy)
            title = {"starting": "Getting ready…", "idle": "How can I help?" if v.assistant else "Glide is ready",
                     "listening": "Listening…", "thinking": "Thinking…"}[phase]
            prompt = "Say “Hey Glide” or press A to talk" if v.assistant else "Local commands are available"
            sub = {"starting": "Starting local voice recognition",
                   "idle": "Press A to simulate voice or type below" if self.preview else prompt,
                   "listening": v.detail, "thinking": "Waiting for your assistant"}[phase]
            label(p, title, 12, 195, W-24, 27, INK, CENTER, 600, -.75)
            label(p, sub, 15, 226, W-30, 14, MUTED, CENTER)
        elif phase == "speaking":
            waveform(p, W-207 if self.preview else W-130, 32, self.t, .9, phase)

        p.setBrush(rgba("#0d1720", 101))
        p.setPen(QPen(rgba("#ffffff", 125 if self.edit.hasFocus() else 48), 1.1))
        p.drawRoundedRect(QRectF(20, 255, W-40, 64), 32, 32)
        if phase in ("listening", "starting"):
            waveform(p, W/2-24, 287, self.t, self.energy, phase)
        elif not (v.ready and v.assistant) or phase in ("thinking", "speaking", "review", "proposal"):
            instruction = {"review": "Enter to simulate" if self.preview else "Enter to send to Groq",
                           "proposal": "Y to confirm", "thinking": "X to cancel",
                           "speaking": "X to stop speech"}.get(phase, "Say “hand mode” or “head mode”")
            label(p, instruction, 43, 287, 253, 14, INK)
            if phase in ("review", "proposal"):
                seconds = max(0, int(v.expiry/1000-monotonic()+1))
                label(p, f"{seconds}s", 300, 287, 42, 13, MUTED, Qt.AlignRight | Qt.AlignVCenter)
