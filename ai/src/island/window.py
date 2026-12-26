"""Native floating GLIDE assistant. All Qt painting stays on the GUI thread."""
from collections import deque
from datetime import datetime
from time import monotonic

from PySide6.QtCore import Qt, QTimer, QRectF, QPointF, QPropertyAnimation, QEasingCurve
from PySide6.QtGui import QPainter, QColor, QPen, QBrush, QGuiApplication
from PySide6.QtWidgets import (QWidget, QAbstractButton, QLineEdit, QTextEdit)
from .art import MINT, INK, MUTED, font, rgba, gradient, wings, waveform, shell, aurora

W, H = 448, 446
CENTER = Qt.AlignCenter
LEFT = Qt.AlignLeft | Qt.AlignVCenter


def label(p, text, x, y, width, size=13, color=INK, align=LEFT, weight=500, spacing=0):
    p.setFont(font(size, weight, spacing))
    p.setPen(QColor(color))
    visible = p.fontMetrics().elidedText(text, Qt.ElideRight, int(width))
    p.drawText(QRectF(x, y-16, width, 32), align, visible)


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
    elif kind == "history":
        p.drawArc(QRectF(-7, -7, 14, 14), 200*16, 307*16)
        line(-8, -7, -8, -2, -3, -2)
        line(0, -4, 0, 0, 3, 2)
    elif kind == "back":
        line(4, -6, -2, 0, 4, 6)
    elif kind == "collapse":
        line(-6, 2, 6, 2)
    elif kind == "expand":
        line(-5, -2, 0, 3, 5, -2)
    elif kind == "close":
        line(-5, -5, 5, 5)
        line(-5, 5, 5, -5)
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
    elif kind == "keyboard":
        p.drawRoundedRect(QRectF(-9, -6, 18, 12), 2, 2)
        for i in range(-6, 7, 3):
            p.drawPoint(QPointF(i, -2))
        line(-4, 2, 4, 2)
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
            p.setBrush(gradient(0, 0, self.width(), self.width(), "#b3fff2", "#6fe6d4")
                       if accent else rgba("#ffffff", 35))
            p.drawEllipse(QPointF(center, center), center-1, center-1)
        icon(p, self.glyph, center, center, "#0a2932" if accent else INK if self.underMouse() else MUTED)


class Island(QWidget):
    def __init__(self, link, *, preview=False):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setWindowTitle("GLIDE Assistant")
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.link = link
        self.preview = preview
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
        self.resize(W+28, H+28)
        self.body = QWidget(self)
        self.body.setGeometry(14, 10, W, H)
        self.body.setAttribute(Qt.WA_NoSystemBackground)
        self.body.setStyleSheet("QToolTip {color: white; background: #20283b; border: 0; padding: 6px;}")
        self.history = Button(self.body, "history", "Recent activity", self.toggle_history, 318, 15)
        Button(self.body, "collapse", "Collapse to island", self.toggle, 356, 15)
        Button(self.body, "close", "Quit GLIDE", self.close, 394, 15)
        self.help = Button(self.body, "keyboard", "Keyboard shortcuts", self.toggle_help, 393, 399)
        self.edit = QLineEdit(self.body)
        self.edit.setFocusPolicy(Qt.ClickFocus)
        self.edit.setGeometry(38, 328, 320, 44)
        self.edit.setMaxLength(4000)
        self.edit.setFont(font(15))
        self.edit.setPlaceholderText("Ask Glide anything…")
        self.edit.setAccessibleName("Type a question or request")
        self.edit.setStyleSheet("background: transparent; color: #f2faff; border: 0; selection-background-color: #365d70;")
        self.edit.textChanged.connect(self.refresh_button)
        self.edit.returnPressed.connect(self.submit)
        self.setFocusPolicy(Qt.StrongFocus)
        self.primary = Button(self.body, "mic", "Ask with voice  ·  A", self.submit, 371, 329, 42)
        self.readout = QTextEdit(self.body)
        self.readout.setGeometry(29, 119, 393, 201)
        self.readout.setReadOnly(True)
        self.readout.setFocusPolicy(Qt.NoFocus)
        self.readout.setFont(font(15))
        self.readout.setStyleSheet("""
            QTextEdit {border: none; background: transparent; color: #e0e6f8; selection-background-color: #384e6a;}
            QScrollBar:vertical {width: 5px; background: transparent;}
            QScrollBar::handle:vertical {background: #596983; border-radius: 2px; min-height: 24px;}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {height:0;}
        """)
        self.readout.viewport().setAutoFillBackground(False)
        self.anim = QPropertyAnimation(self, b"geometry", self)
        self.anim.setDuration(220)
        self.anim.setEasingCurve(QEasingCurve.OutCubic)
        self.anim.finished.connect(self.sync)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(60)
        area = QGuiApplication.primaryScreen().availableGeometry()
        self.move(area.center().x()-self.width()//2, area.top()+6)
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
        v = self.view
        reading = bool(self.page) or v.phase in ("reply", "speaking", "review", "proposal", "error")
        self.readout.setVisible(reading)
        editing = not self.page and v.phase in ("idle", "reply") and v.assistant and v.ready
        self.edit.setVisible(editing)
        self.primary.setVisible(editing or (not self.page and v.phase in ("speaking", "thinking", "review", "proposal")))
        self.history.configure("back" if self.page else "history", "Back" if self.page else "Recent activity")
        self.refresh_button()
        if reading:
            self.readout.setGeometry(29, 116, 393, 260 if self.page else 192)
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

    def toggle(self):
        self.anim.stop()
        self.collapsed = not self.collapsed
        self.body.hide()
        area = self.screen().availableGeometry()
        w, h = (344, 86) if self.collapsed else (W+28, H+28)
        rect = self.geometry()
        rect.setRect(max(area.left(), min(rect.center().x()-w//2, area.right()-w+1)),
                     max(area.top(), min(rect.y(), area.bottom()-h+1)), w, h)
        self.anim.setStartValue(self.geometry())
        self.anim.setEndValue(rect)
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
        self.t = monotonic() * .86
        self.energy += (v.level-self.energy)*.36
        if (old.mode, old.status) != (v.mode, v.status):
            self.record(v.mode.title()+"  ·  "+v.status.capitalize())
        if v.event != old.event and v.message:
            self.record(v.message.capitalize())
        if (v.identity, v.ready, v.assistant) != (old.identity, old.ready, old.assistant):
            if v.phase in ("listening", "review", "proposal", "reply", "speaking", "error"):
                self.page = ""
                if self.collapsed:
                    self.toggle()
            if old.phase != v.phase and v.phase not in ("starting", "idle"):
                self.record(v.phase.capitalize())
            self.sync()
        self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and (self.collapsed or event.position().y() < 75):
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

    def mouseReleaseEvent(self, event):
        if self.drag is not None and not self.dragged and self.collapsed:
            self.toggle()
        self.drag = None

    def keyPressEvent(self, event):
        if event.isAutoRepeat() or event.modifiers() & (Qt.ControlModifier | Qt.AltModifier):
            return
        k = event.key()
        if k == Qt.Key_Escape:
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
        self.link.stop.set()
        self.timer.stop()
        super().closeEvent(event)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.drawPixmap(0, 0, shell(self.width(), self.height(), self.devicePixelRatioF()))
        p.translate(14, 10)
        v = self.view
        tint = {"paused": "#ffcd8a", "lost": "#ff998d"}.get(v.status, MINT)
        live = monotonic() < self.until and not self.page
        if self.anim.state().value or self.collapsed:
            w = self.width()-28
            wings(p, 19, 14, 32)
            mode = v.mode.title()+" · "+v.status.capitalize() if v.phase in ("idle", "reply") else v.phase.capitalize()
            if self.preview:
                mode = "Demo · " + mode
            label(p, self.last_event if live else mode, 63, 29, w-167, 14, INK, weight=600)
            waveform(p, w-93, 29, self.t, self.energy)
            icon(p, "expand", w-26, 29, MUTED)
            return
        wings(p, 23, 18, 31)
        label(p, "GLIDE", 62, 32, 84, 15, INK, weight=700, spacing=2.4)
        if self.preview:
            label(p, "PREVIEW", 147, 32, 92, 10, MINT, spacing=1.4)
        phase = v.phase
        if not self.page and phase in ("starting", "idle", "listening", "thinking"):
            p.save()
            p.translate(W/2, 146)
            aurora(p, self.t, self.energy)
            p.restore()
            title = {"starting": "Getting ready…", "idle": "How can I help?" if v.assistant else "Glide is ready",
                     "listening": "Listening…", "thinking": "Thinking…"}[phase]
            prompt = "Say “Hey Glide” or press A to talk" if v.assistant else "Local commands are available"
            sub = {"starting": "Starting local voice recognition",
                   "idle": "Press A to simulate voice or type below" if self.preview else prompt,
                   "listening": v.detail,
                   "thinking": "Waiting for your assistant"}[phase]
            label(p, title, 12, 253, W-24, 27, INK, CENTER, 600, -.65)
            label(p, sub, 15, 289, W-30, 14, MUTED, CENTER)
        else:
            title = {"keys": "Keyboard shortcuts", "activity": "Recent activity", "reply": "Glide",
                     "review": "Review your request", "speaking": "Speaking", "proposal": "Review action",
                     "error": "Session stopped"}[self.page or phase]
            label(p, title, 30, 88, W-58, 22, INK, weight=600)
            if phase == "speaking" and not self.page:
                waveform(p, W-76, 88, self.t, .9)
        if not self.page and phase != "error":
            input_rect = QRectF(23, 321, 402, 58)
            p.setBrush(rgba("#abbcff", 14))
            p.setPen(QPen(QBrush(gradient(24, 320, 424, 375,
                "#648d95" if self.edit.hasFocus() else "#435565", "#544d70")), 1.2))
            p.drawRoundedRect(input_rect, 21, 21)
            if phase in ("listening", "starting"):
                waveform(p, 203, 349, self.t, self.energy)
            elif not (v.ready and v.assistant) or phase in ("thinking", "speaking", "review", "proposal"):
                instruction = {"review": "Enter to simulate" if self.preview else "Enter to send to Groq", "proposal": "Y to confirm",
                               "thinking": "X to cancel", "speaking": "X to stop speech"}.get(phase,
                               "Say “hand mode” or “head mode”")
                label(p, instruction, 42, 350, 280, 14, MINT)
                if phase in ("review", "proposal"):
                    seconds = max(0, int(v.expiry/1000-monotonic()+1))
                    label(p, f"{seconds}s", 315, 350, 42, 13, MUTED, Qt.AlignRight | Qt.AlignVCenter)
        p.setPen(QPen(rgba("#ccdfff", 26), 1))
        p.drawLine(24, 395, W-24, 395)
        icon(p, v.mode, 35, 415, MUTED)
        label(p, v.mode.title(), 53, 415, 58, 13, INK, weight=600)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(tint))
        p.drawEllipse(QPointF(114, 415), 3.4, 3.4)
        label(p, v.status.capitalize(), 126, 415, 115, 13, tint)
        if live:
            label(p, self.last_event, 227, 415, 153, 12, MUTED, Qt.AlignRight | Qt.AlignVCenter)
        else:
            for left, width, text in ((254, 43, "Ctrl"), (302, 49, "Shift"), (356, 25, "G")):
                p.setBrush(rgba("#ffffff", 12))
                p.setPen(QPen(rgba("#ffffff", 24), 1))
                p.drawRoundedRect(QRectF(left, 404, width, 22), 6, 6)
                label(p, text, left, 415, width, 11, MUTED, CENTER, 600)
