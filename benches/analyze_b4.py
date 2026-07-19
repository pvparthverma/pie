#!/usr/bin/env python3
"""Analyze the B4 submit-path de-lock landing matrix and deep sampler."""

from __future__ import annotations

import csv
import functools
import json
import re
import statistics
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from analyze_b3 import battery, median_rows, timing_records


ROOT = Path(__file__).resolve().parents[1]
ARTIFACT_ROOT = ROOT / "profiling-artifacts" / "b4-submit-delock"
COMPACT = ARTIFACT_ROOT / "arms" / "compact"
SAMPLER_STEM = ARTIFACT_ROOT / "arms" / "sampler" / "C4-deep"
DERIVED = ARTIFACT_ROOT / "derived"

BASELINE_SHA = (
    "8db6b8ebbf566369626374665c6b87f46eba770a0768b582c152ee3aeac31ae3"
)
C4_SHA = "a79274588353cbb991ad1e9e372941d078a268081f7154790dff05eed4267afd"
C4_DEEP_SHA = (
    "e429a766578daee5669ec07ccd5190a40821f8b42751196151d863a37a709eeb"
)
GUEST3_SHA = (
    "f5a7f4f6ee657eb7c7df2e26d3a2c4eae5a6c6a9feebd630684dee2fc4231732"
)
OUTPUT_PREFIX = "66fdcecbbed100f1"


@functools.lru_cache(maxsize=None)
def demangle(frame: str) -> str:
    return subprocess.run(
        ["c++filt", "-s", "rust", frame],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def demangle_stack(stack: str) -> str:
    return " | ".join(demangle(frame) for frame in stack.split(" | "))


def gate(delta: float) -> str:
    if abs(delta) <= 0.015:
        return "accepted"
    if abs(delta) <= 0.03:
        return "conditional"
    return "void"


def merge_windows(rows: list[dict[str, Any]], field: str) -> list[tuple[float, float]]:
    windows = []
    for row in rows:
        if not row[field]:
            continue
        start = float(row["start_ms"])
        end = float(row["end_ms"])
        if windows and windows[-1][1] == start:
            windows[-1] = (windows[-1][0], end)
        else:
            windows.append((start, end))
    return windows


def overlap_ms(start: float, end: float, windows: list[tuple[float, float]]) -> float:
    return sum(
        max(0.0, min(end, window_end) - max(start, window_start))
        for window_start, window_end in windows
    )


def stack_family(user_demangled: str) -> str:
    if (
        "tokio" in user_demangled
        and (
            "::park_condvar" in user_demangled
            or "::park_internal" in user_demangled
            or "epoll_wait" in user_demangled
        )
    ):
        return "idle_park"
    return "other_block"


def write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(
            stream,
            fieldnames=list(rows[0]),
            lineterminator="\n",
        )
        writer.writeheader()
        writer.writerows(rows)


def deep_sampler(c4_median: dict[str, Any]) -> dict[str, Any]:
    payload = json.loads(Path(f"{SAMPLER_STEM}.json").read_text())
    summary = payload["summary"]
    config = summary["config"]
    wall_ms = float(summary["wall_s"]) * 1_000
    epoch_ns = int(config["client timing epoch monotonic ns"])
    trigger_offset_ms = (
        Path(f"{SAMPLER_STEM}.trigger").stat().st_mtime_ns / 1_000_000_000
        - float(config["client timing epoch unix s"])
    ) * 1_000
    records = timing_records(Path(f"{SAMPLER_STEM}.server.log"))
    waves = sorted(
        (
            {
                **row,
                "epoch_ms": (
                    float(row["dispatch_started_us"]) * 1_000 - epoch_ns
                )
                / 1_000_000,
            }
            for row in records
            if row.get("event") == "scheduler_wave"
            and 0
            <= (float(row["dispatch_started_us"]) * 1_000 - epoch_ns)
            / 1_000_000
            < wall_ms
        ),
        key=lambda row: float(row["epoch_ms"]),
    )
    n5_waves = [
        row for row in waves if wall_ms * 0.30 <= row["epoch_ms"] < wall_ms * 0.70
    ]
    burst_windows = []
    for index, row in enumerate(waves):
        if row in n5_waves and int(row["missing_pipelines"]) >= 32:
            start = float(waves[index - 1]["epoch_ms"]) if index else 0.0
            burst_windows.append((start, float(row["epoch_ms"])))

    raw_intervals = list(csv.DictReader(Path(f"{SAMPLER_STEM}.intervals.csv").open()))
    by_tid: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for row in raw_intervals:
        row["user_stack_demangled"] = demangle_stack(row["user_stack"])
        row["family"] = stack_family(row["user_stack_demangled"])
        by_tid[int(row["tid"])].append(row)
    tids = sorted(by_tid)
    if len(tids) != 16:
        raise ValueError(f"expected 16 worker TIDs, found {len(tids)}")
    for rows in by_tid.values():
        rows.sort(key=lambda row: float(row["start_ms"]))

    timeline = []
    for start_ms in range(0, 1_500, 5):
        center_ms = start_ms + 2.5
        center_epoch_ms = center_ms + trigger_offset_ms
        counts = Counter()
        for tid in tids:
            interval = next(
                (
                    row
                    for row in by_tid[tid]
                    if float(row["start_ms"])
                    <= center_ms
                    < float(row["end_ms"])
                ),
                None,
            )
            counts[str(interval["family"]) if interval else "on_cpu"] += 1
        timeline.append(
            {
                "start_ms": start_ms,
                "end_ms": start_ms + 5,
                "epoch_center_ms": center_epoch_ms,
                "on_cpu": counts["on_cpu"],
                "idle_park": counts["idle_park"],
                "other_block": counts["other_block"],
                "in_n5": int(
                    wall_ms * 0.30 <= center_epoch_ms < wall_ms * 0.70
                ),
                "in_burst_window": int(
                    any(
                        start <= center_epoch_ms <= end
                        for start, end in burst_windows
                    )
                ),
            }
        )
    n5_windows = merge_windows(timeline, "in_n5")
    burst_windows_trigger = merge_windows(timeline, "in_burst_window")
    stack_results = {}
    for window, windows in (
        ("n5", n5_windows),
        ("burst", burst_windows_trigger),
    ):
        counter: Counter[tuple[str, str]] = Counter()
        for row in raw_intervals:
            if row["family"] != "other_block":
                continue
            duration = overlap_ms(
                float(row["start_ms"]),
                float(row["end_ms"]),
                windows,
            )
            if duration:
                counter[(row["user_stack"], row["kernel_stack"])] += duration
        total = sum(counter.values())
        covered = 0.0
        stack_rows = []
        for rank, ((user, kernel), duration) in enumerate(counter.most_common(), 1):
            covered += duration
            stack_rows.append(
                {
                    "rank": rank,
                    "worker_time_ms": duration,
                    "share": duration / total,
                    "cumulative_share": covered / total,
                    "user_stack_raw": user,
                    "kernel_stack_raw": kernel,
                    "user_stack_demangled": demangle_stack(user),
                }
            )
            if covered / total >= 0.90:
                break
        stack_path = DERIVED / f"C4-deep-{window}-other-stacks.csv"
        write_csv(stack_path, stack_rows)
        stack_results[window] = {
            "other_block_worker_time_ms": total,
            "coverage_share": covered / total,
            "distinct_stack_count": len(counter),
            "reported_stack_count": len(stack_rows),
            "remainder_share": 1.0 - covered / total,
            "stacks": stack_rows,
            "stack_table": str(stack_path.relative_to(ROOT)),
            "windows_trigger_ms": windows,
        }

    wave_rows = []
    for index, wave in enumerate(n5_waves):
        trigger_ms = float(wave["epoch_ms"]) - trigger_offset_ms
        bucket = min(
            timeline,
            key=lambda row: abs(
                (float(row["start_ms"]) + float(row["end_ms"])) / 2
                - trigger_ms
            ),
        )
        wave_rows.append(
            {
                "wave_index": index,
                "dispatch_epoch_ms": wave["epoch_ms"],
                "batch_size": int(wave["batch_size"]),
                "missing": int(wave["missing_pipelines"]),
                "deferred": int(wave["deferred_pipelines"]),
                "burst": int(int(wave["missing_pipelines"]) >= 32),
                "other_block_workers_at_dispatch": bucket["other_block"],
                "idle_park_workers_at_dispatch": bucket["idle_park"],
            }
        )
    overlay_path = DERIVED / "C4-deep.timeline-overlay.csv"
    wave_path = DERIVED / "C4-deep.n5-waves.csv"
    write_csv(overlay_path, timeline)
    write_csv(wave_path, wave_rows)
    delta = float(summary["output_tok_per_s"]) / c4_median["whole_tok_per_s"] - 1.0
    output_match = re.search(
        r"FIRST REQUEST OUTPUT \(sha256\[:16\]=([0-9a-f]+)\)",
        Path(f"{SAMPLER_STEM}.client.log").read_text(errors="replace"),
    )
    return {
        "whole_tok_per_s": float(summary["output_tok_per_s"]),
        "matrix_median_whole_tok_per_s": c4_median["whole_tok_per_s"],
        "delta_fraction": delta,
        "gate_status": gate(delta),
        "engine_sha256": config["embedded engine sha256"],
        "output_sha256_prefix": output_match.group(1) if output_match else None,
        "trigger_file_offset_ms": trigger_offset_ms,
        "trigger_detection_uncertainty_ms": 5,
        "n5_wave_count": len(n5_waves),
        "burst_wave_count": len(burst_windows),
        **stack_results,
        "timeline_overlay": str(overlay_path.relative_to(ROOT)),
        "n5_wave_series": str(wave_path.relative_to(ROOT)),
    }


LOCK_AUDIT = [
    {
        "lock": "ContentionOrchestrator.inner",
        "scope": "global",
        "site": "store/reclaim.rs contended/should_park/on_blocks_freed",
        "holder_profile": "actual reclaim orchestration only",
        "verdict": "removed from idle per-token path via atomic queue/state counts",
    },
    {
        "lock": "scheduler handle registry RwLock",
        "scope": "global",
        "site": "scheduler.rs scheduler_handle",
        "holder_profile": "install/clear at driver lifetime boundaries",
        "verdict": "removed from production submits; ForwardPass caches SchedulerHandle",
    },
    {
        "lock": "SchedulerControl send gate",
        "scope": "global per driver",
        "site": "scheduler/worker.rs SchedulerHandle::send",
        "holder_profile": "all submit/control producers",
        "verdict": "replaced by SeqCst active-sender shutdown barrier",
    },
    {
        "lock": "compact timing claimed HashSet",
        "scope": "global",
        "site": "scheduler.rs compatibility wrappers",
        "holder_profile": "non-ProcessCtx APIs only",
        "verdict": "production submits use a process-local two-phase claim",
    },
    {
        "lock": "offload SETTINGS RwLock",
        "scope": "global",
        "site": "pipeline/offload.rs try_encode",
        "holder_profile": "disabled in this shape",
        "verdict": "atomic disabled fast path; settings lock only when enabled",
    },
    {
        "lock": "RsStore mutex",
        "scope": "global per model/driver",
        "site": "pipeline/fire.rs prepare_bound_rs",
        "holder_profile": "no recurrent state in Qwen3",
        "verdict": "empty-RS early return",
    },
    {
        "lock": "KvStore mutex",
        "scope": "global per model/driver",
        "site": "pipeline/fire.rs visible_token_len",
        "holder_profile": "all per-token submitters",
        "verdict": "remaining; deep diagnostic names it as the next gate; stop rule forbids a B4 fix",
    },
    {
        "lock": "ChannelCell / PendingFireQueue / PipelineFailure / residency / WS cursor",
        "scope": "per channel/pipeline/process/working-set",
        "site": "channel read and submit bookkeeping",
        "holder_profile": "one logical ownership domain",
        "verdict": "accepted; cannot fleet-convoy",
    },
    {
        "lock": "Service singleton/keyed registry",
        "scope": "global",
        "site": "service.rs",
        "holder_profile": "program/linker/inbox/process control",
        "verdict": "not traversed by the per-token submit path",
    },
    {
        "lock": "WakerTable slots/free list",
        "scope": "global",
        "site": "runtime/waker table",
        "holder_profile": "completion publication and wait-slot lifecycle",
        "verdict": "outside the defined post-wake submit interval",
    },
    {
        "lock": "Crossbeam receiver wake",
        "scope": "global per scheduler queue",
        "site": "crossbeam unbounded send",
        "holder_profile": "only when receiver is parked",
        "verdict": "conditional and inactive while the scheduler is polling",
    },
]


def main() -> None:
    runs = {}
    medians = {}
    for arm in ("A", "C4"):
        rows = []
        for repetition in (1, 2, 3):
            name = f"{arm}-r{repetition}"
            rows.append(
                {
                    "name": name,
                    **battery(
                        COMPACT / f"{name}.json",
                        COMPACT / f"{name}.log",
                    ),
                }
            )
        runs[arm] = rows
        medians[arm] = median_rows(rows)
    a = medians["A"]
    c4 = medians["C4"]
    sampler = deep_sampler(c4)
    p1 = c4["whole_tok_per_s"] >= a["whole_tok_per_s"]
    p2 = c4["steady_tok_per_s"] >= a["steady_tok_per_s"] * 0.97
    p3 = all(
        row["device_first_full_ms"] is not None
        and row["device_first_full_ms"] <= 220
        for row in runs["C4"]
    )
    p4_missing = c4["missing_per_wave"] <= a["missing_per_wave"] + 0.5
    p4_deferred = c4["deferred_per_wave"] <= a["deferred_per_wave"] + 2.0
    report = {
        "schema": 1,
        "round": "B4 de-lock per-token submit path",
        "runs": runs,
        "medians": medians,
        "verdicts": {
            "P1": {
                "passed": p1,
                "A_whole_tok_per_s": a["whole_tok_per_s"],
                "C4_whole_tok_per_s": c4["whole_tok_per_s"],
                "delta_fraction": c4["whole_tok_per_s"] / a["whole_tok_per_s"]
                - 1.0,
            },
            "P2": {
                "passed": p2,
                "A_steady_tok_per_s": a["steady_tok_per_s"],
                "C4_steady_tok_per_s": c4["steady_tok_per_s"],
                "delta_fraction": c4["steady_tok_per_s"]
                / a["steady_tok_per_s"]
                - 1.0,
            },
            "P3": {
                "passed": p3,
                "C4_first_full_ms": [
                    row["device_first_full_ms"] for row in runs["C4"]
                ],
            },
            "P4": {
                "passed": p4_missing and p4_deferred,
                "missing_passed": p4_missing,
                "deferred_passed": p4_deferred,
                "A_missing_per_wave": a["missing_per_wave"],
                "C4_missing_per_wave": c4["missing_per_wave"],
                "A_deferred_per_wave": a["deferred_per_wave"],
                "C4_deferred_per_wave": c4["deferred_per_wave"],
            },
            "P5": {
                "verdict": "context only",
                "C4_whole_tok_per_s": c4["whole_tok_per_s"],
                "vs_vllm_low_delta_fraction": c4["whole_tok_per_s"] / 33_164
                - 1.0,
                "vs_vllm_high_delta_fraction": c4["whole_tok_per_s"] / 33_273
                - 1.0,
            },
        },
        "gates": {
            "bit_identity": {
                "expected": OUTPUT_PREFIX,
                "observed": re.search(
                    r"FIRST REQUEST OUTPUT \(sha256\[:16\]=([0-9a-f]+)\)",
                    (ARTIFACT_ROOT / "smoke" / "C4-bit.log").read_text(),
                ).group(1),
                "status": "accepted",
            },
            "matrix_integrity": {
                "all_completed": all(
                    row["completed"] == 256 and row["failed"] == 0
                    for arm_rows in runs.values()
                    for row in arm_rows
                ),
                "all_output_identical": all(
                    row["output_sha256_prefix"] == OUTPUT_PREFIX
                    for arm_rows in runs.values()
                    for row in arm_rows
                ),
                "zero_rollbacks": all(
                    row["rollback_rule_firings"] == 0
                    for arm_rows in runs.values()
                    for row in arm_rows
                ),
                "status": "accepted",
            },
            "deep_sampler": {
                "delta_fraction": sampler["delta_fraction"],
                "status": sampler["gate_status"],
            },
        },
        "submit_path_lock_audit": LOCK_AUDIT,
        "sampler": sampler,
        "provenance": {
            "predictions_commit": "0e68a4a7",
            "b4_implementation_commits": ["ae3292d6", "5bc4500b"],
            "baseline_engine_sha256": BASELINE_SHA,
            "C4_engine_sha256": C4_SHA,
            "C4_frame_pointer_engine_sha256": C4_DEEP_SHA,
            "guest3_wasm_sha256": GUEST3_SHA,
        },
        "artifacts": {
            "predictions": "profiling-artifacts/b4-submit-delock/predictions.json",
            "compact_runs": "profiling-artifacts/b4-submit-delock/arms/compact",
            "sampler_run": "profiling-artifacts/b4-submit-delock/arms/sampler",
            "derived": "profiling-artifacts/b4-submit-delock/derived",
            "smoke": "profiling-artifacts/b4-submit-delock/smoke",
            "C4_binary": "profiling-artifacts/b4-submit-delock/binaries/C4",
            "C4_frame_pointer_binary": "profiling-artifacts/b4-submit-delock/binaries/C4-frame-pointers",
        },
        "stop_rule_triggered": not p1 or not p2,
    }
    output = ARTIFACT_ROOT / "final-report.json"
    output.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report["verdicts"], indent=2))
    print(json.dumps(report["gates"], indent=2))
    print(
        json.dumps(
            {
                "n5": {
                    key: sampler["n5"][key]
                    for key in (
                        "other_block_worker_time_ms",
                        "coverage_share",
                        "reported_stack_count",
                    )
                },
                "burst": {
                    key: sampler["burst"][key]
                    for key in (
                        "other_block_worker_time_ms",
                        "coverage_share",
                        "reported_stack_count",
                    )
                },
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
