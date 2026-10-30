"""
GestureFlow — Python Launcher
Launches all 3 components and keeps them alive.
Run: python start_gestureflow.py
"""
import subprocess
import sys
import time
import os
import webbrowser
import socket

ROOT = r"d:\Final Year Project\GestureFlow"
DAEMON = os.path.join(ROOT, r"daemon\target\debug\gestureflow_daemon.exe")
CORE   = os.path.join(ROOT, r"build\bin\Debug\gestureflow_core.exe")
PYTHON = os.path.join(ROOT, r".venv\Scripts\python.exe")
AI     = os.path.join(ROOT, r"ai\src\main_hybrid.py")

def wait_for_port(host, port, timeout=10):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            s = socket.create_connection((host, port), timeout=1)
            s.close()
            return True
        except OSError:
            time.sleep(0.3)
    return False

def main():
    os.chdir(ROOT)
    procs = []

    print("=" * 55)
    print("  GestureFlow — Launching all components")
    print("=" * 55)

    # 1. Daemon
    print("\n[1/3] Rust Daemon  (http://127.0.0.1:8787)...")
    d = subprocess.Popen([DAEMON], cwd=ROOT,
                         creationflags=subprocess.CREATE_NEW_CONSOLE)
    procs.append(d)
    time.sleep(2)
    print(f"      Daemon PID: {d.pid}")

    # 2. C++ Core
    print("[2/3] C++ Engine   (:7878 IPC)...")
    c = subprocess.Popen([CORE], cwd=ROOT,
                         creationflags=subprocess.CREATE_NEW_CONSOLE)
    procs.append(c)
    if wait_for_port("127.0.0.1", 7878, timeout=8):
        print(f"      Core PID: {c.pid}  IPC :7878 OPEN ✓")
    else:
        print(f"      Core PID: {c.pid}  (IPC not yet bound — continuing)")

    # 3. Open browser
    time.sleep(1)
    webbrowser.open("http://127.0.0.1:8787")

    # 4. Python AI (run in a new console window so camera preview shows)
    print("[3/3] Gaze+Hand AI (camera window opening)...")
    print()
    print("  Controls in camera window:")
    print("    Look + hold 0.4s  → cursor jumps to fixation")
    print("    Move fingers      → precision hand mode")
    print("    Pinch (4 frames)  → click")
    print("    Wink right eye    → left-click")
    print("    R                 → 5-point gaze calibration")
    print("    Q / Ctrl+C        → quit")
    print()
    print("  Press Ctrl+C here to stop everything.")
    print("=" * 55)

    ai = subprocess.Popen(
        [PYTHON, AI, "--show", "--skip-calib"],
        cwd=ROOT,
        creationflags=subprocess.CREATE_NEW_CONSOLE
    )
    procs.append(ai)
    print(f"  AI PID: {ai.pid}")

    # Wait and keep alive
    try:
        ai.wait()
    except KeyboardInterrupt:
        print("\nCtrl+C — shutting down all components...")
    finally:
        for p in procs:
            try:
                p.terminate()
            except Exception:
                pass
        print("Done.")

if __name__ == "__main__":
    main()
