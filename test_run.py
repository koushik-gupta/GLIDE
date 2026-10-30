"""
GestureFlow - Standalone Local Test Runner
==========================================
Runs the Gaze + Hand Hybrid Engine directly in Python without triggering
Windows Defender / SmartScreen or OS batch process security warnings.

Run directly in terminal / IDE:
    python test_run.py
"""

import sys
import os
from pathlib import Path

# Set up local paths
WORKSPACE_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(WORKSPACE_ROOT / "ai" / "src"))

import main_hybrid

if __name__ == "__main__":
    print("=" * 60)
    print("  GestureFlow: Standalone Local AI Test Mode")
    print("  (Running pure in-process Python - bypasses script alerts)")
    print("=" * 60)
    # Pass arguments for fast testing: show UI preview, skip affine calib wizard, gaze-only (no C++ IPC required)
    sys.argv = [
        "main_hybrid.py",
        "--show",
        "--skip-calib",
        "--gaze-only"
    ]
    main_hybrid.main()
