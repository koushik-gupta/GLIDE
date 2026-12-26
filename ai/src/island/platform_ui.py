"""Optional Windows desktop effects. No screen capture, hooks or input injection."""
import sys


def material(window):
    if sys.platform != "win32" or window.screen() is None:
        return "smoke"
    import ctypes
    import winreg
    from PySide6.QtWidgets import QApplication
    if QApplication.platformName() != "windows":
        return "smoke"
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as key:
            if not winreg.QueryValueEx(key, "EnableTransparency")[0]:
                return "solid"
    except OSError:
        pass
    if sys.getwindowsversion().build >= 22621:
        try:
            # DWMWA_SYSTEMBACKDROP_TYPE / DWMSBT_TRANSIENTWINDOW.
            value = ctypes.c_int(3)
            result = ctypes.windll.dwmapi.DwmSetWindowAttribute(
                ctypes.c_void_p(int(window.winId())), 38, ctypes.byref(value), ctypes.sizeof(value))
            if result == 0:
                return "acrylic"
        except (AttributeError, OSError):
            pass
    return "smoke"


def mouse_down():
    # A non-activating overlay may never receive a deactivation event.
    if sys.platform == "win32":
        import ctypes
        return any(ctypes.windll.user32.GetAsyncKeyState(k) & 0x8000 for k in (1, 2, 4))
    return False
