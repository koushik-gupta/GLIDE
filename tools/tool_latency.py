"""Report nearest-rank latency in ms. Usage: python tools/tool_latency.py LOG.jsonl [...]"""
import argparse
import json
from math import ceil
from pathlib import Path

STAGES = ("asr_final_ms", "plan_ms", "approval_wait_ms", "tool_exec_ms", "total_ms")


def turns(lines):
    # ASR, planning, approval and total are cumulative at each receipt.
    latest = {}
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if (not isinstance(row, dict) or row.get("event") != "tool_timing"
                or not isinstance(row.get("turn_id"), str)
                or not all(type(row.get(k)) is int and row[k] >= 0 for k in STAGES)):
            continue
        key = row["turn_id"]
        if key in latest:
            row["tool_exec_ms"] += latest[key]["tool_exec_ms"]
        latest[key] = row
    return latest.values()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("logs", nargs="+", type=Path)
    rows = []
    for path in parser.parse_args().logs:
        with path.open(encoding="utf-8") as source:
            rows.extend(turns(source))
    if not rows:
        parser.error("No voice tool receipts with stage timings. Record a new session.")
    print(f"{len(rows)} turns through last receipt, including failures and zero waits")
    print(f"{'stage':20} {'p50':>8} {'p95':>8}")
    for stage in STAGES:
        values = sorted(row[stage] for row in rows)
        print(f"{stage:20} {values[ceil(len(rows)*.5)-1]:8} {values[ceil(len(rows)*.95)-1]:8}")


if __name__ == "__main__":
    main()
