"""Drive the island on the main thread, independently of the desktop loop."""
import signal
import sys
from threading import Thread

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from .state import Link, View
from .window import Island


def serve(link, session):
    try:
        session(link)
    except Exception as exc:
        link.error = str(exc) or type(exc).__name__
        print("GLIDE:", link.error, file=sys.stderr)
        link.view = View("error", link.error)
    finally:
        link.done.set()


def launch(session, *, preview=False):
    app = QApplication([sys.argv[0]])
    app.setApplicationName("GLIDE")
    link = Link()
    window = Island(link, preview=preview)
    # Tool windows are excluded from Qt's last-primary-window logic.
    timer = QTimer(window)
    timer.timeout.connect(lambda: app.quit() if link.stop.is_set() else None)
    timer.start(60)
    previous = signal.signal(signal.SIGINT, lambda *_: window.close())
    worker = Thread(target=serve, args=(link, session), name="GLIDE desktop")
    window.show()
    worker.start()
    try:
        app.exec()
    finally:
        link.stop.set()
        worker.join()
        signal.signal(signal.SIGINT, previous)
    return 1 if link.error else 0
