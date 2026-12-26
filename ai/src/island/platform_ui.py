"""Optional Windows compositor surface behind the transparent Qt foreground."""
import ctypes
from pathlib import Path
import sys

DLL_PATH = Path(__file__).resolve().parents[3] / "build" / "bin" / "Release" / "glide_glass.dll"


def windows_material():
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as key:
            if not winreg.QueryValueEx(key, "EnableTransparency")[0]:
                return "solid"
    except OSError:
        pass
    return "glass" if sys.getwindowsversion().build >= 22000 else "clear"


class Backdrop:
    """Own the optional blur layer on Qt's GUI thread, including its lifetime."""
    def __init__(self):
        self.handle = None
        self.material = "clear"
        from PySide6.QtWidgets import QApplication
        if sys.platform != "win32" or QApplication.platformName() != "windows":
            return
        self.material = windows_material()
        if self.material == "glass":
            try:
                self.dll = ctypes.CDLL(str(DLL_PATH))
                self.dll.glide_create.argtypes = []
                self.dll.glide_create.restype = ctypes.c_void_p
                self.dll.glide_place.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int,
                                                  ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_float]
                self.dll.glide_place.restype = ctypes.c_int
                self.dll.glide_destroy.argtypes = [ctypes.c_void_p]
                self.dll.glide_destroy.restype = None
                self.handle = self.dll.glide_create()
            except (OSError, AttributeError):
                self.handle = None
            if not self.handle:
                self.material = "clear"
        print("GLIDE backdrop:", {"glass": "Windows live glass", "solid": "Transparency disabled in Windows",
              "clear": "Clear overlay (live blur unavailable, see docs/25_GLIDE_ISLAND.md)"}[self.material])

    def place(self, window):
        if not self.handle or not window.isVisible():
            return
        if window.progress == 0.:
            self.hide()
            return
        rect = window.glass_rect()
        scale = window.devicePixelRatioF()
        # Inset a physical pixel so rounding cannot put blur outside the bright rim.
        x, y = round(rect.left()*scale)+1, round(rect.top()*scale)+1
        w, h = round(rect.width()*scale)-2, round(rect.height()*scale)-2
        radius = min(36*scale-1, h/2)
        if not self.dll.glide_place(self.handle, int(window.winId()), x, y, w, h, radius):
            self.close()
            self.material = "clear"
            print("GLIDE backdrop: Clear overlay (native placement failed)")

    def hide(self):
        if self.handle:
            self.dll.glide_place(self.handle, None, 0, 0, 0, 0, 0.)

    def close(self):
        if self.handle:
            handle, self.handle = self.handle, None
            self.dll.glide_destroy(handle)


def mouse_down():
    # A non-activating overlay may never receive a deactivation event.
    if sys.platform == "win32":
        import ctypes
        return any(ctypes.windll.user32.GetAsyncKeyState(k) & 0x8000 for k in (1, 2, 4))
    return False


def create_backdrop(window, liquid=False, stage=None):
    if stage is not None:
        from .lens import Lens
        return Lens(stage)
    if liquid:
        from PySide6.QtWidgets import QApplication
        if (sys.platform == "win32" and QApplication.platformName() == "windows"
                and windows_material() == "glass"):
            from .lens import Lens, Desktop
            try:
                desktop = Desktop(window)
            except OSError as error:
                print("GLIDE:", error)
            else:
                print("GLIDE: Liquid lens enabled. Sampling the area under the panel locally.")
                return Lens(desktop)
        print("GLIDE: Liquid lens unavailable. Using standard backdrop.")
    return Backdrop()
