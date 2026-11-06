"""V1-G1 latency and runtime-impact benchmark.

Run from the repository root:
    python -m ai.src.voice.benchmark_g1 --frames 600

The benchmark never opens a microphone. It measures the local Silero ONNX
path, anchor snapshot, vision-loop overhead with/without the coordinator,
process RSS, and optionally local faster-whisper inference.
"""
from __future__ import annotations
import argparse
import json
import sys
import time
import tracemalloc
from pathlib import Path

import numpy as np

# Support both module execution and direct script execution from any cwd.
if __package__ in (None, ""):
    _SRC_ROOT = Path(__file__).resolve().parents[1]
    if str(_SRC_ROOT) not in sys.path:
        sys.path.insert(0, str(_SRC_ROOT))
    from voice.audio.capture import AudioFrame
    from voice.audio.vad import SileroVadDetector, VadConfig
    from voice.recognition.base import SttConfig
    from voice.recognition.faster_whisper_stt import FasterWhisperSttProvider
    from voice.schemas import now_monotonic_ms
else:
    from .audio.capture import AudioFrame
    from .audio.vad import SileroVadDetector, VadConfig
    from .recognition.base import SttConfig
    from .recognition.faster_whisper_stt import FasterWhisperSttProvider
    from .schemas import now_monotonic_ms


def percentile(values, p):
    ordered = sorted(float(v) for v in values)
    if not ordered:
        return 0.0
    return ordered[min(len(ordered) - 1, int(round((len(ordered) - 1) * p)))]


def run(frames: int = 600, include_stt: bool = True,
        allow_energy_vad_fallback: bool = False) -> dict:
    if __package__ in (None, ""):
        from main_hybrid import HybridOrchestrator
        from tracker import TrackerFrame
    else:
        from ..main_hybrid import HybridOrchestrator
        from ..tracker import TrackerFrame

    vad = SileroVadDetector(VadConfig(allow_energy_fallback=allow_energy_vad_fallback))
    waveform = np.zeros(512, dtype=np.float32)
    audio_frame = AudioFrame(waveform, 16000, now_monotonic_ms(), 1)
    vad_ms = []
    for _ in range(max(1, frames)):
        t0 = time.perf_counter_ns()
        vad.evaluate_frame(audio_frame)
        vad_ms.append((time.perf_counter_ns() - t0) / 1e6)

    # Compare the real per-frame path with the coordinator present but
    # externally supervised. This never spawns a microphone process.
    baseline = HybridOrchestrator(vision_only=True, enable_voice=False)
    voice_sidecar = HybridOrchestrator(
        vision_only=True, enable_voice=True, voice_supervised_external=True
    )
    anchor_ms = []
    for _ in range(max(1, frames)):
        t0 = time.perf_counter_ns()
        baseline.snapshot_speech_start_anchor("bench", now_monotonic_ms())
        anchor_ms.append((time.perf_counter_ns() - t0) / 1e6)

    def measure_loop(orchestrator):
        tracemalloc.start()
        samples = []
        start_t = time.perf_counter()
        for index in range(max(1, frames)):
            capture_t = start_t + index / 60.0
            frame = TrackerFrame(None, 1920, 1080, capture_t)
            t0 = time.perf_counter_ns()
            orchestrator.step_frame(frame)
            samples.append((time.perf_counter_ns() - t0) / 1e6)
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        return samples, peak

    baseline_loop_ms, baseline_peak = measure_loop(baseline)
    voice_loop_ms, voice_peak = measure_loop(voice_sidecar)
    baseline.close()
    voice_sidecar.close()
    loop_ms = voice_loop_ms
    overhead_delta = [v - b for v, b in zip(voice_loop_ms, baseline_loop_ms)]

    result = {
        "frames": max(1, frames),
        "vad_backend": "silero_onnx" if vad.using_onnx else ("energy_fallback" if vad._cfg.allow_energy_fallback else "fail_closed_unavailable"),
        "vad_backend_error": vad.backend_error,
        "vad_latency_ms": {"p50": percentile(vad_ms, .50), "p95": percentile(vad_ms, .95),
                           "p99": percentile(vad_ms, .99)},
        "anchor_capture_latency_ms": {"p50": percentile(anchor_ms, .50),
                                      "p95": percentile(anchor_ms, .95),
                                      "max": max(anchor_ms)},
        "vision_step_overhead_ms_voice_sidecar": {"p50": percentile(loop_ms, .50),
                                    "p95": percentile(loop_ms, .95),
                                    "p99": percentile(loop_ms, .99)},
        "vision_step_overhead_ms_baseline": {"p50": percentile(baseline_loop_ms, .50),
                                    "p95": percentile(baseline_loop_ms, .95),
                                    "p99": percentile(baseline_loop_ms, .99)},
        "voice_sidecar_incremental_overhead_ms": {"p50": percentile(overhead_delta, .50),
                                    "p95": percentile(overhead_delta, .95),
                                    "p99": percentile(overhead_delta, .99)},
        "vision_step_budget_ms_at_60hz": 1000.0 / 60.0,
        "vision_step_p95_within_60hz_budget": percentile(loop_ms, .95) < (1000.0 / 60.0),
        "python_tracemalloc_peak_bytes_baseline": baseline_peak,
        "python_tracemalloc_peak_bytes_voice_sidecar": voice_peak,
    }
    if include_stt:
        provider = None
        try:
            provider = FasterWhisperSttProvider(SttConfig())
            t0 = time.perf_counter()
            provider.transcribe(np.zeros(16000, dtype=np.float32), 1000)
            result["stt_inference_latency_ms"] = (time.perf_counter() - t0) * 1000.0
            result["stt_model_load_latency_ms"] = provider.load_latency_ms
        except Exception as exc:
            result["stt_error"] = str(exc)[:512]
        finally:
            if provider is not None:
                provider.close()
    try:
        import psutil
        result["process_rss_bytes"] = psutil.Process().memory_info().rss
    except Exception:
        result["process_rss_bytes"] = None
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description="GLIDE V1-G1 benchmark")
    parser.add_argument("--frames", type=int, default=600)
    parser.add_argument("--skip-stt", action="store_true")
    parser.add_argument("--allow-energy-vad-fallback", action="store_true",
                        help="Allow energy-based VAD when Silero ONNX is unavailable")
    args = parser.parse_args(argv)
    print(json.dumps(run(max(1, args.frames), not args.skip_stt,
                         args.allow_energy_vad_fallback), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
