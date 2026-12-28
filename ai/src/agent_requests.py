"""Bind cancellation to one model request, including calls made inside a planner."""
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
import socket
from threading import Lock

current = ContextVar("glide_request", default=None)


class Request:
    def __init__(self):
        self.lock = Lock()
        self.cancelled = False
        self.sock = None

    def bind(self, connection):
        with self.lock:
            if self.cancelled:
                raise OSError("Cancelled")
            self.sock = connection.sock

    def cancel(self):
        with self.lock:
            self.cancelled = True
            sock = self.sock
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except (OSError, ValueError):
                pass

    def run(self, fn, args, kwargs):
        token = current.set(self)
        try:
            return fn(*args, **kwargs)
        finally:
            current.reset(token)
            with self.lock:
                self.sock = None


class RequestPool(ThreadPoolExecutor):
    def submit(self, fn, /, *args, **kwargs):
        request = Request()
        request.provider = getattr(self, "provider", None)
        future = super().submit(request.run, fn, args, kwargs)
        future.abort_request = request.cancel
        return future
