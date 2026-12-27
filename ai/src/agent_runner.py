"""Single flight. No waiting backlog, automatic retries or shell fallback."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event, Thread
from time import monotonic, perf_counter

from agent_policy import Refused
from agent_windows import Outcome, perform
import agent_mcp
from agent_server import FILE
from glide_assistant import metric, routing


class Runner:
    def __init__(self):
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="GLIDE tools")
        self.job = None
        self.catalog = ()
        self.scanning = False
        self.cancelled = Event()
        self.closed = False
        self.retries = routing().retries

    def start_discovery(self):
        self.scanning = True

        def scan():
            try:
                self.catalog = agent_mcp.discover(lambda: not self.closed)
            except Exception:
                self.catalog = ()
            finally:
                self.scanning = False

        Thread(target=scan, name="GLIDE inventory", daemon=True).start()

    def local(self, step, check):
        if not check():
            return Outcome("Cancelled.")
        if step.tool == "apps":
            if self.scanning:
                return Outcome("Still discovering apps. Try again shortly.")
            names = sorted({app.name for app in self.catalog if step.query in app.name})
            summary = ", ".join(names[:12]) or "No matches. Try Refresh apps."
            return Outcome(summary + (" … Narrow the app name." if len(names) > 12 else ""), True)
        if step.tool == "refresh":
            if self.scanning:
                return Outcome("App discovery is already running.")
            apps = agent_mcp.discover(check)
            if not check():
                return Outcome("Refresh cancelled.")
            self.catalog = apps
            return Outcome(f"Found {len(apps)} app entries.", True)
        if step.tool == "status":
            data = agent_mcp.call("system_status", {}, check)
            cpu, ram = data["cpu"], data["memory"]
            if not all(type(v) is int and 0 <= v <= 100 for v in (cpu, ram)):
                raise ValueError()
            return Outcome(f"CPU {cpu}% · Memory {ram}%.", True)
        data = agent_mcp.call("find_files", {"query": step.query, "folder": step.target}, check)
        names, limited = data["names"], data["limited"]
        if (type(limited) is not bool or type(names) is not list or len(names) > 5
                or any(not FILE.fullmatch(n) or step.query.lower() not in n.lower() for n in names)):
            raise ValueError()
        message = ", ".join(names) or "No matching files found."
        return Outcome(message + (" (Partial scan)" if limited else ""), True)

    def submit(self, plan, authorized):
        if self.closed or (self.job and not self.job.done()):
            return False
        plan.validate()
        if plan.app and plan.app not in self.catalog:
            return False
        token = self.cancelled = Event()
        self.deadline = deadline = monotonic() + (14 if plan.tool == "refresh" else 4)

        def valid():
            return (not token.is_set() and monotonic() < deadline and authorized()
                    and not token.is_set() and not self.closed and monotonic() < deadline)

        def run(step, check):
            started = perf_counter()
            verified = False
            try:
                if step.tool in ("refresh", "status", "files", "apps"):
                    try:
                        outcome = self.local(step, check)
                    except Exception:
                        return Outcome("Local tool unavailable. No changes made.")
                else:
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
