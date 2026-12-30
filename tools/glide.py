"""Windows head, hand and local voice control with optional local or hosted models."""
import argparse
import json
from contextlib import ExitStack
from dataclasses import dataclass
import os
import re
from pathlib import Path
from queue import Queue
import subprocess
import sys
from threading import Condition, Event, Thread
from time import perf_counter
import uuid

import cv2
import numpy as np

# Bootstrap ai/src for the documented direct launcher as well as pytest.
from head_desktop import ROOT, close_session, stop_engine
from agent_policy import APPS, FOLDERS, Plan, Refused, normalize_request
from agent_windows import Outcome
from agent_workflow import Workflow, classify, propose
from glide_assistant import routing, route
from agent_runner import Runner
from glide_assistant import AssistantError
from voice.intent import resolve, Reply
from voice.interruption import CLEAR, RESUME
from voice import languages, streaming
from voice.questions import FOLLOW, ordinary_question, refers_back, small_talk, requires_disclosure_review
from desktop_audio import Media, Speaker
from voice.commands import COMMANDS, MEDIA, interpret
from input_client import InputClient
from island.state import View
from tracker import FrameStatus, HybridTracker, TrackerFrame
from unified_control import UnifiedControl
from voice.preview import listen
import agent_discovery
from voice.session_log import TurnTiming, protected
from voice.live import launch_phrase
from voice.schemas import now_monotonic_ms as clock

TITLE = "GLIDE | Desktop"
CONTINUE = object()


@dataclass(frozen=True)
class PausedTask:
    session: tuple
    paused_at: int
    remaining_ms: int
    agent: object = None
    workflow: Workflow = None


class Dialogue:
    STACK_LIMIT = 3
    PAUSE_TTL = 600000

    def __init__(self, request, pool, speaker=None, *, runner=None, cloud=True, stopping=None):
        self.log = None
        self.last_task_status = None
        self.barge_in = False
        self.live_voice = self.mic_paused = False
        self.stream = self.completed_stream = self.saved_answer = None
        self.task_stack = []
        self.side_request = ""
        self.side_timing = None
        self.pending_permission = None
        self.pause_after_step = self.chat_only = False
        self.cut_reply = self.hint = None
        self.hint_until = 0
        self.tool_started = 0
        self.capture_ticket = None
        self.private_turn = False
        self.mic_state = ""
        self.capture_deadline = 0
        self.displayed = None
        self.dismiss_at = 0
        self.last_answer = None
        self.history = ()
        self.current_question = ""
        self.follow_session = None
        self.voice_offline = False
        self.hands_free = False
        self.timing = self.warmup = None
        self.ambient_ready = False
        self.runner = runner
        self.cloud = cloud
        self.provider = "Groq"
        self.agent = self.agent_result = None
        self.review_questions = False
        self.answer_only = False
        self.stopping = stopping or Event()
        config = routing() if runner else None
        self.limit = config.steps if config else 10
        self.retry_limit = config.retries if config else 0
        self.recoveries = 0
        self.repairing = False
        self.repair_prompt = False
        self.attempts = ()
        self.workflow = None
        self.index = 0
        self.deadline = 0
        self.planning = False
        self.fast_request = ""
        self.task = None
        self.activity = ""
        self.running = False
        self.speaker = speaker
        self.request, self.pool = request, pool
        self.waiting = False
        self.transcribing = False
        self.future = None
        self.draft = ""
        self.text = "Say Hey Glide, then wait for the prompt. A also works." if request else ""
        self.welcome = self.text
        self.expiry = 0
        self.session = None
        self.proposal = ""
        self.sent_at = 0

    @staticmethod
    def _session(control):
        if control is None or not (control.armed or getattr(control, "assistant_active", False) is True):
            return None
        return (control.epoch, control.mode)

    def _valid(self, control):
        return bool(self.session and self.session == self._session(control)
                    and not control.hand.down and not control.held_until
                    and not control.scroll_until
                    and (self.proposal in MEDIA or self.proposal in ("center", "calibrate", "head mode", "hand mode") or
                         (control.pointer.status == "tracking"
                          and control.pointer.epoch == control.epoch
                          and control.since <= self.sent_at)))

    def record_input(self, text, source, timing=None):
        self.discard_launch()
        self.timing = timing
        self.private_turn = protected(text)
        self.displayed = None
        if self.log:
            self.log.conversation("user", text, source=source, private=self.private_turn,
                                  **({"turn_id": timing.turn_id, "speech_start_ms": timing.start}
                                     if timing else {}))

    def record_reply(self, source, private=False):
        if self.log:
            self.log.conversation("assistant", self.text, source=source,
                                  private=private or self.private_turn)

    def settle_display(self, now):
        # A completed turn is transient. Never expire a live review or proposal.
        if (self.agent or self.draft or self.proposal or self.task or self.running or self.future
                or self.waiting or self.voice_offline or self.text == self.welcome
                or (self.speaker and self.speaker.muted())):
            self.displayed = None
            return
        if self.text != self.displayed:
            self.displayed = self.text
            self.dismiss_at = now + min(90000, max(7000, len(self.text) * 55))
        elif now >= self.dismiss_at:
            self.text = self.welcome
            self.displayed = None

    def _pointer(self, control, command, start, now):
        control.command(command, start, now)
        if command in ("click", "double click", "right click", "hold", "release", "scroll up", "scroll down", "stop scrolling"):
            self.text = control.message
            if self.log:
                self.log.emit("pointer_result", command=command, mode=control.mode,
                              tracking=control.pointer.status, holding=bool(control.held_until),
                              scrolling=bool(control.scroll_until), result=control.message)
            return control.message in ("Clicked", "Holding", "Released", "Scrolling up", "Scrolling down", "Scrolling stopped")
        return True

    def discard_launch(self, start=None):
        if self.warmup and (start is None or self.warmup[0] == start):
            self.warmup[1].cancel()
            self.warmup = None

    def prepare_launch(self, start, raw, control, now):
        phrase = launch_phrase(raw)
        # Warm OS metadata only. Never cache a path, grant, or plan for execution.
        if (not self.live_voice or not self.hands_free or not self.ambient_ready
                or self.voice_offline or self.mic_paused or not control.assistant_active
                or not self._session(control) or self.stopping.is_set() or self.review_questions
                or self.agent or self.running or self.task or self.future or self.waiting
                or self.proposal or self.draft or self.pending_permission or self.task_stack
                or (self.speaker and self.speaker.muted()) or not isinstance(self.runner, Runner)
                or self.runner.closed or not self.pool or start < max(control.armed_since, control.voice_since)
                or not 0 <= now-start <= 7600 or (self.warmup and self.warmup[0] == start)
                or not phrase or protected(phrase) or requires_disclosure_review(phrase)):
            return
        try:
            plan = classify(phrase, self.limit, self.runner.catalog, browser=self.runner.browser is not None)
            if not isinstance(plan, Workflow) or len(plan.steps) != 1 or plan.approval:
                return
            step = plan.steps[0]
            if step.tool != "open" or step.app or step.query or step.target != phrase.split()[1]:
                return
        except Refused:
            return

        def warm():
            from agent_windows import executable
            try:
                if executable(step.target).is_file():
                    # First-use imports shared with find_window, without inspecting windows.
                    import psutil, win32gui, win32process  # noqa: F401
            except (ImportError, OSError, Refused):
                pass  # Final dispatch always resolves and validates the executable again.

        self.discard_launch()
        self.warmup = start, self.pool.submit(warm)

    def ambient(self, turn, control, media, now):
        """Only finalized local requests may enter the existing session and approval flow."""
        session = self._session(control)
        if (not self.hands_free or not self.ambient_ready or not session or self.voice_offline
                or self.stopping.is_set() or self.waiting or self.draft or self.proposal
                or self.agent or self.task or self.running or self.future
                or (self.speaker and self.speaker.muted())
                or turn.start < max(control.armed_since, control.voice_since)
                or not 0 <= now - turn.end <= 2400):
            return False
        final = getattr(turn, "final_ms", 0)
        self.record_input(turn.text, "hands_free", TurnTiming(turn.start, final) if final else None)
        if self.task_stack and turn.text.casefold() in RESUME | CLEAR | {"stop"}:
            self.session = session
            self.review(turn.text, control, media)
            return True
        if turn.command:
            if turn.command in MEDIA:
                control.message = media.submit(turn.command, control, turn.start, now)
            elif turn.command == "calibrate" and not control.armed:
                self.text = ("Calibration needs a camera. Restart with a webcam and without --voice-only."
                             if getattr(control, "voice_only", False) is True else
                             "Tracking is paused. Press Ctrl+Shift+G to resume, then say calibrate.")
                self.record_reply("local")
                if self.speaker:
                    self.speaker.say(self.text)
                return True
            elif control.armed:
                return self._pointer(control, turn.command, turn.start, now)
            else:
                control.message = "Mouse override · Ctrl+Shift+G resumes cursor"
                return False
            return True
        self.session = session
        if not self._authorized(control, session):
            self.session = None
            return False
        self.follow_session = None
        self.review(turn.text, control, media)
        if self.task or self.draft or self.future or self.follow_session:
            return True
        return False

    def refresh_followup(self, args, control, now):
        # Start the conversation window when the user can actually respond.
        if not self.follow_session:
            return
        if self.follow_session != self._session(control) or not control.assistant_active:
            self.follow_session = None
            return
        if not self.speaker or not self.speaker.muted():
            args.follow_until = now + 12000
            self.follow_session = None

    def begin(self, control):
        if self.mic_paused:
            self.text = "Microphone muted. Alt+Shift+Space resumes listening."
            return
        if self.voice_offline:
            self.text = "Microphone offline. You can still type a request."
            return
        if self.speaker and self.speaker.muted():
            return
        if self.request and not (self.agent or self.task or self.running or self.waiting or self.future or self.draft or self.proposal):
            if control.held_until or control.hand.down or control.scroll_until:
                self.text = "Finish the drag or scroll before asking."
                return
            self.session = self._session(control)
            self.waiting = True
            self.capture_deadline = clock() + 25000
            self.transcribing = False
            self.text = "Preparing microphone..."
            self.request.ticket = self.capture_ticket = uuid.uuid4().hex
            self.request.set()

    def typed(self, text, control):
        if not self.request or self.agent or self.task or self.running or self.waiting or self.future or self.draft or self.proposal:
            return
        if control.hand.down or control.held_until or control.scroll_until:
            self.text = "Finish the drag or scroll before asking."
            return
        if self.speaker and self.speaker.busy.is_set():
            return
        self.session = self._session(control)
        self.record_input(text, "typed")
        self.review(text, control)

    def interruption_target(self, control):
        session = self._session(control)
        if (self.mic_paused or not self.barge_in or not self.hands_free or not session or not control.assistant_active
                or self.voice_offline or self.waiting or (self.draft and not self.task_stack) or self.stopping.is_set()):
            return None
        # Keep a restricted target across the gap between planning and dispatch.
        # Approval still requires a key, even when a transcript arrives late.
        if self.agent and session == self.session and (self.task or self.agent_result is not None):
            return ("agent", self.agent, session)
        if self.task_stack and (self.proposal or self.draft or self.task) and session == self.session:
            if len(self.task_stack) >= self.STACK_LIMIT and self.task:
                return ("tool", self.workflow, session)
            return ("foreground", self.workflow or self.draft or self.proposal, session)
        if self.proposal:
            return None
        if self.running and session == self.session:
            return ("tool", self.agent or self.runner.cancelled, session)
        if self.future and session == self.session:
            if self.stream and self.stream.playing and self.speaker and self.speaker.muted():
                return ("stream", self.future, session)
            return ("request", self.agent or self.future, session)
        if self.speaker and self.speaker.muted():
            return ("speech", self.speaker.sequence, session)

    def quiet_reply(self, target, start, control, now):
        if (not self.live_voice or target[0] not in ("speech", "stream") or target != self.interruption_target(control)
                or not max(control.armed_since, control.voice_since) <= start <= now):
            return
        if self.stream:
            self.stream.silenced = True
        if self.log:
            self.log.emit("speech_cut", kind=target[0])
        if target[0] == "speech":
            bookmark = self._bookmark(self._session(control), now)
            if bookmark and bookmark[5]:
                self.saved_answer = bookmark
        self.speaker.cancel.set()
        # The final transcript may arrive after SAPI has stopped. Bind this
        # exception to the precise utterance, reply generation and session.
        self.cut_reply = (target, start)
        self.hint = None

    def update_hint(self, hint, control, now):
        if (self.live_voice and not self.mic_paused and control.assistant_active and
                not (self.draft or self.proposal or self.waiting or self.voice_offline) and
                max(control.armed_since, control.voice_since) <= hint.start <= now and
                (not self.hint or (hint.start, hint.revision) > (self.hint.start, self.hint.revision))):
            self.hint, self.hint_until = hint, now + 1600

    def barge(self, action, control, now, final_ms=None):
        if not action.target:
            return False
        kind = action.target[0]
        request = kind in ("request", "stream")
        current = self.interruption_target(control)
        same_request = (request and current and current[0] in ("request", "stream")
                        and action.target[1:] == current[1:])
        # A final transcript can straddle verification and the next model call.
        same_agent = (self.agent is not None and current and action.target[1] is self.agent
                      and current[1:] == action.target[1:] and (action.correction or action.pause or not any(
                          (action.local, action.question, action.status, action.pause, action.pointer))))
        # Generation may finish between the first sound and the final transcript.
        finished = (request and self.completed_stream and self.completed_stream[0] == action.target[1:]
                    and self.speaker and self.speaker.sequence == self.completed_stream[1]
                    and action.start <= self.completed_stream[2] and self._session(control) == action.target[2]
                    and control.assistant_active and not self.voice_offline and not self.stopping.is_set()
                    and not (self.running or self.task or self.future or self.draft or self.proposal or self.waiting))
        resumed = (self.live_voice and self.cut_reply == (action.target, action.start)
                   and self.speaker and self.speaker.sequence == action.target[1]
                   and self._session(control) == action.target[2] and control.assistant_active
                   and not (self.task or self.running or self.future or self.draft or self.proposal
                            or self.waiting or self.stopping.is_set() or self.voice_offline))
        if (self.mic_paused or not action.target or (not (resumed or same_request or same_agent or finished) and action.target != current)
                or action.start < max(control.armed_since, control.voice_since)
                or not 0 <= now-action.end <= (3200 if self.live_voice and not action.local else 2200)):
            return False
        self.cut_reply = None
        if action.clear:
            self.task_stack.clear()
            self.interrupt()
            control.release()
            self._announce("All tasks stopped.")
            return True
        if action.proceed:
            if (not self.agent or not self.agent.clarifying or self.agent.pausing
                    or self.agent.corrections or action.target != current):
                return False
            self.agent.clarifying = False
            self.agent_result = CONTINUE
            return True
        if action.correction:
            if (not self.live_voice or not self.agent or action.target[1] is not self.agent
                    or (action.clarification and (not self.agent.clarifying or self.agent.pausing))
                    or kind not in ("request", "tool", "agent") or not self._authorized(control, self.session)):
                return False
            if self.agent.local is not None:
                self.text = "This fixed local task can't be changed."
                if self.speaker:
                    self.speaker.say(self.text)
                return True
            pair = re.fullmatch(r"not +([^,]+), *[^,]+", action.correction, re.I)
            if pair:
                from agent_autonomy import literal
                old = pair[1].strip()
                if (old.casefold() not in self.agent.replacements
                        and not any(literal(old).search(text) for text in [self.agent.goal, *self.agent.corrections])):
                    return False
            self.agent.corrections.append(action.correction)
            self.text = self.activity = "Correction received."
            return True
        if action.status:
            if kind != "tool" or not self.running or not self.workflow:
                return False
            self.text = f"{self.index} of {len(self.workflow.steps)} verified. {self.activity}"
            if self.speaker:
                self.speaker.say(f"Working on step {self.index+1} of {len(self.workflow.steps)}.")
            return True
        if action.pause:
            if not self.live_voice or not (self.agent or self.running or self.task):
                return False
            if self.task_stack and now - self.task_stack[0].paused_at >= self.PAUSE_TTL:
                self.task_stack[:] = [item for item in self.task_stack if now-item.paused_at < self.PAUSE_TTL]
                self._announce("Expired paused tasks removed.")
            if not self.agent and not self.running:
                remaining = Workflow(self.workflow.steps[self.index:], reviewed=True, goal=self.workflow.goal)
                self._park(control, now, None, remaining)
                return True
            if len(self.task_stack) >= self.STACK_LIMIT:
                control.release()
                if self.agent:
                    self.agent.pausing = True
                else:
                    self.pause_after_step = True
                self._announce("Cannot pause another task because three are already paused. Stopping after verification.")
                return True
            control.release()
            self.pause_after_step = True
            self.side_request = action.side
            self.side_timing = TurnTiming(action.start, final_ms) if final_ms and action.side else None
            if self.agent:
                self.agent.pausing = True
            self.activity = "Pausing after verification"
            return True
        if action.pointer:
            if (not self.live_voice or kind not in ("speech", "stream", "request")
                    or not control.armed or control.mode != "head" or self.planning
                    or action.pointer not in ("click", "double click", "right click", "hold", "release", "scroll up", "scroll down", "stop scrolling")):
                return False
        if action.local:
            # Never reinterpret model output, free dictation or a partial as an action.
            if (not self.live_voice or not self.runner or action.question
                    or kind not in ("speech", "request", "stream")
                    or (request and not finished and (not self.answer_only or self.planning))
                    or action.local not in ("calculator", "notepad", "chrome", "edge", "firefox",
                                            "file explorer", "vs code")):
                return False
            phrase = "open " + action.local
            flow = classify(phrase, self.limit)
            if not isinstance(flow, Workflow) or len(flow.steps) != 1 or flow.steps[0].tool != "open":
                return False
            session = self._session(control)
            previous, self.session = self.session, session
            if not self._authorized(control, session):
                self.session = previous
                return False
            checkpoint = None
            if request and not finished and self.current_question:
                checkpoint = (session, now+120000, self.history, self.current_question, "")
            else:
                checkpoint = self._bookmark(session, now)
            self.interrupt()
            self.saved_answer = checkpoint
            self.session = session
            self.record_input(phrase, "interrupt", TurnTiming(action.start, final_ms) if final_ms else None)
            self._stage(flow, now)
        elif action.question:
            # Bypass all action routing. Only ordinary chat can supply context.
            replacing = (request and self.live_voice and self.future
                         and self.current_question and self.answer_only and not self.planning)
            if (not (kind == "speech" or finished or replacing) or not ordinary_question(action.question)
                    or requires_disclosure_review(action.question) or self.review_questions
                    or not self.cloud or self.running or (self.future and not replacing)):
                return False
            question = action.question
            if replacing and refers_back(question):
                question = self.current_question.rstrip(".!?") + ", " + question
                if not ordinary_question(question) or requires_disclosure_review(question):
                    return False
            session = self._session(control)
            previous = self.session
            self.session = session
            if not self._authorized(control, session):
                self.session = previous
                return False
            if replacing:
                self.cancel_request()
            self.completed_stream = None
            if self.speaker:
                self.speaker.cancel.set()
            if not (self.last_answer and self.last_answer[0] == session and now < self.last_answer[1]
                    and refers_back(action.question)):
                self.history = ()
            self.follow_session = None
            self.record_input(action.question, "interrupt")
            self._ask(question, now, automatic=True)
        else:
            was_running = self.running
            history, answer = self.history, self.last_answer
            session = self._session(control)
            checkpoint = None
            if self.live_voice and session and kind in ("speech", "stream", "request"):
                if request and not finished and self.answer_only and self.current_question and not self.planning:
                    checkpoint = (session, now+120000, history, self.current_question, "")
                else:
                    checkpoint = self._bookmark(session, now)
            self.interrupt()
            self.saved_answer = checkpoint
            if (self.live_voice and action.target[0] == "speech" and history and answer
                    and answer[0] == self._session(control) and now < answer[1]):
                self.history, self.last_answer = history, answer
            self.text = ("Stopped. An operation already sent may still finish."
                         if was_running else "Stopped.")
            if self.task_stack and not action.pointer:
                control.release()
                if kind == "speech" and not checkpoint:
                    self.task_stack.clear()
                    self._announce("All paused tasks cancelled.")
                else:
                    self._announce(self.text + " Say resume for the paused task.")
        if action.pointer:
            self.record_input(action.pointer, "interrupt")
            return self._pointer(control, action.pointer, action.start, now)
        if self.log:
            self.log.emit("interruption", kind=action.target[0], followup=bool(action.question))
        return True

    def cancel_request(self):
        self._close_agent()
        if self.stream:
            if self.speaker and self.stream.playing:
                self.speaker.cancel.set()
            self.stream = None
        if self.future:
            abort = getattr(self.future, "abort_request", None)
            if abort:
                abort()
            self.future.cancel()

    def interrupt(self):
        self.discard_launch()
        self.timing = None
        self.repairing = self.repair_prompt = False
        self.attempts = ()
        self.local_results = []
        self.saved_answer = self.completed_stream = self.pending_permission = None
        self.side_request = ""
        self.side_timing = None
        self.pause_after_step = self.chat_only = False
        self.cut_reply = self.hint = None
        if self.speaker:
            self.speaker.cancel.set()
        self.history = ()
        self.current_question = ""
        self.follow_session = None
        self.last_answer = None
        if self.running:
            self.runner.cancel()
        if isinstance(self.runner, Runner):
            self.runner.end_execution()
        self.cancel_request()
        if self.request:
            self.request.ticket = self.capture_ticket = None
            self.request.clear()
        self.future = self.task = self.session = self.workflow = None
        self.planning = False
        self.fast_request = ""
        self.activity = ""
        self.running = self.waiting = False
        self.proposal = self.draft = ""
        self.expiry = 0
        self.text = self.welcome

    def _authorized(self, control, session):
        return bool(session and session == self.session == self._session(control)
                    and not self.stopping.is_set() and not control.hand.down
                    and not control.held_until and not control.scroll_until
                    and (control.mode != "hand" or control.hand.wheel == "NEUTRAL"))

    def _bookmark(self, session, now):
        if self.history and self.last_answer and self.last_answer[0] == session and now < self.last_answer[1]:
            # Replay from the last completed sentence, never from a partial token.
            spoken = getattr(self.speaker, "spoken", "")
            offset = getattr(self.speaker, "completed", 0)
            rest = ""
            if (isinstance(spoken, str) and type(offset) is int
                    and " ".join(self.last_answer[2].split()).startswith(" ".join(spoken.split()))):
                rest = spoken[offset:].strip()
            return (session, self.last_answer[1], self.history, "", self.last_answer[2], rest)

    def _prompt(self, message):
        if self.timing:
            self.timing.prompt = clock() if message else None
        return message

    def _submit_plan(self, fn, *args):
        if self.timing:
            return self.pool.submit(self.timing.measure, fn, *args)
        return self.pool.submit(fn, *args)

    def _stage(self, workflow, now):
        # A follow-on app launch can arrive after playback was already cut.
        # Keep ordinary conversation separate from tool output and approvals.
        if self.live_voice and self.session and workflow.steps[0].tool in ("open", "focus", "ensure", "uia", "web"):
            bookmark = self._bookmark(self.session, now)
            if bookmark:
                self.saved_answer = bookmark
        self.history = ()
        if not self.session:
            self.text = "Arm GLIDE with Ctrl+Shift+G, then repeat the request."
            return
        if isinstance(self.runner, Runner):
            try:
                if self.runner.workspace_session != self.session:
                    self.runner.workspace = None
                    self.runner.workspace_session = self.session
                self.runner.prepare(workflow)
            except (Refused, OSError) as exc:
                self.session = None
                self.text = str(exc) if isinstance(exc, Refused) else "Window unavailable."
                return
        self.local_results = []
        self.attempts = ()
        self.repairing = self.repair_prompt = False
        self.workflow = workflow.check(self.limit)
        self.recoveries = 0
        self.index = 0
        self.task = workflow.steps[0]
        self.deadline = now + 60000
        self.activity = ""
        permission = agent_discovery.grant(workflow)
        trusted = permission and permission.is_file()
        self.proposal = self._prompt(workflow.label if workflow.approval and not trusted else "")
        self.pending_permission = permission if self.proposal else None
        if self.pending_permission:
            self.proposal += " · Remember this exact action on this PC"
        self.expiry = now + (15000 if self.proposal else 1500)
        self.text = (self.proposal + " — Y to confirm or X to cancel."
                     if self.proposal else "Working...")

    def _announce(self, message):
        self.text = message
        if self.speaker:
            self.speaker.say(message)

    def _park(self, control, now, media, remaining=None, completed=False):
        session, agent, side = self.session, self.agent, self.side_request
        side_timing = self.side_timing
        deadline = self.agent_deadline if agent else self.deadline
        from agent_autonomy import Unclear
        refused = unclear = False
        full = len(self.task_stack) >= self.STACK_LIMIT
        if not full and agent and agent.corrections:
            try:
                agent.private_history |= agent.revise()
                completed = False
            except Unclear:
                unclear = True
            except Refused:
                refused = True
        control.release()
        # The pointer controller releases drags. Confirm keyboard release too.
        if not control.client.release_all(timeout=.35):
            self.interrupt()
            self._announce("Input release unconfirmed. Stopped without starting another task.")
            return
        # Drop foreground state and close both native workers before admitting
        # another request. Only a verified suffix can be resumed.
        self.interrupt()
        self.last_task_status = None
        if full:
            self._announce("Current task stopped. Three tasks are already paused. Say resume to return to one.")
            return
        if refused:
            self._announce("Correction refused. Task stopped without saving or starting another task.")
            return
        if not completed and (not agent or agent.verified < agent.limit):
            self.task_stack.append(PausedTask(session, now, deadline-now, agent, remaining))
            count = len(self.task_stack)
            notice = "Task paused." if count == 1 else f"{count} tasks paused."
        else:
            notice = "Task finished." if completed else "Step limit reached."
        if unclear:
            notice += " Unclear edit discarded. Original request kept."
        self._announce(notice)
        self.follow_session = session
        if side and self._session(control) == session and not self.stopping.is_set():
            self.session = session
            self.record_input(side, "interrupt", side_timing)
            self.review(side, control, media)
            self.text = notice + " " + self.text

    def _resume(self, control, now):
        from agent_autonomy import CORRECT
        if self.agent or self.running or self.task or self.future or self.proposal or self.draft:
            return
        if not self.task_stack or not self._authorized(control, self.session):
            self._announce("No paused task available in this session.")
            return
        self.task_stack[:] = [f for f in self.task_stack if f.session == self.session
                              and 0 <= now-f.paused_at < self.PAUSE_TTL and f.remaining_ms > 0]
        if not self.task_stack:
            self._announce("Paused task expired or session changed.")
            return
        frame = self.task_stack.pop()
        self.history = ()
        self.saved_answer = self.last_answer = self.pending_permission = None
        self.follow_session = self.last_task_status = None
        self.answer_only = False
        if isinstance(self.runner, Runner) and self.runner.browser:
            self.runner.browser.scope = uuid.uuid4().hex
        try:
            if frame.agent:
                if frame.agent.verified >= self.limit:
                    raise Refused("Paused task is out of steps.")
                agent = self.agent = frame.agent.resume()
                agent.limit = min(self.limit, agent.limit)
                self.agent_deadline = now + frame.remaining_ms
                if agent.local is None and (self.review_questions or agent.private_history
                                            or requires_disclosure_review(agent.goal)):
                    self.private_turn = True
                    self.agent_result = CORRECT
                    self.expiry = min(self.agent_deadline, now+15000)
                    self.proposal = self._prompt(f"Share the request and step history with {self.provider}?\n{agent.goal}")
                    self.text = self.proposal + "\nY allows once. X stops."
                else:
                    self._advance_agent(now)
            else:
                self._stage(frame.workflow.check(self.limit), now)
                if not self.task:
                    return
                self.deadline = now + frame.remaining_ms
                self.pending_permission = None
                self.proposal = self._prompt(frame.workflow.label)
                self.expiry = min(self.deadline, now+15000)
                self.text = self.proposal + " — Y approves once. X stops."
            notice = "Resuming paused task."
            if self.task_stack:
                notice += f" Still paused: {len(self.task_stack)}."
            self.text = notice + " " + self.text
        except Refused as exc:
            self.interrupt()
            self._announce(str(exc))

    def _close_agent(self):
        if self.agent:
            self.agent.close()
            self.agent = None
        self.agent_result = None

    def _start_agent(self, text, now, local=None):
        from agent_autonomy import Agent
        self.answer_only = False
        self.agent = Agent(text, self.runner, self.limit, self.retry_limit, local=local)
        self.agent_deadline = now + 120000
        self._advance_agent(now)

    def _advance_agent(self, now, result=None):
        self.agent_result = None
        self.task = None
        self.proposal = ""
        self.planning = True
        self.sent_at = now
        self.expiry = min(self.agent_deadline, now + 28000)
        self.activity = self.text = ("Reviewing the last step" if result is not None
                                     else "Discovering available tools")
        self.agent.timing = self.timing
        self.future = self.pool.submit(self.agent.advance, result)

    def _agent_outcome(self, result, now):
        agent = self.agent
        self.last_task_status = (self.session, now+120000,
            agent.verified + int(type(result) is Outcome and result.verified is True),
            agent.verified + len(agent.pending))
        if (agent.local is None and not agent.pausing and not agent.corrections and type(result) is Outcome and
                ((result.verified and (agent.more or len(agent.pending) > 1))
                 or (not result.verified and agent.retries and
                     (result.missing_window or result.observation in ("empty", "unavailable"))))
                and (self.review_questions or agent.private_history or requires_disclosure_review(agent.goal))):
            self.agent_result = result
            self.task = self.workflow.steps[self.index]
            self.expiry = min(self.agent_deadline, now + 15000)
            self.proposal = self._prompt(f"Share the request and step status again with {self.provider}?")
            self.text = self.proposal + " Y continues. X stops."
            self.activity = ""
            return
        self._advance_agent(now, result)

    def _clarification_expiry(self, now):
        if self.speaker and self.speaker.muted():
            return self.agent_deadline
        return min(self.agent_deadline, now + 30000)

    def _poll_agent(self, key, control, now, media=None):
        from agent_autonomy import CORRECT, End, Unclear
        agent = self.agent
        if agent.clarifying and self.expiry == self.agent_deadline:
            self.expiry = self._clarification_expiry(now)
        expired = now >= min(self.expiry, self.agent_deadline)
        if key in (88, 120) or expired or not self._authorized(control, self.session):
            self.interrupt()
            if expired and agent.clarifying and key not in (88, 120):
                self._announce("Clarification timed out. Task stopped.")
                return self.text
            self.text = "Agent stopped. No further steps will start."
            return self.text
        continuing = self.agent_result is CONTINUE
        if agent.clarifying and not (agent.corrections or agent.pausing):
            return
        editing = agent.corrections or agent.pausing
        if self.agent_result is not None and not continuing and not (editing and self.agent_result is CORRECT):
            if key in (89, 121) or editing:
                # With an edit queued, advance only records the verified receipt.
                self._advance_agent(now, self.agent_result)
            return
        if self.future and not self.future.done():
            return
        future, self.future = self.future, None
        self.planning = False
        self.activity = ""
        try:
            decision = future.result() if future else CORRECT
            if agent.pausing and (type(decision) is not End or decision.success):
                return self._park(control, now, media, completed=type(decision) is End)
            if (agent.corrections or continuing) and (type(decision) is not End or decision.success):
                if agent.verified >= agent.limit:
                    self._finish_tool("Step limit reached. Correction could not be applied.")
                    return
                self.pending_permission = self.task = None
                self.proposal = ""
                agent.clarifying = False
                if continuing and not agent.corrections:
                    if not agent.worker and agent.verified:
                        return self._finish_tool("Original task already finished.")
                    review = agent.private_history or requires_disclosure_review(agent.goal)
                else:
                    try:
                        review = agent.revise()
                    except Unclear as exc:
                        agent.clarifying = True
                        self.agent_result = CORRECT
                        self._announce(f"{exc} Rephrase the change, say continue for the original task, or stop.")
                        self.expiry = self._clarification_expiry(now)
                        return
                if review or self.review_questions:
                    self.private_turn = True
                    self.agent_result = CORRECT
                    self.expiry = min(self.agent_deadline, now + 15000)
                    self.proposal = self._prompt(f"Share revised request and step history with {self.provider}?\n{agent.goal}")
                    self.text = self.proposal + "\nY allows once. X stops."
                else:
                    expires = self.expiry
                    self._advance_agent(now, CORRECT)
                    if future:
                        self.expiry = expires
                    self.activity = self.text = ("Continuing original task." if continuing else
                                                 "Correction received. Updating remaining steps.")
                return
            if type(decision) is End:
                count = agent.verified
                prefix = (("1 step verified. " if count == 1 else f"{count} steps verified. ") if count else "")
                self._finish_tool(prefix + decision.message)
            elif type(decision) is Reply and not decision.action and not agent.history:
                self._close_agent()
                self.text = decision.text
                self.follow_session = self.session
                self.record_reply("cloud", private=True)
                if self.speaker:
                    self.speaker.say(self.text)
            elif type(decision) is Workflow and (decision.reviewed is True or agent.local is not None):
                if agent.unchanged:
                    if decision.steps != self.workflow.steps[self.index+1:]:
                        raise Refused("Pending task changed.")
                    self.index += 1
                    self.task = decision.steps[0]
                    self.expiry = min(self.agent_deadline, now + 1500)
                    self.activity = self.text = f"{agent.verified} verified. Continuing approved plan."
                else:
                    self._stage(decision, now)
                    if not self.session:
                        self._close_agent()
                        return
                    self.deadline = self.agent_deadline
                    if agent.history or agent.more or agent.corrected or agent.resumed:
                        # A remembered single action does not authorize a new sequence.
                        self.pending_permission = None
                        self.proposal = self._prompt(decision.label)
                        if agent.more:
                            self.proposal += "\nMore planning will follow this observation."
                        self.text = self.proposal + "\nY approves these steps. X stops."
                        self.expiry = min(self.deadline, now + 15000)
            else:
                raise Refused("Invalid agent response.")
        except Exception as exc:
            reason = str(exc) if isinstance(exc, (AssistantError, Refused)) else "Agent interrupted."
            self._finish_tool(f"{agent.verified} steps verified. {reason}")

    def _begin_repair(self, now):
        import agent_dynamic
        self.repair_prompt = False
        self.proposal = ""
        self.repairing = self.planning = True
        self.recoveries += 1
        self.expiry = min(self.deadline, now + 22000)
        self.activity = self.text = f"Finding an alternative for step {self.index+1}"
        self.future = self._submit_plan(agent_dynamic.repair, self.workflow, self.index,
                                       self.attempts, self.runner, self.limit)
        if self.log:
            self.log.emit("repair_start", step=self.index+1, attempt=self.recoveries)

    def _recover_read(self, result, now):
        if (not self.workflow.goal or not self.cloud or self.recoveries >= self.retry_limit
                or self.pause_after_step or now + 1500 >= self.deadline
                or self.workflow.steps[self.index].tool != "mcp"
                or result.observation not in ("empty", "unavailable")):
            return False
        self.activity = ""
        self.task = self.workflow.steps[self.index]
        self.attempts += ((self.task, result.observation),)
        self.pending_permission = None
        if self.review_questions or requires_disclosure_review(self.workflow.goal):
            self.repair_prompt = True
            self.expiry = min(self.deadline, now + 15000)
            self.proposal = self._prompt(f"Retry planning with {self.provider}?")
            self.text = (result.message + " " + self.proposal +
                         " Y shares the original request and read status again. X stops.")
        else:
            self._begin_repair(now)
        return True

    def _poll_repair(self, now):
        if not self.future.done():
            return
        future, self.future = self.future, None
        self.repairing = self.planning = False
        self.activity = ""
        try:
            revised = future.result()
            if (type(revised) is not Workflow or not revised.reviewed
                    or revised.goal != self.workflow.goal
                    or revised.steps[:self.index] != self.workflow.steps[:self.index]
                    or revised.steps[self.index+1:] != self.workflow.steps[self.index+1:]
                    or revised.steps[self.index].tool != "mcp"):
                raise Refused("Invalid replacement.")
            self.workflow = revised.check(self.limit)
        except Exception:  # A failed or cancelled planning worker cannot authorize dispatch.
            self.task = None
            self._finish_tool(f"Step {self.index+1} had no safe alternative. {self.index} steps verified.")
            return
        self.task = revised.steps[self.index]
        permission = agent_discovery.grant(Workflow((self.task,), reviewed=True))
        trusted = (permission and permission.is_file()
                   and all(step.tool == "mcp" for step in revised.steps[self.index+1:]))
        self.pending_permission = None
        self.expiry = min(self.deadline, now + (1500 if trusted else 15000))
        if not trusted:
            self.proposal = self._prompt(f"Replace {self.attempts[-1][0].label} with {self.task.label}?")
            self.text = self.proposal + " Y approves once. X stops."
        else:
            self.text = "Using a previously approved alternative."
        if self.log:
            self.log.emit("repair_ready", step=self.index+1, trusted=bool(trusted))

    def _offer_recovery(self, now):
        if self.recoveries >= self.retry_limit:
            return False
        revised = self.workflow.recover_focus(self.index, self.limit)
        if revised is None:
            return False
        self.workflow = revised
        self.recoveries += 1
        self.task = revised.steps[self.index]
        self.expiry = min(now + 15000, self.deadline)
        self.activity = ""
        remaining = revised.steps[self.index:]
        preview = "\n".join(f"{i}. {step.label}" for i, step in enumerate(remaining, self.index+1))
        self.proposal = self._prompt(f"No matching {APPS.get(self.task.target, self.task.target)} window. Open it instead?\n"
                                     f"{self.index} verified. Remaining steps\n{preview}")
        self.text = self.proposal + "\nY to approve or X to cancel."
        return True

    def _finish_tool(self, message):
        if isinstance(self.runner, Runner):
            self.runner.end_execution()
        private_agent = self.agent is not None
        self._close_agent()
        self.repairing = self.repair_prompt = False
        self.attempts = ()
        self.pause_after_step = False
        self.side_request = ""
        self.side_timing = None
        self.pending_permission = None
        private = self.workflow and self.workflow.steps[-1].tool in ("uia", "web", "observe", "draft", "answer", "files", "workspace", "project", "revision")
        if self.workflow and any(step.tool == "mcp" for step in self.workflow.steps):
            private = True
            message = "\n".join([*self.local_results, message])[:3000]
            self.local_results = []
        self.running = False
        self.follow_session = self.session
        self.session = self.workflow = self.task = None
        self.activity = self.proposal = ""
        self.text = message
        private = private or private_agent
        self.record_reply("tool", private)
        if self.speaker and not private:
            self.speaker.say(message)

    def _update_tool(self, key, control, now, media=None):
        session = self.session
        if (key in (88, 120) or not self._authorized(control, session)
                or now >= self.deadline or (not self.running and now >= self.expiry)):
            was_running = self.running
            completed = self.index
            self.interrupt()
            self.text = "Stopped waiting. A launch may have started." if was_running else "Action cancelled."
            if completed:
                self.text += f" {completed} earlier steps verified."
            return self.text
        if self.repairing:
            return self._poll_repair(now)
        if self.repair_prompt:
            if key in (89, 121):
                self._begin_repair(now)
            return
        total = len(self.workflow.steps)
        if self.running:
            if isinstance(self.runner, Runner) and self.runner.progress:
                self.activity = self.runner.progress
            result = self.runner.poll()
            if result is None:
                return
            self.running = False
            verified = type(result) is Outcome and result.verified is True
            if self.log:
                self.log.emit("tool_end", step=self.index + 1, verified=verified,
                              elapsed_ms=now-self.tool_started)
            message = result.message if type(result) is Outcome else str(result)
            if self.agent:
                self._agent_outcome(result, now)
                return
            if verified and self.index+1 < total and self.workflow.steps[self.index].tool == "mcp":
                self.local_results.append(message[:200])
            self.last_task_status = (session, now+120000, self.index+int(verified), total)
            if not verified and type(result) is Outcome and self._recover_read(result, now):
                return
            if (not verified and type(result) is Outcome and result.missing_window is True
                    and self._offer_recovery(now)):
                return
            if self.pause_after_step and verified:
                remaining = Workflow(self.workflow.steps[self.index+1:], reviewed=True, goal=self.workflow.goal)
                return self._park(control, now, media, remaining, completed=not remaining.steps)
            if total == 1:
                self._finish_tool(message)
            elif not verified:
                self._finish_tool(f"{self.index}/{total} verified. Step {self.index+1}: {message}")
            elif self.index + 1 == total:
                self._finish_tool(f"All {total} steps verified. {message}")
            else:
                self.index += 1
                self.task = self.workflow.steps[self.index]
                self.expiry = now + 1500
                self.activity = f"Verified {self.index}/{total}"
            return
        if self.proposal and key not in (89, 121):
            return
        permission = getattr(self, "pending_permission", None)
        self.pending_permission = None
        if self.proposal and permission and permission == agent_discovery.grant(self.workflow):
            agent_discovery.remember(permission)
        task, self.task = self.task, None
        self.proposal = ""
        self.expiry = 0

        workflow, index = self.workflow, self.index

        def authorized():
            if (self.workflow is not workflow or self.index != index or clock() >= self.deadline
                    or not self._authorized(control, session) or not control.client.connected):
                return False
            # Ask the native gate again immediately before dispatch. A physical
            # override or emergency stop can happen between camera frames.
            info = control.hand.health()
            return ((info["bridge_active"] or info.get("assistant_active") is True)
                    and info["bridge_epoch"] == session[0]
                    and clock() < self.deadline and self._authorized(control, session))

        task.validate()
        if self.log:
            self.log.emit("tool_start", tool=task.tool, step=self.index + 1)
        self.tool_started = now
        if self.timing and isinstance(self.runner, Runner):
            self.running = self.runner.submit(task, authorized, timing=self.timing)
        else:
            self.running = self.runner.submit(task, authorized)
        if not self.running:
            self._finish_tool("Another tool is still busy. No further steps started.")
            return
        self.text = "Working..."
        if task.tool in ("mcp", "close", "uia", "workspace", "ensure", "project", "revision", "product"):
            self.activity = task.label
        elif task.tool == "answer":
            self.activity = "Checking Python" if task.target == "check" else "Saving answer"
        elif task.tool in ("web", "observe", "draft", "syntax"):
            self.activity = {"web": "Checking browser", "observe": "Reading Notepad",
                             "draft": "Creating local draft", "syntax": "Checking syntax"}[task.tool]
        elif task.tool in ("refresh", "status", "files", "apps"):
            self.activity = task.label
        elif task.tool in ("visit", "domain"):
            self.activity = "Opening " + {"youtube": "YouTube", "github": "GitHub"}.get(
                task.target, task.target.title())
        elif task.tool == "folder":
            self.activity = "Opening " + FOLDERS[task.target]
        else:
            self.activity = ("Switching to " if task.tool == "focus" else "Opening ") + APPS.get(task.target, task.target)
        if total > 1:
            self.activity = f"{self.index+1}/{total} · {self.activity}"

    def review(self, text, control=None, media=None):
        self.waiting = False
        # Wake-word dictation uses the same whole-phrase local commands.
        # Never turn a transcription into an unreviewed click or drag.
        self.planning = False
        self.dynamic_request = False
        self.chat_only = False
        intent = text.strip().casefold().rstrip(".!?")
        now = clock()
        if self.live_voice and intent in ("task status", "what's left", "what is pending", "what did you do"):
            last = self.last_task_status
            self.text = (f"{last[2]} of {last[3]} steps verified." if last and
                         last[0] == self.session and now < last[1] else "No recent task in this session.")
            if self.task_stack:
                self.text += f" Paused tasks: {len(self.task_stack)}."
            self.follow_session = self.session
            self.record_reply("local")
            if self.speaker:
                self.speaker.say(self.text)
            return
        if self.live_voice and (intent in CLEAR or (intent == "stop" and self.task_stack)):
            self.task_stack.clear()
            self.interrupt()
            control.release()
            self._announce("All tasks stopped.")
            return
        if self.live_voice and intent in RESUME and (self.task_stack or intent.endswith("task")):
            self._resume(control, now)
            return
        if self.live_voice and intent in ("continue explaining", "resume explanation", "continue"):
            saved = self.saved_answer
            if saved and self._authorized(control, self.session) and saved[0] == self.session and now < saved[1]:
                self.saved_answer = None
                self.history = saved[2]
                if saved[3]:
                    # Restart only the original answer request. Never re-route through tools.
                    if self.cloud and not self.review_questions and not requires_disclosure_review(saved[3]):
                        self._ask(saved[3], now, automatic=True)
                    else:
                        self.text = "Please ask the question again for review."
                    return
                else:
                    self.last_answer = (self.session, saved[1], saved[4])
                    if saved[5] and self.speaker:
                        self.text = saved[4]
                        self.follow_session = self.session
                        if self.speaker.start_stream():
                            self.speaker.append_stream(saved[5])
                            self.speaker.end_stream()
                            return
                        self.text = saved[5]
                        return
                    text = "continue explaining"
        command = interpret(text)
        local = command in {"center", "calibrate", "head mode", "hand mode",
                            "release", "scroll up", "scroll down", "stop scrolling"}
        if control is not None and (local or (media is not None and command in MEDIA)):
            if not self.session or self.session != self._session(control):
                self.text = "Arm GLIDE with Ctrl+Shift+G, then repeat the request."
                if command == "calibrate":
                    control.message = "Paused · Ctrl+Shift+G to arm" if not control.armed else "Session changed · Try again"
                    self.text = control.message
                return
            now = clock()
            if command in MEDIA:
                control.message = media.submit(command, control, now, now)
            else:
                control.message = command.capitalize()
                control.onset(now)
                control.command(command, now, now)
            self.text = control.message
            self.session = None
            return
        social = small_talk(text)
        if social:
            if self.session and not self._authorized(control, self.session):
                return
            self.text = social
            self.record_reply("local")
            self.follow_session = self.session
            if self.speaker:
                self.speaker.say(social)
            return
        self.chat_only = self.live_voice and languages.multilingual(text)
        if self.runner and text.strip() and not self.chat_only:
            # A near match to a private screen read must never fall through to cloud chat.
            inspection = re.fullmatch(
                r"(?:check|find|explain) (?:the )?(?:errors?|alerts?) (?:in|on) (?:the )?(.+)",
                " ".join(text.lower().split()).rstrip("?!."))
            if inspection:
                if inspection[1] not in ("notepad", "note pad"):
                    self.text = "I couldn't identify the window. Try ‘Check Notepad for errors’."
                    self.follow_session = self.session
                    self.record_reply("local")
                    if self.speaker:
                        self.speaker.say(self.text)
                    return
                text = "Check Notepad for errors"
            try:
                intent = normalize_request(text).lower()
                if intent in ("save last answer", "save the last answer", "check last python answer"):
                    if (not self.last_answer or not self.session or self.session != self.last_answer[0]
                            or clock() >= self.last_answer[1]):
                        raise Refused("No recent answer in this armed session.")
                    action = "save" if intent.startswith("save") else "check"
                    self._stage(Workflow((Plan("answer", action, self.last_answer[2]),)), clock())
                    return
                catalog = self.runner.catalog if isinstance(self.runner, Runner) else ()
                native = isinstance(self.runner, Runner) and self.runner.desktop and self.session
                paired = isinstance(self.runner, Runner) and self.runner.browser is not None
                if paired:
                    self.runner.browser.scope = uuid.uuid4().hex
                try:
                    task = classify(text, self.limit, catalog, browser=paired)
                    if paired and task == "planner" and self.history and refers_back(text) and ordinary_question(text):
                        task = None
                    if paired and task == "planner":
                        self.dynamic_request = True
                except Refused:
                    lookup = agent_discovery.lookup(text) if native else None
                    if not lookup:
                        raise
                    self.planning = True
                    self.answer_only = False
                    self.sent_at = clock()
                    self.expiry = self.sent_at + 12000
                    self.activity = self.text = "Checking installed apps and websites"
                    self.future = self._submit_plan(agent_discovery.resolve, *lookup)
                    return
                if (task is None and self.cloud and self.session and isinstance(self.runner, Runner)
                        and not ordinary_question(text) and not (self.history and refers_back(text))):
                    self.dynamic_request = True
                    task = "planner"
            except Refused as exc:
                self.follow_session = self.session
                self.session = None
                self.text = str(exc)
                self.record_reply("local")
                if self.speaker:
                    self.speaker.say(self.text)
                return
            if isinstance(task, Workflow):
                if native and len(task.steps) > 1:
                    self._start_agent(text, clock(), local=task)
                else:
                    self._stage(task, clock())
                return
            if task == "planner":
                if not self.session:
                    self.text = "Arm GLIDE with Ctrl+Shift+G, then repeat the request."
                    return
                self.planning = True
        if not self.cloud:
            self.text = "Local tools only. Configure a model provider for general questions."
            return
        text = text.strip()
        now = clock()
        if not text:
            self.text = "No request captured."
            return
        if self.stopping.is_set() or (self.session and control is not None
                                     and not self._authorized(control, self.session)):
            self.text = "Session changed. No request sent."
            return
        if (self.review_questions or requires_disclosure_review(text)
                or (self.chat_only and not ordinary_question(text))):
            self.history = ()
            if self.log:
                self.log.emit("review_required", reason="manual_mode" if self.review_questions else "sensitive")
            self.private_turn = True
            self.draft = self._prompt(text)
            self.expiry = now + 30000
            self.text = f"Share this text with {self.provider}? Y allows once. X discards.\\n" + text
            return
        if self.planning:
            self._plan(text, now)
            return
        recent = (self.last_answer and self.last_answer[0] == self.session
                  and now < self.last_answer[1] and self.history)
        if not recent or not refers_back(text):
            self.history = ()
        if not self.history and FOLLOW.fullmatch(text):
            self.text = "Which topic should I explain?"
            self.follow_session = self.session
            self.record_reply("local")
            if self.speaker:
                self.speaker.say(self.text)
            return
        self._ask(text, now, automatic=bool(self.session and (ordinary_question(text) or self.history)))

    def _plan(self, text, now):
        self.history = ()
        self.answer_only = False
        self.sent_at = now
        self.expiry = now + 20000
        self.text = f"Asking {self.provider}..."
        self.activity = "Planning steps"
        if isinstance(self.runner, Runner) and self.runner.desktop and self.session:
            self._start_agent(text, now)
            return
        if getattr(self, "dynamic_request", False):
            import agent_dynamic
            self.activity = "Discovering available tools"
            self.future = self._submit_plan(agent_dynamic.plan, text, self.limit, self.runner)
            return
        self.future = self._submit_plan(propose, text, self.limit)

    def _ask(self, question, now, *, automatic=False):
        self.answer_only = automatic
        if self.log:
            self.log.emit("question_start", automatic=automatic, context=len(self.history))
        self.saved_answer = None
        self.current_question = question if automatic else ""
        self.sent_at = now
        fast = route(question) == "fast"
        self.activity = "Thinking" if fast else "Reasoning"
        self.fast_request = question if fast else ""
        self.completed_stream = None
        if self.live_voice and (automatic or self.chat_only or ordinary_question(question)):
            self.stream = streaming.AnswerStream()
            self.future = self.pool.submit(streaming.answer, question, publish=self.stream.publish, **self._context())
        else:
            self.stream = None
            self.future = self.pool.submit(resolve, question, **self._context())
        self.expiry = now + 20000
        self.text = f"Asking {self.provider}..."

    def _context(self):
        return {"history": self.history} if self.answer_only and self.history else {}

    def update(self, key, control=None, media=None):
        now = clock()
        if self.timing and (self.draft or self.proposal) and key in (89, 121, 88, 120):
            self.timing.decision(now)
        if self.saved_answer and (self.saved_answer[0] != self._session(control) or now >= self.saved_answer[1]):
            self.saved_answer = None
        if self.task_stack and self.task_stack[-1].session != self._session(control):
            self.task_stack.clear()
            self.text = "Paused tasks expired after session change."
        if self.last_answer and (self.last_answer[0] != self._session(control) or now >= self.last_answer[1]):
            self.last_answer = None
            self.history = ()
        if self.agent and (self.future or self.agent_result is not None or
                           ((self.agent.corrections or self.agent.pausing) and not self.running)):
            return self._poll_agent(key, control, now, media)
        if self.task or self.running:
            return self._update_tool(key, control, now, media)
        cancel = key in (88, 120)
        if cancel:
            self.cut_reply = None
        if self.waiting and (cancel or now >= self.capture_deadline):
            self.interrupt()
            if self.log:
                self.log.emit("capture_cancelled", timeout=not cancel)
            return "Listening cancelled." if cancel else "Microphone timed out. Try again."
        if self.session and (self.session != self._session(control) or control.hand.down
                             or control.held_until or control.scroll_until):
            self.session = None
        if self.proposal:
            if cancel or now >= self.expiry or not self._valid(control):
                self.proposal = ""
                self.text = "Action cancelled."
            elif key in (89, 121):
                action, self.proposal = self.proposal, ""
                self.text = "Confirmed: " + action
                if action in MEDIA:
                    control.message = media.submit(action, control, now, now)
                elif action in COMMANDS:
                    # Confirmation targets the current pointer, never a position
                    # cached before the network round trip.
                    control.onset(now)
                    control.message = action
                    control.command(action, now, now)
            return
        if self.future and (cancel or now >= self.expiry):
            self.cancel_request()
            self.current_question = ""
            self.future = None
            self.fast_request = ""
            self.activity = ""
            self.planning = False
            self.text = "Request cancelled. Any late answer will be ignored."
            return
        if self.speaker and cancel:
            self.speaker.cancel.set()
        if self.draft:
            if cancel or now >= self.expiry:
                self.draft = ""
                self.session = None
                self.expiry = 0
                # A discard is a transient status, never an assistant reply.
                self.text = self.welcome
                return "Discarded locally."
            elif key in (89, 121):
                self.sent_at = now
                if self.planning:
                    if not self._authorized(control, self.session):
                        self.interrupt()
                        self.text = "Session changed. No request sent."
                        return
                    self._plan(self.draft, now)
                else:
                    self._ask(self.draft, now)
                self.draft = ""
        if self.future and (self.answer_only or self.stream) and not self._authorized(control, self.session):
            self.interrupt()
            self.text = "Session changed. Answer discarded."
            return
        if self.future and self.stream and not self.future.done():
            first = not self.stream.shown
            partial = self.stream.drain(self.speaker)
            if first and partial and self.log:
                self.log.emit("first_text", elapsed_ms=now-self.sent_at)
            if partial:
                self.text = partial
                self.activity = "Answering"
        if self.future and self.future.done():
            self.activity = ""
            planning, self.planning = self.planning, False
            original, self.fast_request = self.fast_request, ""
            try:
                reply = self.future.result()
                if self.log:
                    self.log.emit("model_end", elapsed_ms=now-self.sent_at, planning=planning)
                if planning and getattr(self, "dynamic_request", False) and type(reply) is Reply:
                    if reply.action or not self._authorized(control, self.session):
                        raise AssistantError("Session changed. Response discarded.")
                    self.text = reply.text
                    self.follow_session = self.session
                    self.record_reply("cloud", private=True)
                    if self.speaker:
                        self.speaker.say(self.text)
                elif planning:
                    if (type(reply) is not Workflow or reply.reviewed is not True
                            or not self._authorized(control, self.session)):
                        raise AssistantError("Plan expired or invalid. No action taken.")
                    self._stage(reply, now)
                elif not isinstance(reply, Reply):
                    raise AssistantError("Invalid reply. No action taken.")
                elif original and reply.needs_reasoning and not reply.action and not self.stopping.is_set():
                    # Only the original question can be sent again.
                    # Keep the original deadline and allow at most one upgrade.
                    self.activity = "Reasoning"
                    self.future = self.pool.submit(resolve, original, deep=True, **self._context())
                    return
                elif reply.action and (self.answer_only or self.stream):
                    raise AssistantError("Expected an answer. No action taken.")
                elif reply.action:
                    self.proposal = self._prompt(reply.action)
                    if reply.action in COMMANDS and self._valid(control):
                        self.expiry = now + 10000
                        self.text = f"Proposed: {reply.action.upper()}   Y confirm / X cancel (10s)"
                        if reply.action in ("click", "double click", "right click", "hold"):
                            self.text += "\nAim first. Y uses the current cursor position."
                    else:
                        self.proposal = ""
                        self.text = "Session changed or tracking unavailable. No action taken."
                else:
                    self.text = reply.text
                    self.record_reply("cloud", private=not self.answer_only)
                    if self.session and self.session == self._session(control):
                        self.last_answer = (self.session, now + 120000, reply.text)
                        self.follow_session = self.session
                        if self.answer_only and self.current_question:
                            self.history = (*self.history[-1:], (self.current_question, reply.text[:800]))
                    # Keep spoken release and stop available during an active drag or scroll.
                    if self.stream:
                        if not self.stream.shown and self.log:
                            self.log.emit("first_text", elapsed_ms=now-self.sent_at)
                        self.stream.drain(self.speaker, final=self.text)
                        if self.speaker and self.stream.playing:
                            self.completed_stream = ((self.future, self.session), self.speaker.sequence, now)
                    elif self.speaker and not (control and (control.held_until or control.scroll_until)):
                        self.speaker.say(self.text)
            except (AssistantError, Refused) as error:
                if self.stream and self.stream.playing and self.speaker:
                    self.speaker.cancel.set()
                self.text = str(error)
                if self.log:
                    self.log.emit("request_failed", error=type(error).__name__)
            self.stream = None
            self.current_question = ""
            if not planning:
                try:
                    print("GLIDE:", self.text)
                except UnicodeEncodeError:
                    pass  # Legacy Windows console code pages may not support the response script.
            self.future = None


class CameraFeed:
    """Camera I/O may block. Only the control loop has access to native input."""

    def __init__(self, index, mode):
        self.condition = Condition()
        self.mode = mode
        self.latest = None
        self.stop = Event()
        self.worker = Thread(target=self.capture, args=(index,), daemon=True, name="GLIDE camera")
        self.worker.start()

    def capture(self, index):
        try:
            with ExitStack() as resources:
                camera = HybridTracker(camera_index=index, enable_face=True, enable_hands=True,
                                       hand_edge_padding=True, refine_landmarks=False)
                resources.callback(camera.stop)
                if not camera.start():
                    print("GLIDE: Camera unavailable. Continuing with voice only.")
                    return
                while not self.stop.is_set():
                    with self.condition:
                        mode = self.mode
                    frame = camera.read_with_status(run_face=mode == "head", run_hand=mode == "hand")
                    with self.condition:
                        if self.mode == mode:
                            self.latest = frame
                            self.condition.notify()
                    if not frame.is_usable:
                        self.stop.wait(.04)
        except Exception as exc:
            print(f"GLIDE: Camera stopped ({type(exc).__name__}). Continuing with voice only.")

    def read(self, mode):
        with self.condition:
            if self.mode != mode:
                self.mode, self.latest = mode, None
            # Bound the wait even if a webcam driver blocks indefinitely.
            self.condition.wait_for(lambda: self.latest is not None, timeout=.12)
            frame, self.latest = self.latest, None
        if frame is None and self.worker.is_alive():
            return TrackerFrame(None, 0, 0, perf_counter(), status=FrameStatus.CAMERA_PROCESSING_STALL)
        return frame

    def close(self):
        self.stop.set()
        self.worker.join(timeout=.5)


def run(args, link=None):
    if sys.platform != "win32":
        raise RuntimeError("Use tools/assistant.py for text chat outside Windows.")
    if not args.engine.is_file():
        raise RuntimeError("Build gestureflow_core first.")
    args.desktop = True
    args.hands_free = args.assistant and not getattr(args, "wake_word", False)
    args.live_voice = False
    args.engines = ("vosk",)
    args.question = args.speaker = args.session_log = None
    args.mic_paused = Event()
    args.ambient_enabled = Event()
    args.follow_until = 0
    with ExitStack() as stack:
        camera = None
        if not args.voice_only:
            camera = CameraFeed(args.camera, args.mode)
            stack.callback(camera.close)
        endpoint = rf"\\.\pipe\gestureflow-input-bridge-{uuid.uuid4().hex}"
        proc = subprocess.Popen([str(args.engine.resolve()), "--hand-only", "--enable-hand-buttons",
                                 "--voice-controls", *(["--hands-free"] if args.hands_free else []),
                                 "--parent-pid", str(os.getpid()),
                                 "--endpoint", endpoint],
                                env={k: v for k, v in os.environ.items()
                                     if not k.upper().endswith("_API_KEY") and k.upper() != "GLIDE_PROVIDER_KEY"})
        stack.callback(stop_engine, proc)
        client = InputClient(endpoint=endpoint, auto_reconnect=False, auto_recover_quarantine=False)
        stack.callback(close_session, client)
        if not client.connect(timeout=4) or not client.backend_ready or not client.paused:
            raise RuntimeError("Cannot open paused desktop session.")
        control = UnifiedControl(client, args.mode)
        control.voice_only = camera is None
        info = control.hand.health()
        if args.hands_free and not info.get("hands_free"):
            raise RuntimeError("Rebuild gestureflow_core for hands-free mode, or use --wake-word.")
        if (info["bridge_active"] and not args.hands_free) or not info.get("voice_controls"):
            raise RuntimeError("Invalid native session. Rebuild the Windows engine.")
        stop = Event()
        runtime = speaker = None
        detail = activity = pending_speech = ""
        if args.assistant:
            feedback = "silent" if args.no_speech else args.feedback
            if feedback != "silent":
                speaker = Speaker(feedback=feedback)
                stack.callback(speaker.close)

            def read_output(stream, messages):
                with stream:
                    for line in stream:
                        marker, _, record = line.partition("\t")
                        kind, _, payload = record.partition("\t")
                        if marker == "GLIDE" and kind in ("model", "reply", "error", "interrupt", "stop"):
                            try:
                                messages.put((kind, json.loads(payload)))
                            except ValueError:
                                continue
                        else:
                            print(line, end="")

            import win32api
            import win32event
            pointer_name = "Local\\GLIDE-Pointer-" + uuid.uuid4().hex
            pointer_mutex = win32event.CreateMutex(None, False, pointer_name)
            stack.callback(pointer_mutex.Close)
            from glide_native import EXE
            from glide_assistant import _credentials
            key_value, config = _credentials(ROOT / ".env")
            env = {k: v for k, v in os.environ.items() if k.upper() in {
                "SYSTEMROOT", "WINDIR", "LOCALAPPDATA", "USERPROFILE", "TEMP", "TMP", "PATH", "PATHEXT", "COMSPEC",
                "APPDATA", "GLIDE_PRIVATE", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMDATA",
                "GLIDE_REFLEX_MODEL", "GLIDE_LOCAL_NGL", "GLIDE_VISION_MODEL", "GLIDE_VISION_MMPROJ",
                "GLIDE_ONEJEV_MODEL", "GLIDE_ONEJEV_MMPROJ", "GLIDE_VISION_MAX_TOKENS", "GLIDE_ALLOW_MOUSE"}}
            env.update(GLIDE_PROVIDER=config.provider, GLIDE_POINTER_MUTEX=pointer_name, GLIDE_FEEDBACK=feedback,
                       GLIDE_CONVERSATION_LOG="0" if getattr(args, "no_conversation_log", False) else "1",
                       GLIDE_MAX_AGENT_STEPS=str(config.steps), GLIDE_TIMEOUT=str(args.autonomous_timeout))
            if key_value:
                env["GLIDE_PROVIDER_KEY"] = key_value
            if config.reasoning:
                env["GLIDE_REASONING_MODEL"] = config.reasoning
            if config.fast:
                env["GLIDE_FAST_MODEL"] = config.fast
            if config.provider == "groq" and key_value:
                # Forward optional credentials only to the resident process.
                names = ("GEMINI_API_KEY", "GLIDE_VISION_API_KEY", "GLIDE_VISION_PROVIDER", "GLIDE_VISION_MODEL")
                vision = {}
                try:
                    for line in (ROOT / ".env").read_text(encoding="utf-8-sig").splitlines():
                        name, sep, value = line.partition("=")
                        if sep and name.strip() in names:
                            vision[name.strip()] = value.strip().strip("\"'")
                except FileNotFoundError:
                    pass
                vision.update({k: os.environ[k] for k in names if os.getenv(k)})
                second = vision.get("GLIDE_VISION_API_KEY") or vision.get("GEMINI_API_KEY")
                if second:
                    env.update(GLIDE_VISION_API_KEY=second,
                               GLIDE_VISION_PROVIDER=vision.get("GLIDE_VISION_PROVIDER") or "gemini",
                               GLIDE_VISION_MODEL=vision.get("GLIDE_VISION_MODEL", ""))
            env_mouse = "1" if os.getenv("GLIDE_ALLOW_MOUSE") == "1" else "0"
            model = config.reasoning or config.fast or ""
            chord_down = muted = False
        else:
            events = Queue(maxsize=64)
            media = Media()
            stack.callback(media.close)
            worker = Thread(target=listen, args=(args, stop, events), daemon=True)
            worker.start()
            stack.callback(worker.join, timeout=1)
            stack.callback(stop.set)
        session = stack.enter_context(ExitStack())
        stack.callback(control.release)
        if link is None:
            cv2.namedWindow(TITLE, cv2.WINDOW_AUTOSIZE)
            stack.callback(cv2.destroyWindow, TITLE)
        level, event = 0., 0
        key, ready = -1, False
        while proc.poll() is None and client.connected:
            if link and link.stop.is_set():
                break
            head = control.mode == "head"
            if camera is None:
                if stop.wait(.04):
                    break
                frame = None
            else:
                frame = camera.read(control.mode)
                if frame is None:
                    control.reset(clock())
                    control.voice_only = True
                    camera = None
            if link:
                if link.stop.is_set():
                    break
                key, typed = link.read()
            guarded = runtime is not None and env["GLIDE_ALLOW_MOUSE"] == "1"
            if guarded and win32event.WaitForSingleObject(pointer_mutex, 0) == win32event.WAIT_TIMEOUT:
                # Keep emergency stop live without moving or releasing the native pointer.
                control.assistant_active = control.hand.health().get("assistant_active") is True
                progress = None
            else:
                try:
                    progress = control.step(frame, clock(), center=key in (67, 99))
                finally:
                    if guarded:
                        win32event.ReleaseMutex(pointer_mutex)
            if progress:
                control.message = progress
                event += 1
            if args.assistant:
                pressed = all(win32api.GetAsyncKeyState(vk) & 0x8000 for vk in (0x12, 0x10, 0x20))
                if pressed and not chord_down:
                    muted = not muted
                chord_down = pressed
                enabled = control.assistant_active and not muted
                mouse = ("1" if link.allow_mouse.is_set() else "0") if link else env_mouse
                if runtime and runtime.poll() is not None:
                    raise RuntimeError(f"Native runtime exited ({runtime.returncode}). Check the console.")
                if runtime and (not enabled or env["GLIDE_ALLOW_MOUSE"] != mouse or key in (88, 120)):
                    if speaker:
                        speaker.cancel.set()
                    detail = pending_speech = ""
                    session.close()
                    runtime = None
                if enabled and runtime is None:
                    env["GLIDE_ALLOW_MOUSE"] = mouse
                    runtime = subprocess.Popen([str(EXE), "resident", args.rust_model,
                                                "vulkan" if args.rust_vulkan else "cpu"],
                                               env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                               text=True, encoding="utf-8", errors="replace")
                    messages = Queue()
                    reader = Thread(target=read_output, args=(runtime.stdout, messages), daemon=True)
                    reader.start()
                    session.callback(reader.join, timeout=1)
                    session.callback(runtime.wait, timeout=5)
                    session.callback(runtime.stdin.close)
                ready = runtime is not None
                while ready and not messages.empty():
                    kind, text = messages.get_nowait()
                    if kind == "model":
                        model = text
                        continue
                    if speaker:
                        speaker.cancel.set()
                    pending_speech = text if kind == "reply" else ""
                    detail = text
                    if text:
                        print(text)
                    event += 1
                if pending_speech and speaker and not speaker.busy.is_set():
                    speaker.say(pending_speech)
                    pending_speech = ""
                activity = f"{config.provider} · Allow mouse {'On' if mouse == '1' else 'Off'}"
                if model:
                    activity += " · " + model
                if link and typed:
                    control.message = "Use the microphone for native commands."
            else:
                while not events.empty():
                    kind, *data = events.get_nowait()
                    if kind == "ready":
                        ready = True
                    elif kind == "level":
                        level = data[0]
                    elif kind == "result":
                        _, start, _, decision = data
                        control.message = decision.command or "Ignored: " + decision.reason
                        if decision.candidate == "calibrate" and not decision.command:
                            if decision.reason == "duplicate":
                                continue
                            control.message = "Repeat calibrate"
                        if decision.reason == "too long":
                            control.message = "Continuous audio - try a headset"
                        if decision.command in MEDIA:
                            control.message = media.submit(decision.command, control, start, clock())
                        else:
                            control.command(decision.command, start, clock())
                    elif kind in ("onset", "head_onset"):
                        control.onset(data[0])
                    elif kind == "error":
                        raise RuntimeError(data[0])
                    elif kind in ("offline", "notice"):
                        control.audio_gap(clock())
                        control.message = str(data[0])
                if stop.is_set() or (not worker.is_alive() and events.empty()):
                    raise RuntimeError("Audio worker stopped.")
                feedback = media.poll()
                if feedback:
                    control.message = feedback
            status = control.pointer.status if control.armed else "paused"
            if link:
                phase = "speaking" if speaker and speaker.busy.is_set() and detail else "reply" if detail else "idle"
                link.view = View(phase, detail, control.mode, status, control.message,
                                 ready, False, level, event=event, activity=activity, ambient=ready,
                                 hands_free=args.hands_free, mic_state="ready" if ready else "muted")
                continue
            lines = [f"{control.mode.upper()} / {status.upper()} / {control.message}",
                     "Ctrl+Shift+G  Arm / pause     Ctrl+Shift+Q  Emergency stop",
                     "C  Center    Q  Quit", "Voice active" if ready else "Voice inactive"]
            panel = np.full((430, 820, 3), (32, 24, 18), np.uint8)
            if len(lines) > 14:
                lines = lines[:13] + ["See terminal for full text."]
            for i, line in enumerate(lines):
                cv2.putText(panel, line, (12, 28+i*29), cv2.FONT_HERSHEY_SIMPLEX, .54,
                            (160, 230, 180) if not i else (230, 230, 230), 1, cv2.LINE_AA)
            cv2.imshow(TITLE, panel)
            key = cv2.waitKey(1) & 255
            if key in (27, 81, 113) or cv2.getWindowProperty(TITLE, cv2.WND_PROP_VISIBLE) < 1:
                break


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--enable-cursor", action="store_true", required=True,
                        help="Enable real movement, pinch buttons and local voice actions")
    parser.add_argument("--voice-only", action="store_true", help="Skip the camera and use voice without tracking")
    parser.add_argument("--no-conversation-log", action="store_true", help="Disable local conversation recordings and diagnostics")
    parser.add_argument("--avoid-cursor", action="store_true", help="Move the folded logo away from the pointer. Hold Ctrl to pin it.")
    parser.add_argument("--watch-workspace", action="store_true", help="Track local window layout changes while hands-free is active")
    parser.add_argument("--classic-voice", action="store_true", help="Use final-only recognition with --assistant")
    parser.add_argument("--headset", action="store_true", help="Stop speech at voice onset. Use headphones to avoid echo.")
    parser.add_argument("--live-captions", action="store_true", help="Show short, filtered voice previews on the floating logo")
    parser.add_argument("--feedback", choices=("silent", "brief", "conversation"), default="conversation")
    parser.add_argument("--barge-in", action="store_true", help="Listen for stops and spoken clarifications while busy (headset recommended)")
    parser.add_argument("--no-speech", action="store_true", help="Display assistant replies silently")
    parser.add_argument("--foreground-browser", action="store_true", help="Use foreground tabs for navigation with --browser")
    parser.add_argument("--browser", action="store_true", help="Compatibility flag. Browser actions use native accessibility")
    parser.add_argument("--wake-word", action="store_true", help="Keep manual arming and Hey Glide mode")
    parser.add_argument("--autonomous", action="store_true",
                        help="Alias for --assistant")
    parser.add_argument("--autonomous-timeout", type=int, default=120, help="Task deadline in seconds (10–300)")
    parser.add_argument("--assistant", action="store_true", help="Run hands-free Rust agent (can share screen text and images with the configured provider)")
    parser.add_argument("--review-questions", action="store_true", help="Legacy review mode (incompatible with native execution)")
    parser.add_argument("--mode", choices=("head", "hand"), default="head")
    parser.add_argument("--liquid", action="store_true",
                        help="Refract pixels behind the panel locally. Excludes GLIDE from screen recordings.")
    parser.add_argument("--classic", action="store_true", help="Use the original OpenCV status window")
    parser.add_argument("--native", action="store_true",
                        help="Use Rust voice, UIA and app planning with live captions and cursor avoidance")
    parser.add_argument("--rust-uia", action="store_true", help="Enable local Windows UI Automation")
    languages.options(parser)
    parser.add_argument("--model")
    parser.add_argument("--vosk-model", type=Path)
    parser.add_argument("--device", type=int)
    parser.add_argument("--camera", type=int, default=0)
    parser.add_argument("--engine", type=Path, default=ROOT / "build/bin/Release/gestureflow_core.exe")
    try:
        args = parser.parse_args()
        if args.native:
            args.assistant = args.rust_uia = args.live_captions = args.avoid_cursor = True
            args.voice_backend = "rust"
        if args.assistant or args.autonomous:
            from glide_native import EXE
            if args.wake_word or args.classic_voice or args.review_questions:
                parser.error("Native hands-free execution is incompatible with legacy wake, classic and review modes")
            if not EXE.is_file():
                parser.error("Build the native agent with python tools/build_native.py")
            if not 10 <= args.autonomous_timeout <= 300:
                parser.error("Choose an autonomous timeout of 10 to 300 seconds")
            if args.owner_only or args.echo_cancel or args.addressed_only or args.device is not None:
                parser.error("Python voice filters and device overrides are unavailable in the native runtime")
            args.voice_backend = "rust"
            args.autonomous = args.assistant = True
            args.watch_workspace = False
            print("Hands-free agent: screen text and images may go to the configured model. "
                  "Say Hey GLIDE with your goal. Say stop or press Ctrl+Shift+Q to halt.")
        elif args.rust_uia:
            parser.error("--rust-uia requires --assistant")
        languages.configure(args, parser, args.assistant and not (args.classic_voice or args.wake_word))
        if (args.headset or args.live_captions) and (not args.assistant or args.classic_voice or args.wake_word):
            parser.error("--headset and --live-captions require live hands-free --assistant")
        if (args.barge_in or args.watch_workspace) and (not args.assistant or args.wake_word):
            parser.error("--barge-in and --watch-workspace require hands-free --assistant")
        if args.foreground_browser and not args.browser:
            parser.error("--foreground-browser requires --browser")
        if args.browser and not args.assistant:
            parser.error("--browser requires --assistant")
        if not args.classic:
            try:
                from island.app import launch
            except ImportError as exc:
                print("Island unavailable:", exc, "Install ai/requirements-island.txt. Using classic panel.")
            else:
                sys.exit(launch(lambda link: run(args, link), liquid=args.liquid, avoid_cursor=args.avoid_cursor))
        run(args)
    except (RuntimeError, ValueError, OSError, cv2.error, AssistantError) as exc:
        parser.error(str(exc))
