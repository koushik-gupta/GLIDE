"""Local optical pass for GLIDE's glass. The foreground never goes through it.

Adapted from the rounded lens in the supplied Code Boss liquid-glass.html
(https://codeboss.app/tools/liquid-glass/). Dimensions are logical pixels.
"""
from functools import lru_cache

import cv2
import numpy as np
from PySide6.QtCore import QRect
from PySide6.QtGui import QImage

from .art import outline


@lru_cache(maxsize=2)
def displacement(width, height, radius):
    """Return signed, inward offsets. The middle of the lens is undisturbed."""
    y, x = np.ogrid[:height, :width]
    r = min(radius, width / 2, height / 2)
    dx = np.abs(x.astype(np.float32) + .5 - width / 2) - (width / 2 - r)
    dy = np.abs(y.astype(np.float32) + .5 - height / 2) - (height / 2 - r)
    distance = (np.hypot(np.maximum(dx, 0), np.maximum(dy, 0))
                + np.minimum(np.maximum(dx, dy), 0) - r)
    gy, gx = np.gradient(distance)
    norm = np.maximum(np.hypot(gx, gy), 1e-6)
    t = np.clip(1 + distance / 25, 0, 1)
    # feDisplacementMap uses scale * (channel - .5), hence 90 / 2.
    bend = np.where(distance < 0, -45 * (1 - np.sqrt(1 - t*t)) / norm, 0)
    field = np.dstack((gx*bend, gy*bend))
    field = cv2.GaussianBlur(field, (0, 0), 1.2, borderType=cv2.BORDER_REPLICATE)
    return field


@lru_cache(maxsize=2)
def maps(width, height, radius):
    y, x = np.indices((height, width), dtype=np.float32)
    base = np.dstack((x, y))
    field = displacement(width, height, radius)
    return tuple(cv2.convertMaps(base + factor*field, None, cv2.CV_16SC2)
                 for factor in (1., 1.12, 1.24))


# CSS saturate(165%) in RGB order.
SATURATION = (np.eye(3, dtype=np.float32)*1.65 -
              .65*np.array([.213, .715, .072], dtype=np.float32))
BLUR = cv2.getGaussianKernel(19, 3, cv2.CV_32F)


def refract(rgb, radius, *, bend=True):
    height, width = rgb.shape[:2]
    if bend:
        coordinates = maps(width, height, radius)
        channels = [cv2.remap(channel, *xy, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
                    for channel, xy in zip(cv2.split(rgb), coordinates)]
        rgb = cv2.merge(channels)
    soft = cv2.sepFilter2D(rgb, -1, BLUR, BLUR, borderType=cv2.BORDER_REPLICATE)
    return cv2.transform(soft, SATURATION)


def render(image, size, radius, *, bend=True):
    # One sample per logical pixel keeps the cost stable across display scales.
    image = image.scaled(size).convertToFormat(QImage.Format_RGBA8888)
    pixels = np.frombuffer(image.constBits(), np.uint8).reshape(size.height(), size.width(), 4)
    result = refract(pixels[:, :, :3], radius, bend=bend)
    return QImage(result.data, size.width(), size.height(), result.strides[0],
                  QImage.Format_RGB888).copy()


class Lens:
    """Read only the supplied source rectangle. Keep one filtered frame in memory."""
    material = "liquid"

    def __init__(self, source):
        self.source = source
        self.bend = True
        self.frame = QImage()
        self.region = None

    def place(self, window):
        if self.source is None:
            return
        rect = outline(window.width(), window.height()).boundingRect().toRect()
        region = QRect(window.mapToGlobal(rect.topLeft()), rect.size())
        if region != self.region:
            self.hide()
        if not window.isVisible() or window.anim.state().value or window.menu.isVisible():
            return
        # The stage is static when neither window moved.
        if self.region == region and self.source.unchanged(region):
            return
        image = self.source.sample(window, region)
        if image.isNull():
            self.hide()
            return
        self.frame = render(image, rect.size(), min(36, rect.height()/2), bend=self.bend)
        self.region = region

    def hide(self):
        self.frame = QImage()
        self.region = None

    def close(self):
        self.hide()
        if self.source is not None:
            source, self.source = self.source, None
            source.release()


class Desktop:
    """Explicit --liquid only. Exclude our own HWND to avoid optical feedback."""
    def __init__(self, window):
        import ctypes
        self.api = ctypes.windll.user32
        self.hwnd = ctypes.c_void_p(int(window.winId()))
        if not self.api.SetWindowDisplayAffinity(self.hwnd, 0x11):
            raise OSError("Windows could not exclude the overlay from its own lens")
        self.closed = False

    def unchanged(self, region):
        return False

    def sample(self, window, region):
        import ctypes
        screen = window.screen()
        if self.closed or not screen or not screen.geometry().contains(region):
            return QImage()
        affinity = ctypes.c_ulong()
        if (int(window.winId()) != self.hwnd.value or
                not self.api.GetWindowDisplayAffinity(self.hwnd, ctypes.byref(affinity)) or
                affinity.value != 0x11):
            self.release()
            print("GLIDE: lens paused because the overlay could not be excluded.")
            return QImage()
        pos = region.topLeft() - screen.geometry().topLeft()
        return screen.grabWindow(0, pos.x(), pos.y(), region.width(), region.height()).toImage()

    def release(self):
        if not self.closed:
            self.closed = True
            self.api.SetWindowDisplayAffinity(self.hwnd, 0)
