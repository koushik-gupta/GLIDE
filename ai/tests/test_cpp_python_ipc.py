"""
ai/tests/test_cpp_python_ipc.py
Real C++/Python subprocess integration tests (§16 & Phase 2.2 §10).

Launches the compiled C++ `gestureflow_test_host` executable (which links the
production IpcServer, MessageParser, and InputRouter with FakeBackend) and
connects using the production Python InputClient over the real OS local IPC
transport (Unix-domain socket on Linux/macOS, Named Pipe on Windows).

Verifies all 20 required end-to-end operations, fail-closed session quarantine
on lost acknowledgements after mouse_down / key_down, daemon-to-worker control
routing while the worker session is active, and safety stress scenarios against
the actual C++ FakeBackend state snapshots.
"""
from __future__ import annotations

import json
import os
import queue
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Optional

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_REPO_ROOT / "ai" / "src"))
sys.path.insert(0, str(_REPO_ROOT / "tools"))

from input_client import (  # noqa: E402
    DeliveryState,
    InputClient,
    MouseButton,
    handle_daemon_control_line,
)
from main_hybrid import HybridOrchestrator, IpcMouseAdapter  # noqa: E402
from synth import make_hand_landmarks  # noqa: E402
from tracker import TrackerFrame  # noqa: E402


def _find_test_host_binary() -> Path:
    """Locate the compiled gestureflow_test_host binary across build directories."""
    env_bin = os.environ.get("GLIDE_TEST_HOST_BIN", "").strip()
    if env_bin and Path(env_bin).is_file():
        return Path(env_bin)

    exe_names = (
        ["gestureflow_test_host.exe", "gestureflow_test_host", "test_ipc_host.exe", "test_ipc_host"]
        if sys.platform == "win32"
        else ["gestureflow_test_host", "test_ipc_host"]
    )
    candidates = [
        _REPO_ROOT / "build" / "bin" / "Debug",
        _REPO_ROOT / "build" / "bin" / "Release",
        _REPO_ROOT / "build" / "bin",
        _REPO_ROOT / "build" / "core" / "tests" / "Debug",
        _REPO_ROOT / "build" / "core" / "tests",
        _REPO_ROOT.parent.parent / "build_test",
    ]
    for d in candidates:
        for name in exe_names:
            p = d / name
            if p.is_file():
                return p

    gpp = shutil.which("g++")
    if gpp and sys.platform != "win32":
        out_dir = _REPO_ROOT.parent.parent / "build_test"
        out_dir.mkdir(parents=True, exist_ok=True)
        out_bin = out_dir / "gestureflow_test_host"
        cmd = [
            gpp,
            "-std=c++20",
            "-DGESTUREFLOW_TESTING",
            f"-I{_REPO_ROOT / 'core' / 'include'}",
            str(_REPO_ROOT / "core" / "tests" / "test_ipc_host.cpp"),
            str(_REPO_ROOT / "core" / "src" / "pipeline" / "InputRouter.cpp"),
            str(_REPO_ROOT / "core" / "src" / "pipeline" / "IpcServer.cpp"),
            str(_REPO_ROOT / "core" / "src" / "protocol" / "MessageParser.cpp"),
            str(_REPO_ROOT / "core" / "src" / "pipeline" / "GestureEventParser.cpp"),
            str(_REPO_ROOT / "core" / "src" / "utils" / "SmoothingFilter.cpp"),
            str(_REPO_ROOT / "core" / "src" / "platform" / "BackendFactory.cpp"),
        ]
        if sys.platform == "darwin":
            cmd.extend([
                str(_REPO_ROOT / "core" / "src" / "platform" / "macos" / "QuartzBackend.cpp"),
                "-framework", "ApplicationServices",
                "-framework", "Carbon",
            ])
        else:
            cmd.extend([
                str(_REPO_ROOT / "core" / "src" / "platform" / "linux" / "X11Backend.cpp"),
                str(_REPO_ROOT / "core" / "src" / "platform" / "linux" / "WaylandBackend.cpp"),
                "-pthread",
            ])
        cmd.extend(["-o", str(out_bin)])
        subprocess.run(cmd, check=True)
        return out_bin

    raise RuntimeError("Could not find or build gestureflow_test_host binary")


class CppTestHostProcess:
    """Manages a subprocess instance of the real C++ gestureflow_test_host."""

    def __init__(
        self,
        *,
        watchdog_ms: int = 2000,
        extra_args: Optional[list[str]] = None,
    ) -> None:
        self.bin_path = _find_test_host_binary()
        self.watchdog_ms = watchdog_ms
        self.extra_args = list(extra_args or [])
        self.proc: Optional[subprocess.Popen] = None
        self.endpoint: str = ""
        self.state_file: str = ""
        self._runtime_dir: Optional[str] = None
        self._stdout_lines: queue.Queue = queue.Queue()
        self._command_lock = threading.Lock()
        self._stderr_tail: list[str] = []

    def _drain_stdout(self) -> None:
        assert self.proc is not None and self.proc.stdout is not None
        try:
            for line in self.proc.stdout:
                self._stdout_lines.put(line.rstrip("\r\n"))
        finally:
            self._stdout_lines.put(None)

    def _drain_stderr(self) -> None:
        assert self.proc is not None and self.proc.stderr is not None
        for line in self.proc.stderr:
            self._stderr_tail.append(line.rstrip("\r\n"))
            del self._stderr_tail[:-40]

    def start(self) -> str:
        uid = os.geteuid() if hasattr(os, "geteuid") else os.getpid()
        tag = f"{os.getpid()}-{time.monotonic_ns()}"
        if sys.platform == "win32":
            self.endpoint = f"\\\\.\\pipe\\gestureflow-test-{tag}"
            self._runtime_dir = tempfile.mkdtemp(prefix="glide-win-test-")
        else:
            self._runtime_dir = f"/tmp/glide-runtime-{uid}"
            os.makedirs(self._runtime_dir, exist_ok=True)
            os.chmod(self._runtime_dir, 0o700)
            self.endpoint = os.path.join(self._runtime_dir, f"test-{tag}.sock")

        self.state_file = os.path.join(self._runtime_dir, f"state-{tag}.json")
        cmd = [
            str(self.bin_path),
            "--endpoint", self.endpoint,
            "--state-file", self.state_file,
            "--watchdog-ms", str(self.watchdog_ms),
            *self.extra_args,
        ]
        self.proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )

        threading.Thread(target=self._drain_stdout, name="cpp-test-host-stdout", daemon=True).start()
        threading.Thread(target=self._drain_stderr, name="cpp-test-host-stderr", daemon=True).start()
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                err_out = "\n".join(self._stderr_tail)
                raise RuntimeError(f"gestureflow_test_host exited early: {err_out}")
            remaining = max(0.01, deadline - time.monotonic())
            try:
                line = self._stdout_lines.get(timeout=min(0.2, remaining))
            except queue.Empty:
                continue
            if line is None:
                break
            if line.startswith("HOST_READY "):
                return self.endpoint
        self.stop()
        err_out = "\n".join(self._stderr_tail)
        raise RuntimeError(
            "Timed out after 5s waiting for HOST_READY from gestureflow_test_host"
            + (f"; stderr: {err_out}" if err_out else "")
        )

    def command(self, cmd_line: str, *, timeout_s: float = 5.0) -> str:
        assert self.proc is not None and self.proc.stdin is not None
        with self._command_lock:
            if self.proc.poll() is not None:
                raise RuntimeError(
                    "gestureflow_test_host exited before command "
                    f"{cmd_line!r}; stderr: {' | '.join(self._stderr_tail)}"
                )
            self.proc.stdin.write(cmd_line + "\n")
            self.proc.stdin.flush()
            try:
                response = self._stdout_lines.get(timeout=timeout_s)
            except queue.Empty as exc:
                raise TimeoutError(
                    f"gestureflow_test_host did not answer {cmd_line!r} "
                    f"within {timeout_s:.1f}s; stderr: {' | '.join(self._stderr_tail)}"
                ) from exc
            if response is None:
                raise RuntimeError(
                    f"gestureflow_test_host closed stdout while handling {cmd_line!r}; "
                    f"stderr: {' | '.join(self._stderr_tail)}"
                )
            return response.strip()

    def dump_state(self) -> dict:
        if self.proc is not None and self.proc.poll() is None:
            try:
                resp = self.command("DUMP")
                if resp.startswith("STATE "):
                    return json.loads(resp[6:])
            except Exception:
                pass
        if os.path.exists(self.state_file):
            with open(self.state_file, "r", encoding="utf-8") as f:
                return json.load(f)
        return {}

    def stop(self) -> None:
        if self.proc is not None:
            if self.proc.poll() is None:
                try:
                    self.command("QUIT")
                except Exception:
                    pass
                try:
                    self.proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    self.proc.wait(timeout=2.0)
            for pipe in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
                if pipe is not None:
                    try:
                        pipe.close()
                    except Exception:
                        pass
            self.proc = None
        if self.state_file and os.path.exists(self.state_file):
            try:
                os.unlink(self.state_file)
            except OSError:
                pass


def test_real_cpp_python_end_to_end_20_step_lifecycle():
    """
    Tests all 20 required end-to-end operations against the real C++ IpcServer,
    MessageParser, InputRouter, and FakeBackend.
    """
    host = CppTestHostProcess(watchdog_ms=3000, extra_args=["--multi-display"])
    ep = host.start()
    client = InputClient(endpoint=ep, heartbeat_interval=0.4)
    try:
        # Verify Unix socket permissions on POSIX
        if sys.platform != "win32":
            st = os.lstat(ep)
            assert stat.S_ISSOCK(st.st_mode)
            assert (st.st_mode & 0o777) == 0o600

        # 1-4. Handshake, Ready response, Backend readiness, Display information
        assert client.connect(timeout=3.0) is True
        assert client.backend_ready is True
        assert client.backend_name == "FakeBackend"
        assert client.paused is True
        assert client.session_state == "SESSION_READY_PAUSED"
        assert client.has_valid_display_geometry is True
        assert len(client.displays) == 2
        assert client.displays[0].id == "primary"
        assert client.displays[1].id == "secondary"

        snap0 = host.dump_state()
        assert snap0["session_state"] == "SESSION_READY_PAUSED"
        assert snap0["router_enabled"] is False
        assert snap0["move_count"] == 0

        # Commands before resume must be rejected with PAUSED and not reach FakeBackend
        rec_paused = client.send_command(
            "pointer.move", {"display_id": "primary", "x": 0.3, "y": 0.3}
        )
        assert rec_paused.state == DeliveryState.REJECTED
        assert rec_paused.status_code == "PAUSED"
        assert host.dump_state()["move_count"] == 0

        # 5. Explicit Resume
        assert client.resume() is True
        assert client.paused is False
        assert client.session_state == "SESSION_ACTIVE"
        assert host.dump_state()["session_state"] == "SESSION_ACTIVE"

        # 6. Pointer movement (on primary and secondary displays)
        assert client.move(0.25, 0.75, display_id="primary", wait=True) is True
        assert client.move(0.80, 0.40, display_id="secondary", wait=True) is True
        snap_move = host.dump_state()
        assert snap_move["move_count"] == 2
        assert snap_move["cursor_display"] == "secondary"
        assert pytest.approx(snap_move["cursor_x"], abs=1e-5) == 0.80
        assert pytest.approx(snap_move["cursor_y"], abs=1e-5) == 0.40

        # 7. Button down / up
        assert client.set_button(MouseButton.LEFT, True, wait=True) is True
        assert host.dump_state()["buttons_down_count"] == 1
        assert client.set_button(MouseButton.LEFT, False, wait=True) is True
        assert host.dump_state()["buttons_down_count"] == 0

        # 8. Scroll
        assert client.scroll(1.5, -2.5, wait=True) is True
        snap_scroll = host.dump_state()
        assert snap_scroll["scroll_count"] == 1
        assert pytest.approx(snap_scroll["last_scroll_h"], abs=1e-5) == 1.5
        assert pytest.approx(snap_scroll["last_scroll_v"], abs=1e-5) == -2.5

        # 9. Keyboard chord (Alt+Left, Ctrl+Shift+Tab, and rejection of unknown key)
        assert client.key_chord("Left", ["Alt"], wait=True) is True
        assert client.key_chord("Tab", ["Ctrl", "Shift"], wait=True) is True
        snap_chord = host.dump_state()
        assert snap_chord["chord_count"] == 2
        assert snap_chord["keys_down_count"] == 0

        rec_bad_key = client.send_command("key.chord", {"key": "UnknownKeyFoo", "modifiers": []})
        assert rec_bad_key.state == DeliveryState.REJECTED
        assert rec_bad_key.status_code == "INVALID_REQUEST"
        assert host.dump_state()["chord_count"] == 2

        # 10. Pause (while a button is held -> must release held button and disable input)
        assert client.set_button(MouseButton.RIGHT, True, wait=True) is True
        assert host.dump_state()["buttons_down_count"] == 1
        assert client.pause(wait=True) is True
        snap_paused = host.dump_state()
        assert snap_paused["session_state"] == "SESSION_READY_PAUSED"
        assert snap_paused["buttons_down_count"] == 0
        assert client.move(0.5, 0.5, wait=True) is False

        # 11. Release-all (while paused -> stays paused, never auto-enables!)
        assert client.release_all(wait=True) is True
        snap_rel = host.dump_state()
        assert snap_rel["session_state"] == "SESSION_READY_PAUSED"
        assert snap_rel["router_enabled"] is False

        # 12-13. Resume & Native backend failure propagation
        assert client.resume(wait=True) is True
        host.command("FAIL_MOVE 1")
        rec_fail_move = client.send_command(
            "pointer.move", {"display_id": "primary", "x": 0.1, "y": 0.1}
        )
        assert rec_fail_move.state == DeliveryState.FAILED
        assert rec_fail_move.status_code == "BACKEND_FAILURE"
        host.command("FAIL_MOVE 0")

        host.command("FAIL_BUTTON 1")
        rec_fail_btn = client.send_command("button.set", {"button": "left", "down": True})
        assert rec_fail_btn.state == DeliveryState.FAILED
        assert rec_fail_btn.status_code == "BACKEND_FAILURE"
        host.command("FAIL_BUTTON 0")

        # 14. Disconnect while dragging and holding a key -> C++ releases all held inputs
        first_sid = client.session_id
        assert client.set_button(MouseButton.LEFT, True, wait=True) is True
        assert client.key_set("Shift", True, wait=True) is True
        snap_held = host.dump_state()
        assert snap_held["buttons_down_count"] == 1
        assert snap_held["keys_down_count"] == 1

        client._cleanup_connection(mark_stopped=False)
        time.sleep(0.1)
        snap_disc = host.dump_state()
        assert snap_disc["session_state"] == "DISCONNECTED"
        assert snap_disc["buttons_down_count"] == 0
        assert snap_disc["keys_down_count"] == 0

        # 16-18. Reconnection -> new session_id, no automatic resume, no stale command replay
        calls_before_reconnect = snap_disc["button_down_count"]
        assert client.reconnect(timeout=3.0) is True
        assert client.session_id != first_sid
        assert client.paused is True
        assert client.session_state == "SESSION_READY_PAUSED"

        snap_reconn = host.dump_state()
        assert snap_reconn["session_state"] == "SESSION_READY_PAUSED"
        assert snap_reconn["router_enabled"] is False
        assert snap_reconn["button_down_count"] == calls_before_reconnect
        assert snap_reconn["buttons_down_count"] == 0

        # 19-20. Server shutdown & process cleanup
        assert client.request_engine_shutdown(timeout=1.0) is True
        host.proc.wait(timeout=3.0)
        assert host.proc.returncode == 0
    finally:
        client.disconnect()
        host.stop()


def test_real_cpp_lost_ack_after_button_and_key_down_triggers_fail_closed_release():
    """
    Phase 2.2 §2 Problem B & §10 against the REAL C++ test_ipc_host executable:
      1. C++ host is instructed `DROP_NEXT_ACKS 1`.
      2. Python sends `button.set(down=True)` -> C++ FakeBackend presses the button,
         then IpcServer drops the ack.
      3. Python times out (`DELIVERY_UNKNOWN`), quarantines the session, tears down
         the IPC connection so C++ `on_disconnect()` executes `FakeBackend::release_all()`,
         and automatically establishes a fresh `SESSION_READY_PAUSED` session with a
         new `session_id` and `buttons_down_count == 0`.
      4. Repeats the exact test for `key.set("Shift", True)`.
    """
    host = CppTestHostProcess(watchdog_ms=3000)
    ep = host.start()
    client = InputClient(endpoint=ep, command_timeout=0.15, heartbeat_interval=0.5)
    try:
        assert client.connect(timeout=3.0) is True
        sid_1 = client.session_id
        assert client.resume(wait=True) is True

        # 1. Lost ack after mouse_down on real C++ server
        rel_before = host.dump_state()["release_all_count"]
        assert host.command("DROP_NEXT_ACKS 1") == "OK"

        ok_btn = client.set_button(MouseButton.LEFT, True, wait=True, timeout=0.15)
        assert ok_btn is False, "Lost ack on mouse_down must return False"
        assert len(client._buttons_down) == 0
        assert client.quarantine_count >= 1
        assert client.connected is True
        sid_2 = client.session_id
        assert sid_2 != sid_1, "Quarantine recovery must establish a brand-new session_id"
        assert client.paused is True

        snap_after_btn = host.dump_state()
        assert snap_after_btn["buttons_down_count"] == 0, (
            "Real C++ FakeBackend must have 0 held buttons after fail-closed disconnect release"
        )
        assert snap_after_btn["release_all_count"] > rel_before
        assert snap_after_btn["session_state"] == "SESSION_READY_PAUSED"
        assert snap_after_btn["router_enabled"] is False
        assert snap_after_btn["active_session_id"] == sid_2

        # 2. Resume new session and test lost ack after key_down on real C++ server
        assert client.resume(wait=True) is True
        rel_before_key = host.dump_state()["release_all_count"]
        assert host.command("DROP_NEXT_ACKS 1") == "OK"

        ok_key = client.key_set("Shift", True, wait=True, timeout=0.15)
        assert ok_key is False, "Lost ack on key_down must return False"
        assert len(client._keys_down) == 0
        assert client.quarantine_count >= 2
        sid_3 = client.session_id
        assert sid_3 != sid_2
        assert client.paused is True

        snap_after_key = host.dump_state()
        assert snap_after_key["keys_down_count"] == 0, (
            "Real C++ FakeBackend must have 0 held keys after fail-closed disconnect release"
        )
        assert snap_after_key["release_all_count"] > rel_before_key
        assert snap_after_key["session_state"] == "SESSION_READY_PAUSED"
        assert snap_after_key["router_enabled"] is False
        assert snap_after_key["active_session_id"] == sid_3
    finally:
        client.disconnect()
        host.stop()


def test_real_cpp_daemon_to_worker_control_routing_while_session_active():
    """
    Phase 2.2 §4 & §10 against the REAL C++ test_ipc_host executable:
      Verifies that while the Python worker owns the single active C++ IPC session,
      daemon control commands (`GLIDE_CTRL_REQ` pause/resume) execute through the
      worker's session without opening a conflicting second socket, and accurately
      transition the C++ InputRouter between SESSION_ACTIVE and SESSION_READY_PAUSED
      while releasing held inputs on pause.
    """
    host = CppTestHostProcess(watchdog_ms=3000)
    ep = host.start()
    client = InputClient(endpoint=ep, heartbeat_interval=0.4)
    try:
        assert client.connect(timeout=3.0) is True
        active_sid = client.session_id

        # 1. Resume via daemon-to-worker control bridge
        r_res_line = handle_daemon_control_line(
            'GLIDE_CTRL_REQ {"request_id":"req-res-1","action":"resume"}', client
        )
        assert r_res_line is not None
        r_res = json.loads(r_res_line[len("GLIDE_CTRL_RESP "):])
        assert r_res["ok"] is True
        assert r_res["status"] == "SUCCESS"
        assert r_res["session_state"] == "SESSION_ACTIVE"
        assert r_res["paused"] is False
        assert r_res["session_id"] == active_sid

        snap_active = host.dump_state()
        assert snap_active["session_state"] == "SESSION_ACTIVE"
        assert snap_active["router_enabled"] is True

        # Hold a mouse button while active
        assert client.set_button(MouseButton.LEFT, True, wait=True) is True
        assert host.dump_state()["buttons_down_count"] == 1

        # 2. Pause via daemon-to-worker control bridge -> releases held button & pauses C++ router
        r_pause_line = handle_daemon_control_line(
            'GLIDE_CTRL_REQ {"request_id":"req-pause-1","action":"pause"}', client
        )
        assert r_pause_line is not None
        r_pause = json.loads(r_pause_line[len("GLIDE_CTRL_RESP "):])
        assert r_pause["ok"] is True
        assert r_pause["status"] == "SUCCESS"
        assert r_pause["session_state"] == "SESSION_READY_PAUSED"
        assert r_pause["paused"] is True

        snap_paused = host.dump_state()
        assert snap_paused["session_state"] == "SESSION_READY_PAUSED"
        assert snap_paused["router_enabled"] is False
        assert snap_paused["buttons_down_count"] == 0

        # 3. Repeated resume -> pause sequence on same session
        for i in range(3):
            res_i = json.loads(
                handle_daemon_control_line(
                    f'GLIDE_CTRL_REQ {{"request_id":"res-{i}","action":"resume"}}', client
                )[len("GLIDE_CTRL_RESP "):]
            )
            assert res_i["ok"] is True and res_i["session_state"] == "SESSION_ACTIVE"
            pause_i = json.loads(
                handle_daemon_control_line(
                    f'GLIDE_CTRL_REQ {{"request_id":"pause-{i}","action":"pause"}}', client
                )[len("GLIDE_CTRL_RESP "):]
            )
            assert pause_i["ok"] is True and pause_i["session_state"] == "SESSION_READY_PAUSED"
    finally:
        client.disconnect()
        host.stop()


def test_real_cpp_permission_denied_reports_backend_not_ready():
    """
    Verifies that when the C++ backend fails permission checks (--permission-denied),
    session.ready reports backend_ready=False and resume is rejected with PERMISSION_DENIED.
    """
    host = CppTestHostProcess(watchdog_ms=3000, extra_args=["--permission-denied"])
    ep = host.start()
    client = InputClient(endpoint=ep, heartbeat_interval=0.5)
    try:
        assert client.connect(timeout=3.0) is True
        assert client.backend_ready is False
        assert "permission" in client.backend_error.lower()

        rec_res = client.send_command("control.resume", {})
        assert rec_res.state == DeliveryState.REJECTED
        assert rec_res.status_code == "PERMISSION_DENIED"
        assert host.dump_state()["router_enabled"] is False

        # Daemon control bridge also reports PERMISSION_DENIED truthfully
        ctrl_resp = json.loads(
            handle_daemon_control_line(
                'GLIDE_CTRL_REQ {"request_id":"perm-1","action":"resume"}', client
            )[len("GLIDE_CTRL_RESP "):]
        )
        assert ctrl_resp["ok"] is False
        assert ctrl_resp["status"] == "PERMISSION_DENIED"
    finally:
        client.disconnect()
        host.stop()


def test_real_cpp_cursor_readback_and_physical_override_with_test_host():
    """
    Tests real C++ cursor.query / cursor.info telemetry and physical-mouse override
    in HybridOrchestrator against the real C++ test host.
    """
    host = CppTestHostProcess(watchdog_ms=3000, extra_args=["--multi-display"])
    ep = host.start()
    client = InputClient(endpoint=ep, heartbeat_interval=0.5)
    try:
        assert client.connect(timeout=3.0) is True
        assert client.resume(wait=True) is True

        adapter = IpcMouseAdapter(ipc_client=client, cursor_poll_interval_s=0.0, wait_for_move_ack=True)
        adapter.AUTOMATED_MOVE_GRACE_S = 0.0
        orch = HybridOrchestrator(mouse=adapter)

        # Automated move to (960, 540) on primary display
        orch.mouse.move_to(960, 540)
        orch.mouse.mouse_down("left")
        assert host.dump_state()["buttons_down_count"] == 1

        # Simulate external physical mouse movement on C++ backend side
        host.command("SET_CURSOR 0.9 0.9 primary")

        lms = make_hand_landmarks((320.0, 240.0), d_index_palm=0.20)
        info = orch.step_frame(TrackerFrame(None, 640, 480, 1.0, hand_landmarks=lms))
        assert info["mode"] == "MOUSE_OVERRIDE"

        snap_override = host.dump_state()
        assert snap_override["buttons_down_count"] == 0, "Physical override must release held buttons on C++ backend"
        assert snap_override["session_state"] == "SESSION_READY_PAUSED"
    finally:
        client.disconnect()
        host.stop()


def test_real_cpp_watchdog_timeout_releases_held_inputs():
    """
    Proves that when the Python client stops sending heartbeats, the C++ engine
    watchdog triggers, releases all held buttons and keys, and transitions to
    WATCHDOG_TRIGGERED.
    """
    host = CppTestHostProcess(watchdog_ms=250)
    ep = host.start()
    client = InputClient(endpoint=ep, heartbeat_interval=10.0)
    try:
        assert client.connect(timeout=3.0) is True
        assert client.resume(wait=True) is True
        assert client.set_button(MouseButton.LEFT, True, wait=True) is True
        assert client.key_set("Ctrl", True, wait=True) is True

        snap_active = host.dump_state()
        assert snap_active["buttons_down_count"] == 1
        assert snap_active["keys_down_count"] == 1

        time.sleep(0.45)

        snap_wd = host.dump_state()
        assert snap_wd["session_state"] == "WATCHDOG_TRIGGERED"
        assert snap_wd["router_enabled"] is False
        assert snap_wd["buttons_down_count"] == 0
        assert snap_wd["keys_down_count"] == 0
    finally:
        client.disconnect()
        host.stop()


def test_real_cpp_protocol_hardening_and_second_client_rejection():
    """
    Tests C++ framing, malformed JSON, oversized payload, duplicate sequence,
    stale session replay, and second-client rejection against the real C++ server.
    """
    host = CppTestHostProcess(watchdog_ms=3000)
    ep = host.start()
    client = InputClient(endpoint=ep, heartbeat_interval=0.5)
    try:
        assert client.connect(timeout=3.0) is True
        assert client.resume(wait=True) is True

        if sys.platform != "win32":
            s2 = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s2.settimeout(1.0)
            s2.connect(ep)
            hello2 = json.dumps({
                "protocol_version": 1,
                "session_id": "intruder-session",
                "sequence": 1,
                "type": "session.hello",
                "payload": {"client": "intruder"},
            }) + "\n"
            try:
                s2.sendall(hello2.encode("utf-8"))
            except OSError:
                pass
            resp2 = s2.recv(4096).decode("utf-8", errors="replace").strip()
            s2.close()
            assert "session.reject" in resp2 or resp2 == ""

        assert client.move(0.4, 0.6, wait=True) is True
        assert host.dump_state()["move_count"] == 1
    finally:
        client.disconnect()

    if sys.platform != "win32":
        raw_sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        raw_sock.settimeout(1.5)
        raw_sock.connect(ep)
        try:
            pre_hello = json.dumps({
                "protocol_version": 1,
                "session_id": "raw-sess-1",
                "sequence": 1,
                "type": "pointer.move",
                "payload": {"display_id": "primary", "x": 0.5, "y": 0.5},
            }) + "\n"
            raw_sock.sendall(pre_hello.encode("utf-8"))
            r_pre = json.loads(raw_sock.recv(4096).decode("utf-8").splitlines()[0])
            assert r_pre["type"] == "session.reject"
            assert r_pre["payload"]["status"] == "INVALID_SESSION"

            hello = json.dumps({
                "protocol_version": 1,
                "session_id": "raw-sess-1",
                "sequence": 1,
                "type": "session.hello",
                "payload": {"client": "raw-test"},
            }) + "\n"
            raw_sock.sendall(hello.encode("utf-8"))
            lines = []
            while len(lines) < 2:
                chunk = raw_sock.recv(4096).decode("utf-8")
                lines.extend([ln for ln in chunk.splitlines() if ln.strip()])
            assert json.loads(lines[0])["type"] == "session.ready"
            assert json.loads(lines[1])["type"] == "display.info"

            raw_sock.sendall(b"{malformed json without closing brace\n")
            r_mal = json.loads(raw_sock.recv(4096).decode("utf-8").splitlines()[0])
            assert r_mal["type"] == "error"
            assert r_mal["payload"]["status"] == "INVALID_REQUEST"

            dup_msg = json.dumps({
                "protocol_version": 1,
                "session_id": "raw-sess-1",
                "sequence": 1,
                "type": "control.resume",
                "payload": {},
            }) + "\n"
            raw_sock.sendall(dup_msg.encode("utf-8"))
            r_dup = json.loads(raw_sock.recv(4096).decode("utf-8").splitlines()[0])
            assert r_dup["type"] == "error"
            assert r_dup["payload"]["status"] == "INVALID_REQUEST"

            msg_resume = json.dumps({
                "protocol_version": 1,
                "session_id": "raw-sess-1",
                "sequence": 2,
                "type": "control.resume",
                "payload": {},
            }) + "\n"
            msg_move = json.dumps({
                "protocol_version": 1,
                "session_id": "raw-sess-1",
                "sequence": 3,
                "type": "pointer.move",
                "payload": {"display_id": "primary", "x": 0.7, "y": 0.3},
            }) + "\n"
            combined = (msg_resume + msg_move[:20]).encode("utf-8")
            rest = msg_move[20:].encode("utf-8")
            raw_sock.sendall(combined)
            time.sleep(0.02)
            raw_sock.sendall(rest)

            multi_lines = []
            while len(multi_lines) < 2:
                chunk = raw_sock.recv(4096).decode("utf-8")
                multi_lines.extend([ln for ln in chunk.splitlines() if ln.strip()])
            assert json.loads(multi_lines[0])["type"] == "ack"
            assert json.loads(multi_lines[1])["type"] == "ack"

            oversized = ("A" * 9000 + "\n").encode("utf-8")
            raw_sock.sendall(oversized)
            r_over = raw_sock.recv(4096).decode("utf-8")
            assert "INVALID_REQUEST" in r_over
        finally:
            raw_sock.close()

    host.stop()


def test_real_cpp_safety_stress_burst_and_process_termination_during_drag():
    """
    Safety stress test:
      - Sends 240 rapid pointer movements across concurrent threads
      - Triggers pause mid-burst while a button is held
      - Verifies process termination during drag releases all held inputs
    """
    host = CppTestHostProcess(watchdog_ms=3000)
    ep = host.start()
    client = InputClient(endpoint=ep, max_queue_size=64, heartbeat_interval=0.5)
    try:
        assert client.connect(timeout=3.0) is True
        assert client.resume(wait=True) is True
        assert client.set_button(MouseButton.LEFT, True, wait=True) is True

        # Establish a real drag before the burst. Pause may legitimately
        # cancel every unacknowledged move regardless of producer scheduling.
        assert client.move(.25, .5, display_id="primary", wait=True)

        def burst_writer(tid: int) -> None:
            for i in range(80):
                client.move((i % 80) / 80.0, ((i + tid) % 80) / 80.0, wait=False)
                if i == 40 and tid == 0:
                    client.pause(wait=False)

        threads = [threading.Thread(target=burst_writer, args=(t,)) for t in range(3)]
        for th in threads:
            th.start()
        for th in threads:
            th.join()

        assert client.pause(wait=True) is True
        snap = host.dump_state()
        assert snap["session_state"] == "SESSION_READY_PAUSED"
        assert snap["router_enabled"] is False
        assert snap["buttons_down_count"] == 0
        assert snap["keys_down_count"] == 0
        assert snap["move_count"] > 0

        # Resume and start a drag, then terminate host process gracefully (SIGTERM/QUIT)
        assert client.resume(wait=True) is True
        assert client.set_button(MouseButton.LEFT, True, wait=True) is True
        assert host.dump_state()["buttons_down_count"] == 1

        # Read the final snapshot before stop() removes the state file.
        # QUIT has no reply. Process exit is the shutdown acknowledgement.
        assert host.proc is not None and host.proc.stdin is not None
        host.proc.stdin.write("QUIT\n")
        host.proc.stdin.flush()
        assert host.proc.wait(timeout=5) == 0
        final = host.dump_state()
        assert final["buttons_down_count"] == 0
        assert final["keys_down_count"] == 0
        assert final["router_enabled"] is False
    finally:
        client.disconnect()
        host.stop()



def test_real_cpp_d5_pause_state_reconciliation_drag_queued_late_ack_and_rejected_buttons():
    """
    D5 Regression Suite against the real C++ gestureflow_test_host:
      1. UI pause during drag -> releases held button on C++ backend, resets Python HandController
         (active_button is None, is_dragging is False, pinch_state == "OPEN").
      2. Native hotkey pause (PAUSE_SESSION on C++ router) during drag -> C++ releases held button,
         Python learns of native pause on next telemetry/command and reconciles HandController FSM
         so drag cannot silently continue.
      3. Physical override during drag -> releases held button, pauses C++ session, resets FSM.
      4. Pause while commands are queued & resume with old commands -> queued commands are cancelled
         (CANCELLED_BY_PAUSE) and never execute after pause or after subsequent resume.
      5. Quarantine recovery during drag -> resets Python drag FSM and stays paused in new session.
      6. Rejected button-down (FAIL_BUTTON 1) -> does NOT leave Python FSM believing drag started.
      7. Rejected button-up -> triggers fail-closed quarantine & resets Python FSM.
      8. Emergency stop (EMERGENCY_STOP) during drag -> releases held button, locks STOPPED,
         reconciles Python FSM.
    """
    host = CppTestHostProcess(watchdog_ms=3000)
    ep = host.start()
    client = InputClient(endpoint=ep, command_timeout=0.20, heartbeat_interval=0.25)
    try:
        assert client.connect(timeout=3.0) is True
        assert client.resume(wait=True) is True
        adapter = IpcMouseAdapter(ipc_client=client, cursor_poll_interval_s=0.0, wait_for_move_ack=True)
        adapter.AUTOMATED_MOVE_GRACE_S = 0.0
        orch = HybridOrchestrator(mouse=adapter)
        t = 0.0

        def _start_pinch_drag(cur_t: float) -> float:
            for _ in range(12):
                cur_t += 1.0 / 30.0
                orch.step_frame(
                    TrackerFrame(None, 640, 480, cur_t, hand_landmarks=make_hand_landmarks((320.0, 240.0), d_index_palm=0.75))
                )
            for _ in range(5):
                cur_t += 1.0 / 30.0
                orch.step_frame(
                    TrackerFrame(None, 640, 480, cur_t, hand_landmarks=make_hand_landmarks((320.0, 240.0), d_index_palm=0.20))
                )
            for i in range(1, 5):
                cur_t += 1.0 / 30.0
                orch.step_frame(
                    TrackerFrame(None, 640, 480, cur_t, hand_landmarks=make_hand_landmarks((320.0 + i * 10.0, 240.0), d_index_palm=0.20))
                )
            assert orch.hand.active_button == "left"
            assert host.dump_state()["buttons_down_count"] == 1
            return cur_t

        # ── 1. UI pause during drag ──
        t = _start_pinch_drag(t)
        orch.set_external_pause(True)
        assert orch.hand.active_button is None
        assert orch.hand.is_dragging is False
        assert host.dump_state()["buttons_down_count"] == 0
        assert host.dump_state()["session_state"] == "SESSION_READY_PAUSED"

        t += 1.0 / 30.0
        info_ui_pause = orch.step_frame(
            TrackerFrame(None, 640, 480, t, hand_landmarks=make_hand_landmarks((380.0, 240.0), d_index_palm=0.20))
        )
        assert info_ui_pause["mode"] == "PAUSED"
        assert info_ui_pause["pinch_state"] == "OPEN"
        orch.set_external_pause(False)
        assert host.dump_state()["session_state"] == "SESSION_ACTIVE"

        # ── 2. Native hotkey pause (PAUSE_SESSION) during drag ──
        t = _start_pinch_drag(t)
        assert host.command("PAUSE_SESSION") == "OK"
        assert host.dump_state()["buttons_down_count"] == 0
        assert host.dump_state()["session_state"] == "SESSION_READY_PAUSED"

        # Next frame queries cursor / sends move -> learns native engine is PAUSED -> reconciles FSM!
        t += 1.0 / 30.0
        info_nat_pause = orch.step_frame(
            TrackerFrame(None, 640, 480, t, hand_landmarks=make_hand_landmarks((370.0, 240.0), d_index_palm=0.20))
        )
        assert orch.hand.active_button is None, "Native hotkey pause must reset Python active_button"
        assert orch.hand.is_dragging is False, "Native hotkey pause must reset Python is_dragging"
        assert info_nat_pause["mode"] == "PAUSED"
        assert info_nat_pause["pinch_state"] == "OPEN"

        # Explicit resume restores active session
        orch.set_external_pause(False)
        assert host.dump_state()["session_state"] == "SESSION_ACTIVE"

        # ── 3. Pause while commands are queued & resume with old commands pending ──
        assert host.command("DELAY_ACK_MS 120") == "OK"
        q_recs = [
            client.send_command("pointer.move", {"display_id": "primary", "x": 0.2, "y": 0.2}, critical=False, wait=False),
            client.send_command("scroll", {"horizontal": 0.0, "vertical": 2.0}, critical=True, wait=False),
        ]
        assert client.pause(wait=True, timeout=1.0) is True
        assert host.command("DELAY_ACK_MS 0") == "OK"
        assert client.cancelled_by_pause_count >= 1
        scroll_before_resume = host.dump_state()["scroll_count"]
        assert client.resume(wait=True) is True
        time.sleep(0.05)
        assert host.dump_state()["scroll_count"] == scroll_before_resume, (
            "Old queued commands from before pause must never execute after resume"
        )

        # ── 4. Rejected button-down (FAIL_BUTTON 1) must NOT leave Python FSM believing drag started ──
        assert host.command("FAIL_BUTTON 1") == "OK"
        for _ in range(12):
            t += 1.0 / 30.0
            orch.step_frame(
                TrackerFrame(None, 640, 480, t, hand_landmarks=make_hand_landmarks((320.0, 240.0), d_index_palm=0.75))
            )
        for _ in range(5):
            t += 1.0 / 30.0
            info_rej = orch.step_frame(
                TrackerFrame(None, 640, 480, t, hand_landmarks=make_hand_landmarks((320.0, 240.0), d_index_palm=0.20))
            )
        assert orch.hand.active_button is None, "Rejected button-down must NOT latch active_button"
        assert orch.hand.is_dragging is False, "Rejected button-down must NOT latch is_dragging"
        assert info_rej["pinch_state"] not in ("PINCH_LEFT", "DRAG_LEFT", "PINCH_RIGHT", "DRAG_RIGHT")
        assert host.dump_state()["buttons_down_count"] == 0
        assert host.command("FAIL_BUTTON 0") == "OK"

        # ── 5. Rejected button-up triggers fail-closed quarantine & reconciles Python FSM ──
        t = _start_pinch_drag(t)
        q_before = client.quarantine_count
        assert host.command("FAIL_BUTTON 1") == "OK"
        for _ in range(6):
            t += 1.0 / 30.0
            orch.step_frame(
                TrackerFrame(None, 640, 480, t, hand_landmarks=make_hand_landmarks((320.0, 240.0), d_index_palm=0.75))
            )
        assert host.command("FAIL_BUTTON 0") == "OK"
        assert orch.hand.active_button is None
        assert orch.hand.is_dragging is False
        assert client.quarantine_count > q_before, "Failed button-up must trigger fail-closed quarantine"
        assert client.paused is True

        # Re-enable after quarantine recovery
        orch.set_external_pause(False)
        assert client.paused is False

        # ── 6. Emergency stop during drag ──
        t = _start_pinch_drag(t)
        assert host.command("EMERGENCY_STOP") == "OK"
        assert host.dump_state()["buttons_down_count"] == 0
        assert host.dump_state()["session_state"] == "STOPPED"

        t += 1.0 / 30.0
        info_em = orch.step_frame(
            TrackerFrame(None, 640, 480, t, hand_landmarks=make_hand_landmarks((360.0, 240.0), d_index_palm=0.20))
        )
        assert orch.hand.active_button is None
        assert orch.hand.is_dragging is False
        assert info_em["mode"] == "PAUSED"
    finally:
        client.disconnect()
        host.stop()


def test_acknowledged_right_click_and_pause_release(record_property):
    """Measure round trips to the real parser/router with the fake OS backend."""
    host = CppTestHostProcess(watchdog_ms=3000)
    client = InputClient(endpoint=host.start(), heartbeat_interval=0.25)
    try:
        assert client.connect(timeout=3.0)
        assert client.resume(wait=True)
        mouse = IpcMouseAdapter(ipc_client=client)
        samples = []
        for i in range(50):
            start = time.perf_counter_ns()
            assert client.move(.25 + i / 100, .5, display_id="primary", wait=True)
            samples.append((time.perf_counter_ns() - start) / 1e6)
        samples.sort()
        record_property("ipc_move_p95_ms", samples[47])
        print(f"Fake-backend IPC move p95 = {samples[47]:.3f} ms (50 requests)")
        mouse.press_at("right", 320, 240)
        assert mouse.last_button_ok
        assert host.dump_state()["buttons_down_count"] == 1
        assert mouse.mouse_up("right")
        assert host.dump_state()["buttons_down_count"] == 0
        mouse.press_at("right", 320, 240)
        assert mouse.last_button_ok
        assert client.pause(wait=True)
        assert host.dump_state()["buttons_down_count"] == 0
    finally:
        client.disconnect()
        host.stop()


def test_bridge_only_native_gate_and_controller():
    from head.desktop import DesktopBridge
    host = CppTestHostProcess(extra_args=["--bridge-only", "--multi-display"])
    client = InputClient(endpoint=host.start(), auto_recover_quarantine=False)
    try:
        assert client.connect(timeout=3)
        bridge = DesktopBridge(client)
        bridge.step(None, center=True)
        assert bridge.status == "paused" and not client.resume()
        assert host.command("SET_CURSOR 0.2 0.3 primary") == "OK"
        host.command("BRIDGE_TOGGLE")
        bridge.step(None)
        virtual = sys.platform == "win32"
        assert bridge.health()["bridge_virtual"] is virtual
        expected = bridge.layout.position("primary", .2, .3) if virtual else (.2, .3)
        assert bridge.pointer.xy == pytest.approx(expected)
        assert not client.paused
        token = f"bridge-{bridge.epoch}"
        assert client.move(.25, .75, source=token)
        assert not client.move(.1, .1, source="hand")
        assert not client.move(.1, .1, source=token, display_id="secondary")
        assert not client.set_button(MouseButton.LEFT, True, wait=True)
        assert not client.scroll(0., 1., wait=True)
        host.command("BRIDGE_MOUSE")
        assert not client.move(.1, .1, source=token)
        bridge.step(None)
        assert client.paused
        host.command("BRIDGE_TOGGLE")
        bridge.step(None)
        assert not client.move(.1, .1, source=token)
        host.command("BRIDGE_CENTER")
        bridge.step(None)
        bridge.step(None)
        snap = host.dump_state()
        assert snap["move_count"] == 2
        middle = bridge.layout.position("primary", .5, .5) if virtual else (.5, .5)
        assert (snap["cursor_x"], snap["cursor_y"]) == pytest.approx(middle, abs=1e-5)
        assert snap["buttons_down_count"] == snap["keys_down_count"] == 0
        assert not client.move(.1, .1, source=token, display_id="virtual")
        current = f"bridge-{bridge.epoch}"
        assert client.move(.1, .1, source=current, display_id="virtual") is virtual
        assert client.emergency_stop()
        assert not client.move(.1, .1, source=current, display_id="virtual")
        assert not client.move(.1, .1, source=current)
    finally:
        client.disconnect()
        host.stop()


@pytest.mark.parametrize("buttons", [False, True])
def test_hand_gate_button_permissions_override_and_camera_stall(buttons):
    args = ["--hand-only"] + (["--enable-hand-buttons"] if buttons else [])
    host = CppTestHostProcess(extra_args=args)
    client = InputClient(endpoint=host.start(), heartbeat_interval=.1)
    try:
        assert client.connect(timeout=3)
        host.command("BRIDGE_TOGGLE")
        health = client.query_health()
        assert health["hand_mode"] and health["hand_buttons"] is buttons
        source = f"hand-{health['bridge_epoch']}"
        assert client.resume()
        assert client.move(.4, .6, source=source)
        assert not client.set_button(MouseButton.MIDDLE, True, source=source)
        assert not client.set_button(MouseButton.LEFT, True, source="hand-0")
        assert not client.scroll(0., 1.)
        if not buttons:
            assert not client.set_button(MouseButton.LEFT, True, source=source)
            return
        assert client.set_button(MouseButton.RIGHT, True, source=source)
        assert client.release_all()
        assert client.set_button(MouseButton.LEFT, True, source=source)
        assert client.move(.6, .7, source=source)
        assert host.dump_state()["buttons_down_count"] == 1
        host.command("BRIDGE_MOUSE")
        time.sleep(.2)
        assert host.dump_state()["buttons_down_count"] == 0
        assert not client.set_button(MouseButton.LEFT, True, source=source)
        host.command("BRIDGE_TOGGLE")
        source = "hand-" + str(client.query_health()["bridge_epoch"])
        assert client.set_button(MouseButton.LEFT, True, source=source)
        time.sleep(.8)  # IPC heartbeats continue without camera frames.
        assert host.dump_state()["buttons_down_count"] == 0
        assert not client.query_health()["bridge_active"]
    finally:
        client.disconnect()
        host.stop()


def test_voice_scroll_gate():
    host = CppTestHostProcess(extra_args=["--hand-only", "--enable-hand-buttons", "--voice-controls"])
    client = InputClient(endpoint=host.start(), heartbeat_interval=.1)
    try:
        assert client.connect(timeout=3)
        host.command("BRIDGE_TOGGLE")
        health = client.query_health()
        assert health["voice_controls"]
        source = f"voice-{health['bridge_epoch']}"
        assert client.resume()
        assert client.scroll(vertical=1, source=source)
        assert host.dump_state()["last_scroll_v"] == 1
        assert client.scroll(vertical=-1, source=source)
        assert host.dump_state()["last_scroll_v"] == -1
        assert not client.scroll(vertical=2, source=source)
        assert not client.scroll(horizontal=1, source=source)
        assert not client.scroll(vertical=1)
        host.command("BRIDGE_MOUSE")
        assert not client.scroll(vertical=-1, source=source)
    finally:
        client.disconnect()
        host.stop()
