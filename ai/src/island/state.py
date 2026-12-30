"""The UI receives immutable snapshots, never a client, camera or credential."""
from dataclasses import dataclass
from queue import Empty, Full, Queue
from threading import Event
from time import monotonic


@dataclass(frozen=True)
class View:
    phase: str = "starting"
    detail: str = ""
    mode: str = "head"
    status: str = "paused"
    message: str = ""
    ready: bool = False
    assistant: bool = False
    level: float = 0.
    expiry: int = 0
    event: int = 0
    activity: str = ""
    ambient: bool = False
    hands_free: bool = False
    mic_state: str = ""
    voice_preview: str = ""

    @property
    def identity(self):
        return self.phase, self.detail, self.expiry


def snapshot(dialogue, control, ready, level, event):
    status = "voice hold" if control.held_until else control.pointer.status
    if control.scroll_until:
        status = "scroll up" if control.direction > 0 else "scroll down"
    if not control.armed:
        status = "voice only" if getattr(control, "assistant_active", False) is True else "paused"
    phase, detail = "idle", ""
    if getattr(getattr(dialogue, "desktop_session", None), "confirmation", None):
        phase, detail = "confirmation", dialogue.desktop_session.progress
    elif dialogue.proposal:
        phase, detail = "proposal", dialogue.proposal
    elif dialogue.draft:
        phase, detail = "review", dialogue.draft
    elif dialogue.waiting:
        phase = "thinking" if dialogue.transcribing else "listening"
        detail = dialogue.text
    elif dialogue.running and dialogue.activity == "Reading Notepad":
        phase, detail = "observing", dialogue.runner.preview or "Reading locally…"
    elif dialogue.future and getattr(dialogue, "stream", None) and dialogue.stream.shown:
        phase, detail = "speaking", dialogue.stream.shown
    elif dialogue.future or dialogue.running or dialogue.task:
        phase = "thinking"
    elif dialogue.speaker and dialogue.speaker.busy.is_set():
        phase, detail = "speaking", dialogue.text
    elif dialogue.text and dialogue.text != dialogue.welcome:
        phase, detail = "reply", dialogue.text
    elif not ready:
        phase = "starting"
    hint = getattr(dialogue, "hint", None)
    preview = ""
    if hint and phase in ("idle", "reply") and dialogue.mic_state != "muted":
        preview = hint.caption or hint.label
    return View(phase, detail, control.mode, status, control.message, ready,
                dialogue.request is not None, level, dialogue.expiry, event, dialogue.activity,
                ready and dialogue.ambient_ready and not dialogue.voice_offline and
                dialogue.mic_state in ("", "ready", "speech") and
                not (dialogue.speaker and dialogue.speaker.muted()), dialogue.hands_free, dialogue.mic_state, preview)


class Link:
    """Drop old frames. Never replay a key intended for another review."""
    def __init__(self):
        self.view = View()
        self.ui_pulse = None
        self.stop = Event()
        self.allow_mouse = Event()
        self.done = Event()
        self.actions = Queue(maxsize=4)
        self.error = ""

    def _stopping(self, key, shown):
        # The text evolves during a stream. Keep X valid for that same reply.
        return (key == 88 and shown[0] == self.view.phase and
                (shown[0] == "observing" or (shown[0] == "speaking" and shown[2] == self.view.expiry)))

    def post(self, key, text="", *, shown):
        stopping_read = self._stopping(key, shown)
        if (not stopping_read and shown != self.view.identity) or self.stop.is_set():
            return False
        try:
            self.actions.put_nowait((monotonic(), shown, key, text))
        except Full:
            return False
        return True

    def read(self):
        try:
            sent, identity, key, text = self.actions.get_nowait()
        except Empty:
            return -1, ""
        stopping_read = self._stopping(key, identity)
        if monotonic() - sent > .8 or (not stopping_read and self.view.identity != identity):
            return -1, ""
        return key, text
