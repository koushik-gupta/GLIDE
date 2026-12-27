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
    return glass_path(QRectF(14, 10, w-28, h-28))


def glass_path(rect):
    path = QPainterPath()
    radius = min(36, rect.height()/2)
    path.addRoundedRect(rect, radius, radius)
    return path


@lru_cache(maxsize=3)
def shell(w, h, dpr, material, reading=False):
    pix = QPixmap(round(w*dpr), round(h*dpr))
    pix.setDevicePixelRatio(dpr)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing)
    draw_shell(p, QRectF(14, 10, w-28, h-28), material, reading)
    p.end()
    return pix


def draw_shell(p, rect, material, reading):
    path = glass_path(rect)
    radius = min(36, rect.height()/2)
    p.setPen(Qt.NoPen)
    # Cast shadow outside the material, so the centre stays translucent.
    p.save()
    outside = QPainterPath()
    outside.addRect(rect.adjusted(-14, -10, 14, 18))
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
    x, y = rect.left()+.5, rect.top()+.5
    right, bottom = rect.right()-.5, rect.bottom()-.5
    length = min(rect.width()*.19, (rect.width()-d)/2)
    p.drawArc(QRectF(x, y, d, d), 90*16, 69*16)
    p.drawLine(QPointF(x+radius, y), QPointF(x+radius+length, y))
    p.drawLine(QPointF(right-radius, bottom), QPointF(right-radius-.7*length, bottom))
    p.drawArc(QRectF(right-d, bottom-d, d, d), -90*16, 62*16)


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


def glider(p, x, y, width, t, phase, level, *, docked=0., bank=0., folded=0., wake=1.):
    """A tiny manta folded from one sheet. Keep the eyes legible at logo size."""
    p.save()
    p.translate(x, y + width*.025*sin(2*t))
    p.scale(width/144, width/144)
    thinking = (1-docked) if phase == "thinking" else 0.
    p.rotate(bank + (1-thinking)*2.8*sin(1.4*t) + thinking*8*sin(3*t))
    p.setPen(Qt.NoPen)
    lift = 6*sin(t*2) + level*12
    if folded:
        # The face stays round as the two folded wings swing out behind it.
        p.save()
        p.setPen(QPen(rgba("#10161b", 155*folded), 3.5))
        p.drawRoundedRect(QRectF(-27, -19, 54, 48), 24, 24)
        p.setPen(Qt.NoPen)
        p.scale(1-.72*folded, 1)
        lift -= 17*folded
    # The shadow follows the wing tips and fades as the glass takes over.
    if docked:
        silhouette = QPainterPath(QPointF(0, -20))
        for sign in (1, -1):
            silhouette.cubicTo(28*sign, -20, 46*sign, -14, 68*sign, -27-lift)
            silhouette.quadTo(75*sign, -30-lift, 71*sign, -23-lift)
            silhouette.quadTo(52*sign, 0, 48*sign, 15)
            silhouette.quadTo(47*sign, 20, 42*sign, 18)
            silhouette.lineTo(28*sign, 14)
            silhouette.quadTo(13*sign, 29, 0, 28)
            silhouette.lineTo(0, -20)
        p.save()
        for stroke, offset, alpha in ((13, 5, 22), (8, 3, 44), (3.5, 1, 155)):
            p.setPen(QPen(rgba("#10161b", alpha*docked), stroke, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.drawPath(silhouette.translated(0, offset))
        p.restore()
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
    if folded:
        p.restore()
    p.setBrush(QColor(INK))
    p.drawRoundedRect(QRectF(-27, -20, 54, 48), 24, 24)
    blink = max(.13, min(1., abs(t % 4.7-3.8)*9))
    blink *= wake
    gaze = thinking*3*sin(t*3) + (1-thinking)*1.3*sin(t*.88)
    eyes = {"review": "#00896d", "proposal": "#00896d", "error": "#ac3932"}
    p.setBrush(QColor(eyes.get(phase, "#121416")))
    for sign in (-1, 1):
        eye = 13 + 2*docked
        h = 3 if phase in ("paused", "lost") else eye*blink
        w = 7.5 + 1.5*docked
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


def draw_trail(p, x, y, t, level):
    p.save()
    p.translate(x, y)
    p.setRenderHint(QPainter.SmoothPixmapTransform)
    p.scale(1, .93+.08*cos(t*2)+.30*level)
    p.drawPixmap(-210, -55, trail(p.device().devicePixelRatioF()))
    p.restore()


# Logical pixels. Leave room for the shadow, wing lift and banking.
LOGO_W, LOGO_H = 112, 64
WINGSPAN = 98


def flight(p, origin, target, progress, t, phase, level):
    """Use one continuous, reversible path from the desktop to the panel."""
    docked = 1-progress
    lift = 4*progress*docked
    delta = target.x()-origin.x()
    x = origin.x()+delta*progress
    y = origin.y()*docked + target.y()*progress - 21*lift
    width = WINGSPAN + (134-WINGSPAN)*progress
    glider(p, x, y, width, t, phase, level*progress,
           docked=docked, bank=delta*.032*lift)


def listening_cue(p, t, level, preparing):
    """Keep the wake feedback inside the existing transparent dock."""
    p.save()
    p.translate(LOGO_W / 2, LOGO_H - 6)
    for i in range(-1 if preparing else -4, 2 if preparing else 5):
        wave = .5 + .5 * sin(10*t - i*1.15)
        half = .1 if preparing else .45 + (1 - abs(i)/5) * (1.55 + 1.65*min(1, max(0, level))) * wave
        x = i * (6 if preparing else 4.5)
        y = -2*wave if preparing else 0
        for color, width in ((QColor(8, 33, 36, 210), 4.2), (QColor(INK if preparing else LIVE), 2.5)):
            p.setPen(QPen(color, width, Qt.SolidLine, Qt.RoundCap))
            p.drawLine(QPointF(x, y-half), QPointF(x, y+half))
    p.restore()
