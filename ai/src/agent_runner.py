"""Single flight. No waiting backlog, automatic retries or shell fallback."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event, Thread
from time import monotonic, perf_counter

from agent_policy import Refused
from agent_windows import Outcome, perform
import agent_mcp
import agent_local
import agent_screen
from agent_browser import Browser, CONNECT
from agent_server import FILE
from glide_assistant import metric, routing


class Runner:
    def __init__(self, folder=None, browser=False):
        self.folder = folder
        self.log = None
        self.finished = None
        self.browser = Browser(folder) if browser else None
        self.workspace = None
        self.watch = None
        self.progress = ""
        self.workspace_session = None
        self.target = None
        self.preview = None
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="GLIDE tools")
        self.job = None
        self.mcp = agent_mcp.Session()
        self.catalog = ()
        self.scanning = False
        self.cancelled = Event()
        self.closed = False
        self.retries = routing().retries

    def start_discovery(self):
        self.scanning = True

        def scan():
            try:
                self.catalog = agent_mcp.discover(lambda: not self.closed, self.mcp.call)
            except Exception:
                self.catalog = ()
            finally:
                self.scanning = False

        Thread(target=scan, name="GLIDE inventory", daemon=True).start()

    def local(self, step, check):
        if not check():
            return Outcome("Cancelled.")
        if step.tool == "workspace":
            session = self.workspace_session
            current = agent_screen.checked(self.mcp.call("workspace_map", {}, check))
            if not check() or self.workspace_session != session:
                return Outcome("Screen check cancelled.")
            previous = self.workspace
            if previous is None and self.watch:
                previous = self.watch.baseline(session, current)
            answer = agent_screen.describe(current, step.target, previous)
            if not check() or self.workspace_session != session:
                return Outcome("Screen check cancelled.")
            self.workspace = current
            return answer
        if step.tool == "apps":
            if self.scanning:
                return Outcome("Still discovering apps. Try again shortly.")
            names = sorted({app.name for app in self.catalog if step.query in app.name})
            summary = ", ".join(names[:12]) or "No matches. Try Refresh apps."
            return Outcome(summary + (" … Narrow the app name." if len(names) > 12 else ""), True)
        if step.tool == "refresh":
            if self.scanning:
                return Outcome("App discovery is already running.")
            apps = agent_mcp.discover(check, self.mcp.call)
            if not check():
                return Outcome("Refresh cancelled.")
            self.catalog = apps
            return Outcome(f"Found {len(apps)} app entries.", True)
        if step.tool == "status":
            data = self.mcp.call("system_status", {}, check)
            cpu, ram = data["cpu"], data["memory"]
            if not all(type(v) is int and 0 <= v <= 100 for v in (cpu, ram)):
                raise ValueError()
            return Outcome(f"CPU {cpu}% · Memory {ram}%.", True)
        data = self.mcp.call("find_files", {"query": step.query, "folder": step.target}, check)
        names, limited = data["names"], data["limited"]
        if (type(limited) is not bool or type(names) is not list or len(names) > 5
                or any(not FILE.fullmatch(n) or step.query.lower() not in n.lower() for n in names)):
            raise ValueError()
        message = ", ".join(names) or "No matching files found."
        return Outcome(message + (" (Partial scan)" if limited else ""), True)

    def prepare(self, workflow):
        self.target = None
        if any(step.tool == "web" for step in workflow.steps) and not self.browser:
            raise Refused(CONNECT)
        if any(step.tool == "observe" for step in workflow.steps):
            if not self.folder or len(workflow.steps) != 1:
                raise Refused("Ask to read Notepad separately after opening it.")
            self.target = agent_local.notepad()

    def submit(self, plan, authorized):
        if self.closed or (self.job and not self.job.done()):
            return False
        plan.validate()
        if plan.app and plan.app not in self.catalog:
            return False
        token = self.cancelled = Event()
        target, self.target = self.target, None
        self.preview = None
        self.progress = ""
        self.deadline = deadline = monotonic() + {"refresh": 14, "web": 22, "observe": 14 if plan.target == "watch" else 8}.get(plan.tool, 4)

        def valid():
            return (not token.is_set() and monotonic() < deadline and authorized()
                    and not token.is_set() and not self.closed and monotonic() < deadline)

        queued = perf_counter()
        self.finished = None

        def run(step, check):
            started = perf_counter()
            verified = False
            try:
                if step.tool == "web":
                    if not self.browser:
                        raise Refused(CONNECT)
                    def progress(label):
                        if not token.is_set():
                            self.progress = label
                    self.browser.progress = progress
                    try:
                        outcome = self.browser.run(step, check)
                    finally:
                        self.browser.progress = None
                        self.progress = ""
                elif step.tool == "observe":
                    def publish(text):
                        if check():
                            self.preview = text or "No visible text."
                    outcome = agent_local.read_window(self.folder, step.target, check, target, publish)
                elif step.tool == "answer" and step.target == "check":
                    outcome = agent_local.check_answer(step.query)
                elif step.tool in ("draft", "answer"):
                    outcome = agent_local.draft(step.query, check)
                elif step.tool == "syntax":
                    outcome = agent_local.syntax(step.query)
                elif step.tool in ("refresh", "status", "files", "apps", "workspace"):
                    try:
                        outcome = self.local(step, check)
                    except Exception:
                        return Outcome("Local tool unavailable. No changes made.")
                else:
                    outcome = perform(step, check, self.retries)
                verified = outcome.verified
                return outcome
            finally:
                self.preview = None
                self.finished = perf_counter()
                if self.log:
                    self.log.emit("tool_timing", tool=step.tool, verified=verified,
                                  dispatch_ms=round((started-queued)*1000),
                                  application_ms=round((self.finished-started)*1000))
                metric("tool", started, tool=step.tool, verified=verified)

        self.job = self.pool.submit(run, plan, valid)
        return True

    def poll(self):
        if monotonic() >= self.deadline:
            self.cancel()
            return "Timed out. A launch already requested may still finish."
        if self.job.done():
            if self.log and self.finished is not None:
                self.log.emit("tool_feedback", feedback_ms=round((perf_counter()-self.finished)*1000))
            try:
                return self.job.result()
            except Refused as exc:
                return str(exc)
            except Exception:
                return "Windows could not complete the request."

    def cancel(self):
        self.cancelled.set()
        self.preview = None
        if self.job:
            self.job.cancel()

    def close(self):
        self.closed = True
        self.cancel()
        if self.watch:
            self.watch.close()
        self.mcp.close()
        if self.browser:
            self.pool.submit(self.browser.close)
        self.pool.shutdown(wait=False)
