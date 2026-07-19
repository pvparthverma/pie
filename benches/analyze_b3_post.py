#!/usr/bin/env python3
"""Attribute B3 other-block worker time from existing and deep captures."""

from __future__ import annotations

import csv
import functools
import json
import statistics
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from analyze_b3 import classify_interval, diagnostics, timing_records


ROOT = Path(__file__).resolve().parents[1]
B3_ROOT = ROOT / "profiling-artifacts" / "b3-settle-deblock"
POST_ROOT = ROOT / "profiling-artifacts" / "b3-post-other-block"
DERIVED = POST_ROOT / "derived"
DEEP_STEM = POST_ROOT / "deep-capture" / "C-deep"
C_MATRIX_MEDIAN = 27_177.73479061857


@functools.lru_cache(maxsize=None)
def demangle(frame: str) -> str:
    result = subprocess.run(
        ["c++filt", "-s", "rust", frame],
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def demangle_stack(stack: str) -> str:
    return " | ".join(demangle(frame) for frame in stack.split(" | "))


def merge_windows(rows: list[dict[str, str]], field: str) -> list[tuple[float, float]]:
    windows: list[tuple[float, float]] = []
    for row in rows:
        if not int(row[field]):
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


def coverage_rows(
    counter: Counter[tuple[str, str]],
    threshold: float = 0.90,
) -> tuple[list[dict[str, Any]], float, float]:
    total = sum(counter.values())
    covered = 0.0
    rows = []
    for rank, ((user, kernel), duration) in enumerate(counter.most_common(), 1):
        covered += duration
        rows.append(
            {
                "rank": rank,
                "worker_time_ms": duration,
                "share": duration / total if total else 0.0,
                "cumulative_share": covered / total if total else 0.0,
                "user_stack_raw": user,
                "kernel_stack_raw": kernel,
                "user_stack_demangled": demangle_stack(user),
            }
        )
        if not total or covered / total >= threshold:
            break
    return rows, total, covered / total if total else 1.0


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


def original_capture(arm: str) -> dict[str, Any]:
    intervals = list(
        csv.DictReader(
            (
                B3_ROOT
                / "arms"
                / "sampler"
                / f"{arm}-sampler.intervals.csv"
            ).open()
        )
    )
    overlay = list(
        csv.DictReader(
            (
                B3_ROOT
                / "derived"
                / f"{arm}-sampler.timeline-overlay.csv"
            ).open()
        )
    )
    result = {
        "thread_names": sorted({row["thread_name"] for row in intervals}),
        "thread_count": len({row["tid"] for row in intervals}),
    }
    for window, field in (
        ("n5", "in_n5"),
        ("burst", "in_burst_window"),
    ):
        windows = merge_windows(overlay, field)
        counter: Counter[tuple[str, str]] = Counter()
        for row in intervals:
            if classify_interval(row) != "other_block":
                continue
            duration = overlap_ms(
                float(row["start_ms"]),
                float(row["end_ms"]),
                windows,
            )
            if duration:
                counter[(row["user_stack"], row["kernel_stack"])] += duration
        rows, total, covered = coverage_rows(counter)
        path = DERIVED / f"{arm}-{window}-other-block-stacks.csv"
        write_csv(path, rows)
        result[window] = {
            "other_block_worker_time_ms": total,
            "coverage_share": covered,
            "reported_stack_count": len(rows),
            "distinct_stack_count": len(counter),
            "remainder_share": 1.0 - covered,
            "stacks": rows,
            "stack_table": str(path.relative_to(ROOT)),
            "windows_trigger_ms": windows,
        }
    return result


def deep_windows() -> tuple[
    list[tuple[float, float]],
    list[tuple[float, float]],
    dict[str, Any],
]:
    summary = json.loads(Path(f"{DEEP_STEM}.json").read_text())["summary"]
    config = summary["config"]
    wall_ms = float(summary["wall_s"]) * 1_000
    epoch_ns = int(config["client timing epoch monotonic ns"])
    trigger_offset_ms = (
        Path(f"{DEEP_STEM}.trigger").stat().st_mtime_ns / 1_000_000_000
        - float(config["client timing epoch unix s"])
    ) * 1_000
    waves = sorted(
        (
            {
                **row,
                "epoch_ms": (
                    float(row["dispatch_started_us"]) * 1_000 - epoch_ns
                )
                / 1_000_000,
            }
            for row in timing_records(Path(f"{DEEP_STEM}.server.log"))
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
    burst_windows_epoch = []
    for index, row in enumerate(waves):
        if row in n5_waves and int(row["missing_pipelines"]) >= 32:
            start = float(waves[index - 1]["epoch_ms"]) if index else 0.0
            burst_windows_epoch.append((start, float(row["epoch_ms"])))
    timeline = []
    for start_ms in range(0, 1_500, 5):
        center_epoch_ms = start_ms + 2.5 + trigger_offset_ms
        timeline.append(
            {
                "start_ms": start_ms,
                "end_ms": start_ms + 5,
                "in_n5": int(
                    wall_ms * 0.30 <= center_epoch_ms < wall_ms * 0.70
                ),
                "in_burst": int(
                    any(
                        start <= center_epoch_ms <= end
                        for start, end in burst_windows_epoch
                    )
                ),
            }
        )
    return (
        merge_windows(timeline, "in_n5"),
        merge_windows(timeline, "in_burst"),
        {
            "wall_ms": wall_ms,
            "trigger_file_offset_ms": trigger_offset_ms,
            "trigger_detection_uncertainty_ms": 5,
            "n5_wave_count": len(n5_waves),
            "burst_wave_count": len(burst_windows_epoch),
        },
    )


def deep_family(user_demangled: str) -> str:
    if (
        "tokio" in user_demangled
        and (
            "::park_condvar" in user_demangled
            or "::park_internal" in user_demangled
            or "epoll_wait" in user_demangled
        )
    ):
        return "idle_park"
    if "Mutex<pie_engine" in user_demangled and "::store::kv::KvStore>>::lock" in user_demangled:
        return "kv_mutex"
    if any(
        token in user_demangled
        for token in (
            "::finalize_op",
            "::finalize_fire_await",
            "::drain_settled",
            "PendingFireQueue>::finalize_guard",
            "KvStoreExecutor",
            "::materialize_channel",
        )
    ):
        return "finalize_path"
    if (
        "Mutex<pie_engine" in user_demangled
        and "::store::reclaim::Inner>>::lock" in user_demangled
    ):
        return "reclaim_orchestrator"
    return "other_block"


def deep_capture() -> dict[str, Any]:
    intervals = list(csv.DictReader(Path(f"{DEEP_STEM}.intervals.csv").open()))
    n5_windows, burst_windows, metadata = deep_windows()
    result = {
        "thread_names": sorted({row["thread_name"] for row in intervals}),
        "thread_count": len({row["tid"] for row in intervals}),
        **metadata,
    }
    for window, windows in (("n5", n5_windows), ("burst", burst_windows)):
        by_stack: Counter[tuple[str, str, str]] = Counter()
        by_family: Counter[str] = Counter()
        for row in intervals:
            duration = overlap_ms(
                float(row["start_ms"]),
                float(row["end_ms"]),
                windows,
            )
            if not duration:
                continue
            user_demangled = demangle_stack(row["user_stack"])
            family = deep_family(user_demangled)
            by_stack[(family, row["user_stack"], row["kernel_stack"])] += duration
            by_family[family] += duration
        other_families = {"finalize_path", "reclaim_orchestrator", "other_block"}
        other_total = sum(by_family[family] for family in other_families)
        other_counter: Counter[tuple[str, str]] = Counter()
        family_by_stack = {}
        for (family, user, kernel), duration in by_stack.items():
            if family in other_families:
                other_counter[(user, kernel)] += duration
                family_by_stack[(user, kernel)] = family
        rows, _, covered = coverage_rows(other_counter)
        for row in rows:
            key = (row["user_stack_raw"], row["kernel_stack_raw"])
            row["family"] = family_by_stack[key]
        path = DERIVED / f"C-deep-{window}-resolved-other-stacks.csv"
        write_csv(path, rows)
        all_rows, _, _ = coverage_rows(other_counter, threshold=1.0)
        for row in all_rows:
            key = (row["user_stack_raw"], row["kernel_stack_raw"])
            row["family"] = family_by_stack[key]
        finalize_rows = [
            row for row in all_rows if row["family"] == "finalize_path"
        ]
        finalize_path = DERIVED / f"C-deep-{window}-finalize-path-stacks.csv"
        write_csv(finalize_path, finalize_rows)
        result[window] = {
            "parked_worker_time_ms": sum(by_family.values()),
            "other_block_worker_time_ms": other_total,
            "family_worker_time_ms": dict(by_family),
            "finalize_path_share_of_other": (
                by_family["finalize_path"] / other_total if other_total else 0.0
            ),
            "reclaim_orchestrator_share_of_other": (
                by_family["reclaim_orchestrator"] / other_total
                if other_total
                else 0.0
            ),
            "coverage_share": covered,
            "reported_stack_count": len(rows),
            "stacks": rows,
            "stack_table": str(path.relative_to(ROOT)),
            "finalize_stack_table": str(finalize_path.relative_to(ROOT)),
            "windows_trigger_ms": windows,
        }
    summary = json.loads(Path(f"{DEEP_STEM}.json").read_text())["summary"]
    delta = float(summary["output_tok_per_s"]) / C_MATRIX_MEDIAN - 1.0
    result["gate"] = {
        "whole_tok_per_s": float(summary["output_tok_per_s"]),
        "C_matrix_median_tok_per_s": C_MATRIX_MEDIAN,
        "delta_fraction": delta,
        "status": (
            "accepted"
            if abs(delta) <= 0.015
            else ("conditional" if abs(delta) <= 0.03 else "void")
        ),
        "engine_sha256": summary["config"]["embedded engine sha256"],
        "output_sha256_prefix": diagnostics(
            Path(f"{DEEP_STEM}.client.log")
        )["output_sha256_prefix"],
    }
    return result


def main() -> None:
    existing = {arm: original_capture(arm) for arm in ("B", "C")}
    deep = deep_capture()
    h6_share = deep["burst"]["finalize_path_share_of_other"]
    report = {
        "schema": 1,
        "round": "B3-post other-block stack attribution",
        "existing_captures": existing,
        "deep_capture": deep,
        "executor_thread_accounting": {
            "available": False,
            "captured_thread_names": deep["thread_names"],
            "captured_thread_count": deep["thread_count"],
            "reason": (
                "The BCC sampler filters to the 16 main tokio-rt-worker TIDs; "
                "pie-kv-finalize is not present."
            ),
        },
        "H6": {
            "verdict": "UNSUPPORTED" if h6_share < 0.60 else "SUPPORTED",
            "finalize_path_share_of_C_burst_other": h6_share,
            "threshold": 0.60,
            "dominant_mechanism": "store::reclaim::ContentionOrchestrator.inner mutex",
            "dominant_share_of_C_burst_other": deep["burst"][
                "reclaim_orchestrator_share_of_other"
            ],
            "source_seam": [
                "runtime/engine/src/inferlet/host/forward.rs:768-775",
                "runtime/engine/src/inferlet/process/preemption.rs:241-250",
                "runtime/engine/src/store/reclaim.rs:410-412",
                "runtime/engine/src/store/reclaim.rs:641-645",
            ],
        },
        "artifacts": {
            "existing_intervals": (
                "profiling-artifacts/b3-settle-deblock/arms/sampler/"
            ),
            "existing_overlays": (
                "profiling-artifacts/b3-settle-deblock/derived/"
            ),
            "deep_capture": (
                "profiling-artifacts/b3-post-other-block/deep-capture/"
            ),
            "stack_tables": (
                "profiling-artifacts/b3-post-other-block/derived/"
            ),
        },
    }
    output = POST_ROOT / "final-report.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2) + "\n")
    print(
        json.dumps(
            {
                "B": {
                    window: {
                        key: existing["B"][window][key]
                        for key in (
                            "other_block_worker_time_ms",
                            "coverage_share",
                            "reported_stack_count",
                        )
                    }
                    for window in ("n5", "burst")
                },
                "C": {
                    window: {
                        key: existing["C"][window][key]
                        for key in (
                            "other_block_worker_time_ms",
                            "coverage_share",
                            "reported_stack_count",
                        )
                    }
                    for window in ("n5", "burst")
                },
                "deep_gate": deep["gate"],
                "deep_n5": deep["n5"]["family_worker_time_ms"],
                "deep_burst": deep["burst"]["family_worker_time_ms"],
                "H6": report["H6"],
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
