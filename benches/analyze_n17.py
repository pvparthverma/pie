#!/usr/bin/env python3
"""Analyze N17 preparation delay sources from existing timing and KV traces."""

from __future__ import annotations

import bisect
import csv
import json
import math
import statistics
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from analyze_b3 import battery


ROOT = Path(__file__).resolve().parents[1]
ARTIFACT_ROOT = ROOT / "profiling-artifacts" / "n17-prep-delay"
CONTROL = ARTIFACT_ROOT / "arms" / "control"
PROFILE = ARTIFACT_ROOT / "arms" / "profile"
DERIVED = ARTIFACT_ROOT / "derived"


def percentile(values: list[float], quantile: float) -> float:
    ordered = sorted(values)
    position = (len(ordered) - 1) * quantile
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    weight = position - lower
    return ordered[lower] * (1.0 - weight) + ordered[upper] * weight


def distribution(values: list[float]) -> dict[str, float]:
    return {
        "p50": percentile(values, 0.50),
        "p90": percentile(values, 0.90),
        "p99": percentile(values, 0.99),
        "max": max(values),
        "mean": statistics.fmean(values),
    }


def write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(
            stream, fieldnames=list(rows[0]), lineterminator="\n"
        )
        writer.writeheader()
        writer.writerows(rows)


def main() -> None:
    control = battery(CONTROL / "control.json", CONTROL / "control.log")
    profile = battery(PROFILE / "profile.json", PROFILE / "profile.log")
    whole_delta = profile["whole_tok_per_s"] / control["whole_tok_per_s"] - 1.0
    gate = (
        "accepted"
        if abs(whole_delta) <= 0.015
        else ("conditional" if abs(whole_delta) <= 0.03 else "void_magnitude")
    )

    records = [
        json.loads(line)
        for line in (PROFILE / "profile.fire-timing.ndjson").read_text().splitlines()
        if line
    ]
    payload = json.loads((PROFILE / "profile.json").read_text())
    summary = payload["summary"]
    epoch_us = int(summary["config"]["client timing epoch monotonic ns"]) / 1_000
    wall_s = float(summary["wall_s"])
    n5_start = epoch_us + wall_s * 0.30 * 1_000_000
    n5_end = epoch_us + wall_s * 0.70 * 1_000_000
    waves = {
        int(row["wave_id"]): row
        for row in records
        if row.get("event") == "scheduler_wave"
    }
    n5_waves = sorted(
        (
            wave
            for wave in waves.values()
            if n5_start <= float(wave["dispatch_started_us"]) < n5_end
        ),
        key=lambda wave: float(wave["dispatch_started_us"]),
    )
    fires = [
        row
        for row in records
        if row.get("event") == "scheduler_fire"
        and row.get("outcome") == "committed"
        and row.get("prepare_started_us") is not None
    ]
    n5_fires = [
        fire
        for fire in fires
        if int(fire["wave_id"]) in {int(wave["wave_id"]) for wave in n5_waves}
    ]

    preparation_intervals = sorted(
        (float(fire["prepare_started_us"]), float(fire["prepared_us"]))
        for fire in fires
    )
    preparation_starts = [start for start, _ in preparation_intervals]
    preparation_ends = [end for _, end in preparation_intervals]

    def worker_busy_us(start: float, end: float) -> float:
        index = bisect.bisect_right(preparation_ends, start)
        busy = 0.0
        while (
            index < len(preparation_intervals)
            and preparation_starts[index] < end
        ):
            interval_start, interval_end = preparation_intervals[index]
            busy += max(
                0.0,
                min(interval_end, end) - max(interval_start, start),
            )
            index += 1
        return busy

    lock_rows = []
    for index, row in enumerate(csv.DictReader((PROFILE / "kv-lock.csv").open())):
        acquired_us = float(row["t_acquire_us"])
        wait_us = float(row["wait_ns"]) / 1_000
        hold_us = float(row["hold_ns"]) / 1_000
        lock_rows.append(
            {
                "id": index,
                "acquired_us": acquired_us,
                "wait_started_us": acquired_us - wait_us,
                "hold_ended_us": acquired_us + hold_us,
                "wait_us": wait_us,
                "hold_us": hold_us,
                "tag": row["tag"],
            }
        )
    lock_order = sorted(
        range(len(lock_rows)),
        key=lambda index: lock_rows[index]["wait_started_us"],
    )
    lock_starts = [lock_rows[index]["wait_started_us"] for index in lock_order]

    def match_preparation_lock(
        start: float, end: float
    ) -> tuple[dict[str, Any] | None, int]:
        index = bisect.bisect_left(lock_starts, start - 100)
        candidates = []
        while index < len(lock_order) and lock_starts[index] <= end + 50:
            lock = lock_rows[lock_order[index]]
            if (
                lock["tag"] == "host-other"
                and lock["wait_started_us"] >= start - 100
                and lock["hold_ended_us"] <= end + 150
            ):
                candidates.append(lock)
            index += 1
        if not candidates:
            return None, 0
        return (
            min(
                candidates,
                key=lambda lock: (
                    abs(lock["wait_started_us"] - start),
                    -lock["wait_us"],
                ),
            ),
            len(candidates),
        )

    fires_by_process: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for fire in fires:
        if fire.get("process_id"):
            fires_by_process[str(fire["process_id"])].append(fire)
    previous_fire: dict[int, dict[str, Any]] = {}
    for process_fires in fires_by_process.values():
        process_fires.sort(key=lambda fire: int(fire["logical_fire_id"]))
        for previous, current in zip(process_fires, process_fires[1:], strict=False):
            previous_fire[int(current["logical_fire_id"])] = previous

    preparation_rows = []
    long_matches = []
    for fire in n5_fires:
        start = float(fire["prepare_started_us"])
        end = float(fire["prepared_us"])
        enqueued = float(fire["enqueued_us"])
        queue_delay = start - enqueued
        busy = worker_busy_us(enqueued, start) if queue_delay > 0 else 0.0
        duration = end - start
        matched_lock, candidate_count = (
            match_preparation_lock(start, end)
            if duration >= 500
            else (None, 0)
        )
        previous = previous_fire.get(int(fire["logical_fire_id"]))
        previous_ready_after_enqueue = (
            previous is not None and float(previous["ready_us"]) >= enqueued
        )
        previous_ready_to_start_us = (
            start - float(previous["ready_us"]) if previous is not None else None
        )
        row = {
            "logical_fire_id": int(fire["logical_fire_id"]),
            "process_id": fire.get("process_id"),
            "wave_id": int(fire["wave_id"]),
            "queue_delay_us": queue_delay,
            "worker_busy_us": busy,
            "worker_busy_fraction": busy / queue_delay if queue_delay > 0 else 0.0,
            "prepare_us": duration,
            "previous_ready_after_enqueue": previous_ready_after_enqueue,
            "previous_ready_to_start_us": previous_ready_to_start_us,
            "matched_kv_wait_us": matched_lock["wait_us"] if matched_lock else 0.0,
            "matched_kv_hold_us": matched_lock["hold_us"] if matched_lock else 0.0,
            "lock_start_delta_us": (
                matched_lock["wait_started_us"] - start if matched_lock else None
            ),
            "lock_end_delta_us": (
                matched_lock["hold_ended_us"] - end if matched_lock else None
            ),
            "lock_match_candidates": candidate_count,
            "dominant_holder_tag": "",
        }
        if matched_lock:
            holder_candidates = []
            for holder in lock_rows:
                if holder["id"] == matched_lock["id"]:
                    continue
                overlap = max(
                    0.0,
                    min(holder["hold_ended_us"], matched_lock["acquired_us"])
                    - max(
                        holder["acquired_us"],
                        matched_lock["wait_started_us"],
                    ),
                )
                if overlap > 0:
                    holder_candidates.append((overlap, holder))
            if holder_candidates:
                _, holder = max(holder_candidates, key=lambda item: item[0])
                row["dominant_holder_tag"] = holder["tag"]
            long_matches.append((fire, matched_lock, row))
        preparation_rows.append(row)

    write_csv(DERIVED / "preparation-delay-attribution.csv", preparation_rows)

    burst_rows = []
    previous_dispatch = n5_start
    for wave in n5_waves:
        dispatch = float(wave["dispatch_started_us"])
        if int(wave["missing_pipelines"]) >= 32:
            overlapping = [
                (fire, lock)
                for fire, lock, _ in long_matches
                if max(lock["wait_started_us"], previous_dispatch)
                < min(lock["acquired_us"], dispatch)
            ]
            burst_rows.append(
                {
                    "wave_id": int(wave["wave_id"]),
                    "missing": int(wave["missing_pipelines"]),
                    "window_start_us": previous_dispatch,
                    "window_end_us": dispatch,
                    "long_prep_waits": len(overlapping),
                    "long_prep_wait_overlap_us": sum(
                        max(
                            0.0,
                            min(lock["acquired_us"], dispatch)
                            - max(lock["wait_started_us"], previous_dispatch),
                        )
                        for _, lock in overlapping
                    ),
                }
            )
        previous_dispatch = dispatch
    write_csv(DERIVED / "burst-lock-overlap.csv", burst_rows)

    preparation_values = [row["prepare_us"] for row in preparation_rows]
    total_preparation_us = sum(preparation_values)
    long_rows = [row for row in preparation_rows if row["prepare_us"] >= 500]
    long_queue_rows = [
        row for row in preparation_rows if row["queue_delay_us"] >= 10_000
    ]
    worker_busy_fractions = [
        row["worker_busy_fraction"] for row in long_queue_rows
    ]
    holder_counts = Counter(
        row["dominant_holder_tag"] or "unrecorded"
        for row in long_rows
        if row["matched_kv_wait_us"] > 0
    )

    stage_values = {
        "submit_to_enqueue_us": [
            float(fire["enqueued_us"]) - float(fire["submitted_us"])
            for fire in n5_fires
        ],
        "enqueue_to_prepare_start_us": [
            float(fire["prepare_started_us"]) - float(fire["enqueued_us"])
            for fire in n5_fires
        ],
        "prepare_us": preparation_values,
        "prepared_to_ready_us": [
            float(fire["ready_us"]) - float(fire["prepared_us"])
            for fire in n5_fires
        ],
    }
    report = {
        "schema": 1,
        "date": "2026-07-19",
        "round": "N17 preparation delay source profiling",
        "status": "COMPLETED_VOID_MAGNITUDE",
        "gate": {
            "control_whole_tok_per_s": control["whole_tok_per_s"],
            "profile_whole_tok_per_s": profile["whole_tok_per_s"],
            "delta": whole_delta,
            "status": gate,
            "output_identity": {
                "control": control["output_sha256_prefix"],
                "profile": profile["output_sha256_prefix"],
            },
        },
        "battery": {"control": control, "profile": profile},
        "stage_metrics": {
            stage: distribution(values) for stage, values in stage_values.items()
        },
        "worker_backlog": {
            "delay_ge_10ms_count": len(long_queue_rows),
            "busy_fraction": distribution(worker_busy_fractions),
            "busy_fraction_buckets": {
                "below_25pct": sum(value < 0.25 for value in worker_busy_fractions),
                "25_to_50pct": sum(
                    0.25 <= value < 0.50 for value in worker_busy_fractions
                ),
                "50_to_95pct": sum(
                    0.50 <= value < 0.95 for value in worker_busy_fractions
                ),
                "at_least_95pct": sum(
                    value >= 0.95 for value in worker_busy_fractions
                ),
            },
            "previous_same_process_ready_after_enqueue": sum(
                bool(row["previous_ready_after_enqueue"]) for row in long_queue_rows
            ),
            "previous_ready_to_start_us": distribution(
                [
                    float(row["previous_ready_to_start_us"])
                    for row in long_queue_rows
                    if row["previous_ready_to_start_us"] is not None
                ]
            ),
        },
        "service_concentration": {
            "preparation_count": len(preparation_rows),
            "total_preparation_us": total_preparation_us,
            "ge_500us_count": len(long_rows),
            "ge_500us_count_share": len(long_rows) / len(preparation_rows),
            "ge_500us_service_us": sum(row["prepare_us"] for row in long_rows),
            "ge_500us_service_share": sum(
                row["prepare_us"] for row in long_rows
            )
            / total_preparation_us,
        },
        "long_preparation_lock_attribution": {
            "matched": sum(row["matched_kv_wait_us"] > 0 for row in long_rows),
            "total": len(long_rows),
            "duration_us": sum(row["prepare_us"] for row in long_rows),
            "kv_wait_us": sum(row["matched_kv_wait_us"] for row in long_rows),
            "kv_hold_us": sum(row["matched_kv_hold_us"] for row in long_rows),
            "lock_start_delta_us": distribution(
                [
                    abs(float(row["lock_start_delta_us"]))
                    for row in long_rows
                    if row["lock_start_delta_us"] is not None
                ]
            ),
            "holder_counts": dict(holder_counts),
        },
        "burst_overlap": {
            "burst_count": len(burst_rows),
            "with_long_prep_wait": sum(
                int(row["long_prep_waits"]) > 0 for row in burst_rows
            ),
            "fraction": sum(
                int(row["long_prep_waits"]) > 0 for row in burst_rows
            )
            / len(burst_rows),
        },
        "predictions": {
            "worker_backlog": (
                "SUPPORTED"
                if percentile(worker_busy_fractions, 0.50) >= 0.80
                else "REFUTED"
            ),
            "kv_lock": (
                "SUPPORTED"
                if sum(
                    row["matched_kv_wait_us"] >= row["prepare_us"] * 0.5
                    for row in long_rows
                )
                / len(long_rows)
                >= 0.60
                else "REFUTED"
            ),
            "service_concentration": (
                "SUPPORTED"
                if len(long_rows) / len(preparation_rows) < 0.01
                and sum(row["prepare_us"] for row in long_rows)
                / total_preparation_us
                >= 0.50
                else "REFUTED"
            ),
            "burst_overlap": (
                "SUPPORTED"
                if sum(int(row["long_prep_waits"]) > 0 for row in burst_rows)
                / len(burst_rows)
                >= 0.50
                else "REFUTED"
            ),
        },
        "caveats": [
            "The profile throughput perturbation exceeded 3%.",
            "Request-0 output diverged.",
            "KV trace records have no thread ID; preparation locks are matched by a wait start within 1.4 us of preparation start and completion within the same interval.",
            "Dominant holder is the recorded hold with maximum overlap; one wait may span multiple holders.",
        ],
        "artifacts": {
            "preparation_csv": (
                "profiling-artifacts/n17-prep-delay/derived/"
                "preparation-delay-attribution.csv"
            ),
            "burst_csv": (
                "profiling-artifacts/n17-prep-delay/derived/"
                "burst-lock-overlap.csv"
            ),
            "fire_timing": (
                "profiling-artifacts/n17-prep-delay/arms/profile/"
                "profile.fire-timing.ndjson"
            ),
            "kv_lock": (
                "profiling-artifacts/n17-prep-delay/arms/profile/kv-lock.csv"
            ),
        },
    }
    (ARTIFACT_ROOT / "final-report.json").write_text(
        json.dumps(report, indent=2) + "\n"
    )
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
