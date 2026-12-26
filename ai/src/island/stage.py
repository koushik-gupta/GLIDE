"""Synthetic movable lens demonstration. This mode never reads the desktop."""
from PySide6.QtCore import Signal, Qt, QPointF, QRectF
from PySide6.QtGui import QImage, QColor, QPainter, QPen
from PySide6.QtWidgets import QWidget

from .art import font


class Stage(QWidget):
    compare = Signal()

    def __init__(self):
        super().__init__()
        self.setWindowTitle("GLIDE  /  Lens test     •     Drag Glide across the lettering     •     B toggles bending")
        self.setFixedSize(860, 532)
        self.scene = QImage(self.size(), QImage.Format_RGB32)
        self.scene.fill(QColor("#10191e"))
        self.last = None
        p = QPainter(self.scene)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#185dc6"))
        p.drawEllipse(QPointF(146, 116), 233, 233)
        p.setBrush(QColor("#cb5029"))
        p.drawEllipse(QPointF(715, 506), 243, 243)
        p.setPen(QPen(QColor("#8de3ce"), 2))
        p.setBrush(Qt.NoBrush)
        for i in range(8):
            p.drawEllipse(QPointF(652, 25), 122+i*10, 122+i*10)
        p.translate(430, 266)
        p.rotate(-12)
        p.setFont(font(92, 800, -4))
        for i in range(-4, 5):
            p.setPen(QColor(255, 255, 241, 154 if i % 2 else 83))
            p.drawText(QRectF(-730, i*94-55, 1460, 110), Qt.AlignCenter, "Glide   Bend light   Glide")
        p.end()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_B and not event.isAutoRepeat():
            self.compare.emit()
        else:
            super().keyPressEvent(event)

    def release(self):
        # The application owns this window and closes it on exit.
        self.last = None

    def paintEvent(self, event):
        p = QPainter(self)
        p.drawImage(0, 0, self.scene)

    def unchanged(self, region):
        return self.last == self.mapFromGlobal(region.topLeft())

    def sample(self, window, region):
        local = region.translated(-self.mapToGlobal(self.rect().topLeft()))
        self.last = local.topLeft()
        if not self.rect().contains(local):
            return QImage()
        return self.scene.copy(local)
