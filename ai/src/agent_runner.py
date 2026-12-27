"""Single flight. No waiting backlog, automatic retries or shell fallback."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from time import monotonic, perf_counter

from agent_policy import Refused
from agent_windows import perform
from glide_assistant import metric, routing


class Runner:
    def __init__(self):
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="GLIDE tools")
        self.job = None
        self.cancelled = Event()
        self.closed = False
        self.retries = routing().retries

    def submit(self, plan, authorized):
        if self.closed or (self.job and not self.job.done()):
            return False
        plan.validate()
        token = self.cancelled = Event()
        self.deadline = deadline = monotonic() + 4

        def valid():
            return (not token.is_set() and monotonic() < deadline and authorized()
                    and not token.is_set() and not self.closed and monotonic() < deadline)

        def run(step, check):
            started = perf_counter()
            verified = False
            try:
                outcome = perform(step, check, self.retries)
                verified = outcome.verified
                return outcome
            finally:
                metric("tool", started, tool=step.tool, verified=verified)

        self.job = self.pool.submit(run, plan, valid)
        return True

    def poll(self):
        if monotonic() >= self.deadline:
            self.cancel()
            return "Timed out. A launch already requested may still finish."
        if self.job.done():
            try:
                return self.job.result()
            except Refused as exc:
                return str(exc)
            except Exception:
                return "Windows could not complete the request."

    def cancel(self):
        self.cancelled.set()
        if self.job:
            self.job.cancel()

    def close(self):
        self.closed = True
        self.cancel()
        self.pool.shutdown(wait=False, cancel_futures=True)
