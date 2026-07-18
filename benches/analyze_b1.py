#!/usr/bin/env python3
"""Analyze B1 awaitable-scheduler A/B artifacts."""

from __future__ import annotations

import json
import math
import re
import statistics
from collections import Counter
from pathlib import Path
from typing import Any

from analyze_n11 import engine_waterfall, first_fire, records
from analyze_n12 import n5_battery


ROOT = Path(__file__).resolve().parents[1]
ARTIFACT_ROOT = ROOT / "profiling-artifacts" / "b1-scheduler-async"
COMPACT_ROOT = ARTIFACT_ROOT / "arms" / "compact"
WATERFALL_ROOT = ARTIFACT_ROOT / "arms" / "waterfall"

BASELINE_ENGINE_SHA = "8db6b8ebbf566369626374665c6b87f46eba770a0768b582c152ee3aeac31ae3"
B1_ENGINE_SHA = "473b050949bac6cf94b9aeac577a2bab7c5e27c3390a36f5be377c9ddf721bcd"
GUEST3_SHA = "f5a7f4f6ee657eb7c7df2e26d3a2c4eae5a6c6a9feebd630684dee2fc4231732"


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
    }


def diagnostic_counts(log: Path) -> dict[str, int | str | None]:
    text = log.read_text()
    output = re.search(
        r"FIRST REQUEST OUTPUT \(sha256\[:16\]=([0-9a-f]+)\)",
        text,
    )
    return {
        "output_sha256_prefix": output.group(1) if output else None,
        "rollback_rule_firings": text.count("scheduler cancellation rollback")
        + len(
            re.findall(
                r"scheduler registration rollback closed registered channels.*cancellation=true",
                text,
            )
        ),
        "close_failures": len(
            re.findall(
                r"scheduler close_(?:instance|channel) (?:failed|skipped)",
                text,
            )
        ),
    }


def battery(root: Path, name: str) -> dict[str, Any]:
    return {
        "name": name,
        **n5_battery(
            root / f"{name}.json",
            root / f"{name}.fire-timing.ndjson",
        ),
        **diagnostic_counts(root / f"{name}.log"),
        "result": str((root / f"{name}.json").relative_to(ROOT)),
        "ledger": str(
            (root / f"{name}.fire-timing.ndjson").relative_to(ROOT)
        ),
        "log": str((root / f"{name}.log").relative_to(ROOT)),
    }


def median_rows(rows: list[dict[str, Any]]) -> dict[str, Any]:
    fields = (
        "whole_tok_per_s",
        "steady_tok_per_s",
        "missing_per_wave",
        "deferred_per_wave",
        "depth_capped_per_wave",
        "demotions",
        "device_first_full_ms",
    )
    medians: dict[str, Any] = {}
    for field in fields:
        values = [row[field] for row in rows if row[field] is not None]
        medians[field] = statistics.median(values) if values else None
    return medians


def queue_evidence(name: str) -> dict[str, Any]:
    payload = json.loads((WATERFALL_ROOT / f"{name}.json").read_text())
    all_records = records(WATERFALL_ROOT / f"{name}.fire-timing.ndjson")
    request_ids = {
        str(row["process_id"])
        for row in payload["requests"]
        if isinstance(row.get("process_id"), str)
    }
    bindings = [
        row
        for row in all_records
        if row.get("event") == "forward_pass_bound"
        and str(row.get("process_id")) in request_ids
    ]
    fires = [first_fire(all_records, process_id) for process_id in request_ids]
    controls = [
        row
        for row in all_records
        if row.get("event") == "control_dispatched"
    ]
    control_summary = {}
    for kind in sorted({str(row["kind"]) for row in controls}):
        selected = [row for row in controls if row["kind"] == kind]
        control_summary[kind] = {
            "count": len(selected),
            "occupancy_total_ms": sum(
                float(row["occupancy_us"]) for row in selected
            )
            / 1_000,
            "start_span_ms": (
                max(float(row["started_us"]) for row in selected)
                - min(float(row["started_us"]) for row in selected)
            )
            / 1_000
            if len(selected) > 1
            else 0.0,
        }
    return {
        "bind_us": distribution([float(row["bind_us"]) for row in bindings]),
        "driver_bind_us": distribution(
            [float(row["driver_bind_us"]) for row in bindings]
        ),
        "first_fire_submit_span_ms": (
            max(float(row["submitted_us"]) for row in fires)
            - min(float(row["submitted_us"]) for row in fires)
        )
        / 1_000,
        "enqueue_to_prepare_start_us": distribution(
            [
                float(row["prepare_started_us"]) - float(row["enqueued_us"])
                for row in fires
            ]
        ),
        "control_summary": control_summary,
    }


def relative_delta(candidate: float, baseline: float) -> float:
    return candidate / baseline - 1.0


def main() -> None:
    compact_runs = {
        arm: [battery(COMPACT_ROOT, f"{arm}-r{rep}") for rep in (1, 2, 3)]
        for arm in ("baseline", "b1")
    }
    medians = {
        arm: median_rows(rows) for arm, rows in compact_runs.items()
    }
    baseline = medians["baseline"]
    b1 = medians["b1"]
    waterfall_runs = {
        arm: battery(WATERFALL_ROOT, f"{arm}-waterfall")
        for arm in ("baseline", "b1")
    }
    waterfalls = {}
    queues = {}
    for arm in ("baseline", "b1"):
        name = f"{arm}-waterfall"
        payload = json.loads((WATERFALL_ROOT / f"{name}.json").read_text())
        all_records = records(
            WATERFALL_ROOT / f"{name}.fire-timing.ndjson"
        )
        waterfalls[arm] = engine_waterfall(payload, all_records)
        queues[arm] = queue_evidence(name)

    received_shrink = 1.0 - (
        waterfalls["b1"]["spans_ms"]["received"]
        / waterfalls["baseline"]["spans_ms"]["received"]
    )
    task_shrink = 1.0 - (
        waterfalls["b1"]["spans_ms"]["task_start"]
        / waterfalls["baseline"]["spans_ms"]["task_start"]
    )
    p4_missing = b1["missing_per_wave"] <= baseline["missing_per_wave"] * 1.20
    p4_demotions = b1["demotions"] <= baseline["demotions"] * 1.20
    verdicts = {
        "P1": {
            "verdict": "FAIL",
            "baseline_median_tok_per_s": baseline["whole_tok_per_s"],
            "b1_median_tok_per_s": b1["whole_tok_per_s"],
            "delta_fraction": relative_delta(
                b1["whole_tok_per_s"], baseline["whole_tok_per_s"]
            ),
            "required_b1_tok_per_s": baseline["whole_tok_per_s"] * 1.05,
        },
        "P2": {
            "verdict": "FAIL",
            "baseline_median_device_first_full_ms": baseline[
                "device_first_full_ms"
            ],
            "b1_median_device_first_full_ms": b1["device_first_full_ms"],
            "reason": "No B1 compact run reached a 256-row settled wave.",
        },
        "P3": {
            "verdict": "FLAG",
            "baseline_median_steady_tok_per_s": baseline["steady_tok_per_s"],
            "b1_median_steady_tok_per_s": b1["steady_tok_per_s"],
            "delta_fraction": relative_delta(
                b1["steady_tok_per_s"], baseline["steady_tok_per_s"]
            ),
        },
        "P4": {
            "verdict": "FAIL",
            "missing_passed": p4_missing,
            "demotions_passed": p4_demotions,
            "baseline_median_missing_per_wave": baseline["missing_per_wave"],
            "b1_median_missing_per_wave": b1["missing_per_wave"],
            "baseline_median_demotions": baseline["demotions"],
            "b1_median_demotions": b1["demotions"],
            "demotions_delta_fraction": relative_delta(
                b1["demotions"], baseline["demotions"]
            ),
        },
        "P5": {
            "verdict": "PASS",
            "gate_status": "conditional",
            "paired_baseline_received_span_ms": waterfalls["baseline"][
                "spans_ms"
            ]["received"],
            "b1_received_span_ms": waterfalls["b1"]["spans_ms"]["received"],
            "received_shrink_fraction": received_shrink,
            "paired_baseline_task_span_ms": waterfalls["baseline"]["spans_ms"][
                "task_start"
            ],
            "b1_task_span_ms": waterfalls["b1"]["spans_ms"]["task_start"],
            "task_shrink_fraction": task_shrink,
            "n11_reference_received_span_ms": 73.986,
            "n11_reference_task_span_ms": 141.477,
        },
    }
    rollback_count = sum(
        int(row["rollback_rule_firings"])
        for rows in compact_runs.values()
        for row in rows
    ) + sum(
        int(row["rollback_rule_firings"]) for row in waterfall_runs.values()
    )
    close_failures = sum(
        int(row["close_failures"])
        for rows in compact_runs.values()
        for row in rows
    ) + sum(int(row["close_failures"]) for row in waterfall_runs.values())
    report = {
        "schema": 1,
        "round": "B1 awaitable SchedulerHandle RPC surface",
        "status": "complete-stopped-after-P1-P2-failure",
        "provenance": {
            "predictions_commit": "9b6901c1",
            "b1_commit": "ba9a78493fd3996e79f7b82b0ffd4447deee34e0",
            "baseline_source_commit": "de54822a",
            "baseline_engine_sha256": BASELINE_ENGINE_SHA,
            "b1_engine_sha256": B1_ENGINE_SHA,
            "guest3_wasm_sha256": GUEST3_SHA,
        },
        "fixed": {
            "driver": "cuda_native",
            "model": "Qwen/Qwen3-0.6B",
            "requests": 256,
            "warmup_requests": 2,
            "concurrency": 0,
            "output_tokens": 128,
            "engine_cap": 2,
            "guest_producer_credits": 3,
            "worker_threads": 16,
            "prewarm_width": 64,
        },
        "environment": {
            "compact": {
                "PIE_LEDGER_TIMING": "1",
                "PIE_KV_CACHE_ROOTS_MAX": "0",
                "PIE_FIRE_TIMING": "unset",
                "PIE_SCHED_MAX_IN_FLIGHT": "unset",
            },
            "waterfall": {
                "PIE_FIRE_TIMING": "1",
                "PIE_KV_CACHE_ROOTS_MAX": "0",
                "PIE_LEDGER_TIMING": "unset",
                "PIE_SCHED_MAX_IN_FLIGHT": "unset",
            },
        },
        "interleaved_order": [
            "baseline-r1",
            "b1-r1",
            "baseline-r2",
            "b1-r2",
            "baseline-r3",
            "b1-r3",
        ],
        "compact_runs": compact_runs,
        "compact_medians": medians,
        "waterfall_runs": waterfall_runs,
        "waterfalls": waterfalls,
        "queue_evidence": queues,
        "verdicts": verdicts,
        "rollback_rule_firing_count": rollback_count,
        "close_failure_count": close_failures,
        "blocking_recv_exceptions": [],
        "grep_proof": {
            "scheduler_handle_rx_recv_count": 0,
            "remaining_worker_blocking_receives": [
                {
                    "site": "DriverLane::shutdown response_rx.recv",
                    "justification": "Out-of-scope lane shutdown handshake after lane_inflight reaches zero.",
                },
                {
                    "site": "spawn_preparation_worker rx.recv",
                    "justification": "Dedicated synchronous preparation thread job queue, not a Tokio caller.",
                },
                {
                    "site": "BatchScheduler::run rx.recv/recv_timeout",
                    "justification": "Out-of-scope scheduler inbox on the plain scheduler thread.",
                },
                {
                    "site": "tests::pump_lane_reply recv_timeout",
                    "justification": "cfg(test) driver-lane synchronization helper.",
                },
            ],
        },
        "artifacts": {
            "predictions": "profiling-artifacts/b1-scheduler-async/predictions.json",
            "smoke": "profiling-artifacts/b1-scheduler-async/smoke",
            "compact": "profiling-artifacts/b1-scheduler-async/arms/compact",
            "waterfall": "profiling-artifacts/b1-scheduler-async/arms/waterfall",
            "baseline_binary": "profiling-artifacts/b1-scheduler-async/binaries/baseline/_engine.cpython-312-x86_64-linux-gnu.so",
            "b1_binary": "profiling-artifacts/b1-scheduler-async/binaries/b1/_engine.cpython-312-x86_64-linux-gnu.so",
        },
        "stop_rule": "P1 and P2 failed; no iteration, tuning, or additional fix was attempted.",
    }
    (ARTIFACT_ROOT / "final-report.json").write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n"
    )


if __name__ == "__main__":
    main()
