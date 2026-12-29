"""Single flight. No waiting backlog, automatic retries or shell fallback."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event, Thread
from uuid import uuid4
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
        self.desktop = None
        self.execution = None
        self.native_run = None
        self.folder = folder
        self.log = None
        self.finished = None
        self.browser = Browser(folder) if browser else None
        self.workspace = None
        self.watch = self.controls = None
        self.progress = ""
        self.workspace_session = None
        self.target = None
        self.preview = None
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="GLIDE tools")
        self.job = None
        self.mcp = agent_mcp.Session()
        self.versions = ()
        self.draft_session = None
        self.catalog = ()
        self.scanning = False
        self.cancelled = Event()
        self.closed = False
        self.retries = routing().retries

    def interactions(self):
        from agent_policy import INTERACTIONS
        for tool, backend in (("uia", self.desktop), ("web", self.browser)):
            if backend is None:
                continue
            for target, description in INTERACTIONS[tool].items():
                if (target == "changes" and self.controls is None or
                        tool == "uia" and self.browser and target in ("tabs", "switch")):
                    continue
                yield tool, target, description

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
        if step.tool == "project":
            from agent_privacy import excluded
            data = self.mcp.call("project_" + step.target, {}, check)
            summary = data.get("summary")
            if not check() or type(summary) is not str or not summary.isprintable() or len(summary) > 900 or excluded(summary):
                return Outcome("No public project information available.")
            return Outcome(summary, True)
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

    def save(self, step, session, valid):
        versions = self.versions if session and session == self.draft_session else ()
        if step.tool == "revision":
            if not versions or (step.target == "undo" and len(versions) < 2):
                return Outcome("No matching draft revision in this session.")
            if step.target == "undo":
                versions = versions[:-1]
            else:
                versions = (*versions[-4:], versions[-1] + "\n" + step.query)
        else:
            versions = (step.query,)
        if len(versions[-1]) > 6000 or not valid():
            return Outcome("Draft unavailable or too long.")
        outcome = agent_local.draft(versions[-1], valid)
        if outcome.verified and valid() and self.workspace_session == session:
            self.draft_session, self.versions = session, versions
        return outcome

    def end_execution(self):
        if self.execution:
            execution, self.execution = self.execution, None
            self.pool.submit(execution.close)

    def prepare(self, workflow):
        self.end_execution()
        if self.draft_session != self.workspace_session:
            self.versions = ()
        self.native_run = None
        for index, step in enumerate(workflow.steps):
            if step.tool != "uia":
                continue
            if not self.desktop:
                raise Refused("Start GLIDE with --rust-uia for local control and tab inspection.")
            if step.target == "changes" and (not self.controls or index):
                raise Refused("Use --watch-workspace with --rust-uia and ask about the active window separately.")
            if not step.automatic and len(workflow.steps) != 1:
                raise Refused("Request the control change separately in its foreground window.")
            from glide_native import foreground
            bound = None if index else foreground()
            if index:
                from glide_native import PROCESSES
                previous = workflow.steps[index-1]
                if previous.app or previous.target not in PROCESSES:
                    raise Refused("Inspect this application separately once it is in front.")
                bound = PROCESSES[previous.target]
            self.native_run = (bound, uuid4().hex, index, self.workspace_session)
        self.target = None
        if any(step.tool == "web" for step in workflow.steps) and not self.browser:
            raise Refused(CONNECT)
        if any(step.tool == "observe" for step in workflow.steps):
            if not self.folder or len(workflow.steps) != 1:
                raise Refused("Ask to read Notepad separately after opening it.")
            self.target = agent_local.notepad()

        if self.desktop:
            from agent_execution import Execution
            if not self.workspace_session:
                raise Refused("Missing native session.")
            self.execution = Execution(workflow.check(10), self.workspace_session, self.retries)

    def submit(self, plan, authorized, timing=None):
        if self.closed or (self.job and not self.job.done()):
            return False
        plan.validate()
        if plan.app and plan.app not in self.catalog:
            return False
        execution = self.execution
        if self.desktop and (not execution or execution.closed):
            return False
        token = self.cancelled = Event()
        target, self.target = self.target, None
        self.preview = None
        self.progress = ""
        native_run = self.native_run
        draft_session = self.workspace_session
        self.deadline = deadline = monotonic() + {"uia": 14, "refresh": 14, "web": 22, "observe": 14 if plan.target == "watch" else 8}.get(plan.tool, 4)

        def valid():
            return (execution is self.execution
                    and (not execution or execution.session == self.workspace_session)
                    and not token.is_set() and monotonic() < deadline and authorized()
                    and not token.is_set() and not self.closed and monotonic() < deadline)

        dispatched = timing.clock() if timing else None
        queued = perf_counter()
        self.finished = None

        def run(step, check):
            started = perf_counter()
            verified = False
            try:
                if execution:
                    execution.dispatch(step, check)
                    if not check():
                        raise Refused("Cancelled before dispatch.")
                if step.tool == "mcp":
                    import agent_dynamic
                    outcome = agent_dynamic.execute(step, self.mcp, check)
                elif step.tool == "uia":
                    if not self.desktop or not native_run or not native_run[3]:
                        raise Refused("UI Automation was not prepared.")
                    bound, ident, index, session = native_run
                    def active():
                        return self.workspace_session == session and check()
                    self.progress = step.label
                    try:
                        if step.target == "changes":
                            outcome = self.controls.compare(session, bound, active)
                        else:
                            outcome = self.desktop.run(step, active, bound, ident, index, session[0])
                    finally:
                        self.progress = ""
                elif step.tool == "web":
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
                elif step.tool in ("draft", "answer", "revision"):
                    outcome = self.save(step, draft_session, check)
                elif step.tool == "product":
                    from agent_policy import product
                    outcome = Outcome(product(step.query), True)
                elif step.tool == "syntax":
                    outcome = agent_local.syntax(step.query)
                elif step.tool in ("refresh", "status", "files", "apps", "workspace", "project"):
                    try:
                        outcome = self.local(step, check)
                    except Exception:
                        outcome = Outcome("Local tool unavailable. No changes made.")
                else:
                    outcome = perform(step, check, self.retries)
                if execution:
                    execution.result(step, outcome, check)
                verified = outcome.verified
                return outcome
            except Refused:
                if execution:
                    execution.close()
                raise
            except Exception:
                if execution:
                    execution.close()
                    raise Refused("Native task stopped. Check the result before retrying.") from None
                raise
            finally:
                self.preview = None
                self.finished = perf_counter()
                if self.log:
                    self.log.emit("tool_timing", tool=step.tool, verified=verified,
                                  dispatch_ms=round((started-queued)*1000),
                                  application_ms=round((self.finished-started)*1000),
                                  **(timing.receipt(dispatched) if timing else {}))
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
        self.end_execution()
        self.preview = None
        if self.job:
            self.job.cancel()

    def close(self):
        self.closed = True
        self.cancel()
        if self.watch:
            self.watch.close()
        if self.controls:
            self.controls.close()
        self.mcp.close()
        if self.desktop:
            self.pool.submit(self.desktop.close)
        if self.browser:
            self.pool.submit(self.browser.close)
        self.pool.shutdown(wait=False)
