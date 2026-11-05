"""
GestureFlow Config
==================
Loads and validates configuration from a JSON file.
Falls back to sensible defaults if file not found.
"""

import json
import copy
import logging
from pathlib import Path
from typing import Any

log = logging.getLogger("gestureflow.config")

DEFAULT_CONFIG = {
    "camera_index":              0,
    "engine_port":               7878,
    "min_detection_confidence":  0.75,
    "min_tracking_confidence":   0.75,
    "sensitivity":               1.0,
    "smoothing": {
        "min_cutoff": 1.0,
        "beta":       0.007,
    },
    "gestures": {
        "wake_gesture":    "PEACE_SIGN",
        "enable_scroll":   True,
        "enable_media":    True,
        "enable_custom":   False,
    },
    "debug": {
        "show_window":  False,
        "log_fps":      True,
    },
    "voice": {
        "enabled": True,
        "start_muted": False,
        "sample_rate_hz": 16000,
        "block_size_samples": 512,
        "ring_buffer_seconds": 15.0,
        "callback_stall_ms": 500,
        "pre_roll_frames": 6,
        "min_speech_duration_ms": 160,
        "min_silence_duration_ms": 300,
        "max_utterance_seconds": 12.0,
        "vad_onset_threshold": 0.50,
        "vad_offset_threshold": 0.35,
        "tts_tail_guard_ms": 250,
        "stt_model_name": "base.en",
        "stt_compute_type": "int8",
        "stt_cpu_threads": 4,
        "stt_beam_size": 1,
        "max_restarts_per_minute": 3,
        "observation_only_g1": True,
    }
}


class Config:
    """Simple config loader with dot-access and defaults."""

    def __init__(self, path: str = None):
        self._data = copy.deepcopy(DEFAULT_CONFIG)

        if path:
            config_path = Path(path)
            if config_path.exists():
                try:
                    with open(config_path, "r", encoding="utf-8") as f:
                        user_cfg = json.load(f)
                    self._deep_merge(self._data, user_cfg)
                    log.info(f"Config loaded from {config_path}")
                except Exception as e:
                    log.warning(f"Failed to load config from {path}: {e}. Using defaults.")
            else:
                log.warning(f"Config file not found: {path}. Using defaults.")
        else:
            log.info("No config file specified. Using default configuration.")

    def get(self, key: str, default: Any = None) -> Any:
        return self._data.get(key, default)

    def __getitem__(self, key: str) -> Any:
        return self._data[key]

    def _deep_merge(self, base: dict, override: dict):
        for key, val in override.items():
            if key in base and isinstance(base[key], dict) and isinstance(val, dict):
                self._deep_merge(base[key], val)
            else:
                base[key] = val
