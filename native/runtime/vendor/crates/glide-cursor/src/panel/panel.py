import os
import sys
import cairo
import gi

gi.require_version("Gtk", "3.0")
layer = None
if os.getenv("WAYLAND_DISPLAY"):
    try:
        gi.require_version("GtkLayerShell", "0.1")
        from gi.repository import GtkLayerShell as layer
    except (ValueError, ImportError):
        pass
    if "GNOME" in os.getenv("XDG_CURRENT_DESKTOP", "").upper() and os.getenv("DISPLAY"):
        os.environ["GDK_BACKEND"] = "x11"
from gi.repository import Gtk, Gdk, GLib

notch = sys.argv[2] == "notch"
win = Gtk.Window(
    type=Gtk.WindowType.TOPLEVEL if layer and layer.is_supported() else Gtk.WindowType.POPUP
)
win.set_title(sys.argv[1])
win.set_decorated(False)
win.set_accept_focus(False)
win.set_keep_above(True)
win.set_skip_taskbar_hint(True)
win.set_app_paintable(True)
visual = win.get_screen().get_rgba_visual()
if visual:
    win.set_visual(visual)
if layer and layer.is_supported():
    layer.init_for_window(win)
    layer.set_namespace(win, "glide")
    layer.set_layer(win, layer.Layer.OVERLAY)
    layer.set_anchor(win, layer.Edge.TOP, True)
    layer.set_anchor(win, layer.Edge.LEFT, not notch)
    if not notch:
        # Overlay coordinates are relative to the whole output, including
        # space reserved by desktop bars. The notch still uses the work area.
        layer.set_exclusive_zone(win, -1)
else:
    layer = None
surface = None
# GLib wakes us for bytes in the pipe, not bytes already prefetched into
# Python's buffer. Read exactly one message so a trailing hide always wakes us.
stream = sys.stdin.buffer.raw


def read_pixels(size):
    data = bytearray(size)
    remaining = memoryview(data)
    while remaining:
        n = stream.readinto(remaining)
        if not n:
            return None
        remaining = remaining[n:]
    return data


def draw(_, cr):
    cr.set_operator(cairo.OPERATOR_SOURCE)
    if surface:
        cr.set_source_surface(surface)
        cr.paint()
    return True


def frame(*_):
    global surface
    line = stream.readline()
    if not line:
        Gtk.main_quit()
        return False
    if line == b"hide\n":
        win.hide()
        return True
    x, y, w, h, opacity = line.split()
    x, y, w, h = map(int, (x, y, w, h))
    data = read_pixels(w * h * 4)
    if data is None:
        Gtk.main_quit()
        return False
    data[::4], data[2::4] = data[2::4], data[::4]
    surface = cairo.ImageSurface.create_for_data(data, cairo.FORMAT_ARGB32, w, h)
    display = win.get_display()
    mon = display.get_primary_monitor() if notch else display.get_monitor_at_point(x, y)
    mon = mon or display.get_monitor(0)
    r = mon.get_geometry()
    if layer:
        layer.set_monitor(win, mon)
        if not notch:
            layer.set_margin(win, layer.Edge.LEFT, x - r.x)
        layer.set_margin(win, layer.Edge.TOP, y if notch else y - r.y)
    else:
        win.move(r.x + (r.width - w) // 2 if notch else x, r.y + y if notch else y)
    win.set_size_request(w, h)
    win.resize(w, h)
    win.set_opacity(float(opacity))
    win.show()
    if not notch:
        win.input_shape_combine_region(cairo.Region())
    win.queue_draw()
    return True


win.connect("draw", draw)
if notch:
    win.add_events(
        Gdk.EventMask.POINTER_MOTION_MASK
        | Gdk.EventMask.BUTTON_PRESS_MASK
        | Gdk.EventMask.BUTTON_RELEASE_MASK
        | Gdk.EventMask.LEAVE_NOTIFY_MASK
    )
    win.connect("motion-notify-event", lambda _, e: print("hover", int(e.x), int(e.y)))
    win.connect("leave-notify-event", lambda *_: print("leave"))
    def button_event(_, event):
        if event.type == Gdk.EventType.BUTTON_PRESS:
            if event.button == 3:
                print("mode")
            elif event.button == 1:
                print("down", int(event.x), int(event.y))
        elif event.type == Gdk.EventType.BUTTON_RELEASE and event.button == 1:
            print("up", int(event.x), int(event.y))

    win.connect("button-press-event", button_event)
    win.connect("button-release-event", button_event)
    win.connect("grab-broken-event", lambda *_: print("cancel"))
    if "X11" in type(win.get_display()).__name__:
        import ctypes as c

        lib = c.CDLL("libX11.so.6")
        lib.XOpenDisplay.restype = c.c_void_p
        xd = c.c_void_p(lib.XOpenDisplay(None))
        keys = (c.c_ubyte * 32)()
        down = False

        def check_escape():
            global down
            lib.XQueryKeymap(xd, keys)
            pressed = bool(keys[1] & 2)
            if pressed != down:
                print("escape" if pressed else "release")
                down = pressed
            return True

        if xd:
            GLib.timeout_add(40, check_escape)

GLib.io_add_watch(sys.stdin.fileno(), GLib.IO_IN | GLib.IO_HUP, frame)
Gtk.main()
