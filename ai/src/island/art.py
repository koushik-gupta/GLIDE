"""Vector artwork for the floating window. All coordinates are logical pixels."""
from functools import lru_cache
from math import cos, sin, pi

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (QBrush, QColor, QFont, QLinearGradient, QPainter, QPainterPath,
                           QPen, QPixmap, QRadialGradient)

MINT = "#89f7dc"
INK = "#f1f5ff"
MUTED = "#acb6cd"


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


def gradient(x, y, x2, y2, *colors):
    g = QLinearGradient(x, y, x2, y2)
    for i, color in enumerate(colors):
        g.setColorAt(i/(len(colors)-1), QColor(color))
    return g


def glow(p, x, y, radius, color, alpha):
    g = QRadialGradient(x, y, radius)
    g.setColorAt(0, rgba(color, alpha))
    g.setColorAt(.45, rgba(color, alpha*.42))
    g.setColorAt(1, rgba(color, 0))
    p.setPen(Qt.NoPen)
    p.setBrush(g)
    p.drawEllipse(QPointF(x, y), radius, radius)


def spark(p, x, y, r, color):
    shape = QPainterPath()
    shape.moveTo(x, y-r)
    for dx, dy in ((1, 0), (0, 1), (-1, 0), (0, -1)):
        shape.quadTo(x+(.15*dx+.15*dy)*r, y+(.15*dy-.15*dx)*r, x+r*dx, y+r*dy)
    p.fillPath(shape, color)


def wings(p, x, y, size):
    p.save()
    p.translate(x, y)
    p.scale(size/32, size/32)
    path = QPainterPath()
    path.moveTo(1, 17)
    path.cubicTo(9, 7, 17, 13, 31, 2)
    path.cubicTo(26, 13, 17, 20, 1, 17)
    path.moveTo(7, 21)
    path.cubicTo(16, 21, 22, 18, 26, 14)
    path.cubicTo(20, 27, 13, 28, 7, 21)
    p.fillPath(path, gradient(8, 7, 19, 27, "#d6fff8", "#6af3e0", "#9298ff"))
    p.restore()


def waveform(p, x, y, t, intensity):
    g = gradient(x, y, x+38, y, MINT, "#8ebaff", "#c499ff")
    p.setBrush(g)
    p.setPen(Qt.NoPen)
    for i in range(9):
        h = 4 + (5 + 19*intensity) * (.55 + .45*sin(4*t+i*1.73)) * sin((i+1)*pi/10)
        p.drawRoundedRect(QRectF(x+i*4.3, y-h/2, 2.4, h), 1.2, 1.2)


@lru_cache(maxsize=2)
def shell(w, h, dpr):
    pix = QPixmap(round(w*dpr), round(h*dpr))
    pix.setDevicePixelRatio(dpr)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing)
    rect = QRectF(14, 10, w-28, h-28)
    radius = min(30, rect.height()/2)
    p.setPen(Qt.NoPen)
    for n in range(13, 0, -1):
        p.setBrush(QColor(2, 4, 14, 3 + (13-n)//2))
        p.drawRoundedRect(rect.adjusted(-n, 4-n, n, n+4), radius+n, radius+n)
    body = QPainterPath()
    body.addRoundedRect(rect, radius, radius)
    p.fillPath(body, gradient(14, 10, w*.6, h, QColor(24, 34, 51, 234),
                              QColor(15, 19, 35, 244), QColor(17, 19, 34, 240)))
    p.setClipPath(body)
    glow(p, 20, 12, w*.58, "#30daca", 26)
    glow(p, w-50, h*.40, w*.58, "#825eff", 31)
    p.setClipping(False)
    p.setBrush(Qt.NoBrush)
    p.setPen(QPen(QBrush(gradient(80, 10, w-60, h, "#799f9f", "#404955", "#584d74")), 1))
    p.drawPath(body)
    p.end()
    return pix


@lru_cache(maxsize=4)
def artwork(dpr, core):
    """Layered filaments orbit a glass core and flow out toward both edges."""
    w, h = (164, 164) if core else (448, 202)
    pix = QPixmap(round(w*dpr), round(h*dpr))
    pix.setDevicePixelRatio(dpr)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing)
    p.translate(w/2, h/2)
    if core:
        draw_core(p, 3.)
    else:
        draw_sky(p, 3.)
    p.end()
    return pix


def draw_sky(p, t):
    glow(p, -35, -4, 129, "#12dfdc", 58)
    glow(p, 40, 9, 130, "#865aff", 78)
    for i in range(58):
        x, y = (i*107 % 412)-206, (i*i*43 % 157)-78
        spark(p, x, y, .8+(i%7 == 0)*1.4, rgba("#c9f8ff", 92+70*sin(t+i)))
    p.setBrush(Qt.NoBrush)
    for sign, tint in ((-1, "#6fffe6"), (1, "#bd9cff")):
        p.save()
        p.scale(sign, 1)
        for i in range(32):
            f = i/31
            path = QPainterPath()
            path.moveTo(34, (f-.5)*52)
            path.cubicTo(100, sin(t+f*2.2+sign)*56, 119, (f-.5)*111,
                         171, 9 + (f-.5)*19 + 8*sin(t+sign))
            path.cubicTo(205, 8 + (1-f)*8, 215, -35+f*66, 245, -14)
            p.setPen(QPen(rgba(tint, 14+47*(1-f)**3), .8))
            p.drawPath(path)
        p.restore()


def draw_core(p, t):
    globe = QRadialGradient(-15, -28, 102)
    for stop, c in ((0, "#327d98"), (.45, "#172d55"), (.72, "#10183a"), (1, "#8256bf")):
        globe.setColorAt(stop, QColor(c))
    p.setPen(Qt.NoPen)
    p.setBrush(globe)
    p.drawEllipse(QPointF(0, 0), 61, 61)
    p.setBrush(Qt.NoBrush)
    g = gradient(-59, -19, 55, 24, "#30edcd", "#bffff9", "#82bcff", "#9882ff", "#f0c1ff")
    for i in range(40):
        f = i/39
        path = QPainterPath()
        for j in range(101):
            a = j*pi/50
            radius = 62 + 6*sin(3*a+t+f*3.4) + 4*cos(2*a-f*4-t) + 4*f
            x, y = radius*cos(a), radius*sin(a)
            if j:
                path.lineTo(x, y)
            else:
                path.moveTo(x, y)
        p.setOpacity(.09 + .53*(1-f)**9)
        p.setPen(QPen(QBrush(g), 1.25))
        p.drawPath(path)
    p.setOpacity(1)
    for i in range(26):
        f = i/25
        path = QPainterPath(QPointF(-59, 11-23*f))
        path.cubicTo(-19, 53-42*f+7*sin(t), 22, -58+44*f+7*cos(t), 61, -5+21*f)
        p.setOpacity(.08+.22*f**6)
        p.setPen(QPen(QBrush(g), 1.1))
        p.drawPath(path)
    p.setOpacity(1)


def aurora(p, t, energy):
    # Rasterize the complex paths once per display scale.
    dpr = p.device().devicePixelRatioF()
    p.drawPixmap(-224, -101, artwork(dpr, False))
    p.save()
    p.setRenderHint(QPainter.SmoothPixmapTransform)
    scale = 1+.025*sin(t*1.7)+.09*energy
    p.scale(scale, scale)
    p.rotate(11*sin(t*.75))
    p.drawPixmap(-82, -82, artwork(dpr, True))
    p.restore()
    glow(p, 0, 0, 32+10*energy, "#85eaff", 110+45*energy)
    spark(p, -2, 1, 20, QColor("#f1ffff"))
    spark(p, 13, -13, 6, QColor(MINT))
    for side in (-1, 1):
        x, y = side*80*cos(t*.57), side*80*sin(t*.57)
        glow(p, x, y, 9, "#b5fbff", 130)
        p.setBrush(QColor("#e1ffff"))
        p.drawEllipse(QPointF(x, y), 1.8, 1.8)
