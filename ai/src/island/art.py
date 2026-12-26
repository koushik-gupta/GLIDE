"""Monochrome glass, folded glider and reactive audio marks in logical pixels."""
from functools import lru_cache
from math import cos, sin, pi

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen, QPixmap

INK = "#fafaf7"
MUTED = "#edf3f4"
LIVE = "#a4e5bf"


def rgba(color, opacity):
    c = QColor(color)
    c.setAlpha(int(opacity))
    return c


def font(size, weight=500, spacing=0):
    f = QFont()
    f.setFamilies(["Segoe UI Variable", "Segoe UI", "Inter", "Open Sans", "DejaVu Sans"])
    f.setPixelSize(size)
    f.setWeight(QFont.Weight(weight))
    f.setLetterSpacing(QFont.AbsoluteSpacing, spacing)
    return f


def outline(w, h):
    path = QPainterPath()
    radius = min(36, (h-28)/2)
    path.addRoundedRect(QRectF(14, 10, w-28, h-28), radius, radius)
    return path


@lru_cache(maxsize=3)
def shell(w, h, dpr, material, reading=False):
    pix = QPixmap(round(w*dpr), round(h*dpr))
    pix.setDevicePixelRatio(dpr)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing)
    path = outline(w, h)
    rect = path.boundingRect()
    radius = min(36, rect.height()/2)
    p.setPen(Qt.NoPen)
    # Cast shadow outside the material, so the centre stays translucent.
    p.save()
    outside = QPainterPath()
    outside.addRect(QRectF(0, 0, w, h))
    p.setClipPath(outside.subtracted(path))
    for n in range(12, 0, -1):
        p.setBrush(QColor(5, 7, 9, 4 + (12-n)//2))
        p.drawRoundedRect(rect.adjusted(-n, 4-n, n, n+4), radius+n, radius+n)
    p.restore()
    # Preserve the desktop's colour. Only the text-heavy views need more shade.
    alpha = {"solid": 255, "glass": 104, "clear": 132, "liquid": 82}[material]
    p.fillPath(path, QColor(9, 20, 29, max(alpha, 165) if reading else alpha))
    # Inner bevel and two opposing glints. No painted colour washes.
    p.setBrush(Qt.NoBrush)
    for inset, opacity, thickness in ((4, 10, 5), (1.6, 27, 1), (.55, 114, 1.1)):
        p.setPen(QPen(QColor(255, 255, 255, opacity), thickness))
        p.drawRoundedRect(rect.adjusted(inset, inset, -inset, -inset),
                          radius-inset, radius-inset)
    p.setPen(QPen(QColor(255, 255, 255, 195), 1.25, Qt.SolidLine, Qt.RoundCap))
    d = radius*2-1
    p.drawArc(QRectF(14.5, 10.5, d, d), 90*16, 69*16)
    p.drawLine(QPointF(14+radius, 10.5), QPointF(14+radius+rect.width()*.19, 10.5))
    p.drawLine(QPointF(w-14-radius, h-18.5), QPointF(w-14-radius-rect.width()*.13, h-18.5))
    p.drawArc(QRectF(w-14.5-d, h-18.5-d, d, d), -90*16, 62*16)
    p.end()
    return pix


def waveform(p, x, y, t, intensity, phase):
    p.setBrush(QColor(INK))
    p.setPen(Qt.NoPen)
    for i in range(11):
        beat = (.55+.45*sin(6*t+i*1.96)) * sin((i+1)*pi/12)
        power = .9 if phase == "speaking" else intensity
        h = 3+(9+21*power)*beat
        if phase in ("thinking", "starting"):
            h = 3+14*max(0, sin(t*5-i*.57))**4
        if phase == "paused" or phase == "lost":
            h = 3
        p.drawRoundedRect(QRectF(x+i*4.5, y-h/2, 2.8, h), 1.4, 1.4)


def glider(p, x, y, width, t, phase, level):
    """A tiny manta folded from one sheet. Keep the eyes legible at logo size."""
    p.save()
    p.translate(x, y + width*.025*sin(2*t))
    p.scale(width/144, width/144)
    p.rotate(2.8*sin(1.4*t) if phase != "thinking" else 8*sin(3*t))
    p.setPen(Qt.NoPen)
    lift = 6*sin(t*2) + level*12
    # Underwings, folds and the body share endpoints.
    for side in (-1, 1):
        p.save()
        p.scale(side, 1)
        underside = QPainterPath(QPointF(12, -10))
        underside.lineTo(71, -25-lift)
        underside.quadTo(52, 0, 48, 15)
        underside.quadTo(47, 20, 42, 18)
        underside.lineTo(12, 8)
        p.fillPath(underside, QColor("#a3a7a6"))
        fold = QPainterPath(QPointF(16, 12))
        fold.lineTo(44, 18)
        fold.lineTo(35, 1)
        p.fillPath(fold, QColor("#707576"))
        wing = QPainterPath(QPointF(0, -20))
        wing.cubicTo(28, -20, 46, -14, 68, -27-lift)
        wing.quadTo(75, -30-lift, 71, -23-lift)
        wing.cubicTo(57, -4, 43, -1, 28, 16)
        wing.quadTo(13, 29, 0, 28)
        p.fillPath(wing, QColor(INK))
        p.restore()
    p.setBrush(QColor(INK))
    p.drawRoundedRect(QRectF(-27, -20, 54, 48), 24, 24)
    blink = max(.13, min(1., abs(t % 4.7-3.8)*9))
    gaze = 3*sin(t*3) if phase == "thinking" else 1.3*sin(t*.88)
    p.setBrush(QColor("#121416"))
    for sign in (-1, 1):
        eye = 16 if width < 90 else 13
        h = 3 if phase in ("paused", "lost") else eye*blink
        w = 9 if width < 90 else 7.5
        p.drawRoundedRect(QRectF(sign*12+gaze-w/2, 3-h/2, w, h), w/2, w/2)
    p.restore()


@lru_cache(maxsize=4)
def trail(dpr):
    """A fine halftone wake, rasterized once per display scale."""
    pix = QPixmap(round(420*dpr), round(110*dpr))
    pix.setDevicePixelRatio(dpr)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    for side in (-1, 1):
        for i in range(31):
            f = i/30
            for row in range(-6, 7):
                size = (.5+.7*(1-abs(row)/7))*sin(pi*f)**.55
                if size < .3:
                    continue
                x = 210+side*(53+5*i)
                y = 55+sin(2*pi*f+side*.8)*13+row*(1.7+2.4*sin(f*pi)**2)
                p.setBrush(QColor(240, 245, 245, 138-abs(row)*15))
                p.drawEllipse(QPointF(x, y), size, size)
    p.end()
    return pix


def flight(p, x, y, t, phase, level):
    p.save()
    p.translate(x, y)
    p.setRenderHint(QPainter.SmoothPixmapTransform)
    p.scale(1, .93+.08*cos(t*2)+.30*level)
    p.drawPixmap(-210, -55, trail(p.device().devicePixelRatioF()))
    p.restore()
    glider(p, x, y, 134, t, phase, level)


LOGO_W, LOGO_H = 64, 40


@lru_cache(maxsize=3)
def logo_art(dpr):
    """Keep a dark contour under the white wings on light desktops."""
    def canvas():
        pix = QPixmap(round(LOGO_W*dpr), round(LOGO_H*dpr))
        pix.setDevicePixelRatio(dpr)
        pix.fill(Qt.transparent)
        return pix

    mark = canvas()
    p = QPainter(mark)
    p.setRenderHint(QPainter.Antialiasing)
    glider(p, LOGO_W/2, LOGO_H/2-1, 53, 0., "idle", 0.)
    p.end()
    ink = mark.copy()
    p = QPainter(ink)
    p.setCompositionMode(QPainter.CompositionMode_SourceIn)
    p.fillRect(ink.rect(), QColor("#10161b"))
    p.end()
    result = canvas()
    p = QPainter(result)
    for radius, offset, opacity in ((3, 3, .045), (2, 2, .08), (1.25, .35, .41)):
        p.setOpacity(opacity)
        for i in range(12):
            angle = i*pi/6
            p.drawPixmap(QPointF(radius*cos(angle), offset+radius*sin(angle)), ink)
    p.setOpacity(1)
    p.drawPixmap(0, 0, mark)
    p.end()
    return result


def logo(p, phase):
    p.drawPixmap(0, 0, logo_art(p.device().devicePixelRatioF()))
    if phase in ("review", "proposal", "error"):
        # A small, steady eye tint is the only cue while the panel is closed.
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#ac3932" if phase == "error" else "#00896d"))
        for x in (27.6, 36.4):
            p.drawRoundedRect(QRectF(x-1.65, 17.1, 3.3, 6), 1.65, 1.65)
