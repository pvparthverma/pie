#!/usr/bin/env python3
"""Analyze B2 assembly-aware quorum artifacts."""

from __future__ import annotations

import json
import math
import re
import statistics
from pathlib import Path
from typing import Any

from analyze_n11 import engine_waterfall, first_fire, records
from analyze_n12 import n5_battery


ROOT = Path(__file__).resolve().parents[1]
ARTIFACT_ROOT = ROOT / "profiling-artifacts" / "b2-assembly-quorum"
COMPACT_ROOT = ARTIFACT_ROOT / "arms" / "compact"
WATERFALL_ROOT = ARTIFACT_ROOT / "arms" / "waterfall"

BASELINE_ENGINE_SHA = "8db6b8ebbf566369626374665c6b87f46eba770a0768b582c152ee3aeac31ae3"
B2_ENGINE_SHA = "c95e75d481a41d7502dbe10bcd81e78c2c9d9ca5ebaa748c7f4f9b1f845080dd"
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


def diagnostics(log: Path) -> dict[str, Any]:
    text = log.read_text()
    output = re.search(
        r"FIRST REQUEST OUTPUT \(sha256\[:16\]=([0-9a-f]+)\)",
        text,
    )
    return {
        "output_sha256_prefix": output.group(1) if output else None,
        "rollback_rule_firings": text.count("scheduler cancellation rollback"),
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
        **diagnostics(root / f"{name}.log"),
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
    result = {}
    for field in fields:
        values = [row[field] for row in rows if row[field] is not None]
        result[field] = statistics.median(values) if values else None
    return result


def queue_evidence(
    payload: dict[str, Any], all_records: list[dict[str, Any]]
) -> dict[str, Any]:
    process_ids = {
        str(row["process_id"])
        for row in payload["requests"]
        if isinstance(row.get("process_id"), str)
    }
    bindings = [
        row
        for row in all_records
        if row.get("event") == "forward_pass_bound"
        and str(row.get("process_id")) in process_ids
    ]
    fires = [first_fire(all_records, pid) for pid in process_ids]
    controls = [
        row
        for row in all_records
        if row.get("event") == "control_dispatched"
        and row.get("kind") == "register_channels_bind"
    ]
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
        "register_bind_controls": len(controls),
        "register_bind_occupancy_total_ms": sum(
            float(row["occupancy_us"]) for row in controls
        )
        / 1_000,
        "register_bind_start_span_ms": (
            max(float(row["started_us"]) for row in controls)
            - min(float(row["started_us"]) for row in controls)
        )
        / 1_000,
    }


def assembly_evidence(all_records: list[dict[str, Any]]) -> dict[str, Any]:
    binds = sorted(
        (
            row
            for row in all_records
            if row.get("within_measured_window")
            and row.get("event") == "control_dispatched"
            and row.get("kind") == "register_channels_bind"
        ),
        key=lambda row: float(row["started_us"]),
    )
    waves = sorted(
        (
            row
            for row in all_records
            if row.get("within_measured_window")
            and row.get("event") == "scheduler_wave"
        ),
        key=lambda row: float(row["dispatch_started_us"]),
    )
    occupancy = [float(row["occupancy_us"]) / 1_000 for row in binds]
    first_wave = float(waves[0]["dispatch_started_us"])
    return {
        "bind_count": len(binds),
        "binds_before_first_wave": sum(
            float(row["started_us"]) < first_wave for row in binds
        ),
        "waves_between_first_last_bind": sum(
            float(binds[0]["started_us"])
            < float(row["dispatch_started_us"])
            < float(binds[-1]["started_us"])
            for row in waves
        ),
        "occupancy_ms": distribution(occupancy),
        "occupancy_mean_ms": statistics.fmean(occupancy),
        "occupancy_excluding_max_mean_ms": statistics.fmean(
            sorted(occupancy)[:-1]
        ),
        "first_wave_batch": int(waves[0]["batch_size"]),
        "first_wave_ms_after_first_bind": (
            first_wave - float(binds[0]["started_us"])
        )
        / 1_000,
    }


def relative_delta(candidate: float, baseline: float) -> float:
    return candidate / baseline - 1.0


def main() -> None:
    compact_runs = {
        arm: [battery(COMPACT_ROOT, f"{arm}-r{rep}") for rep in (1, 2, 3)]
        for arm in ("baseline", "b2")
    }
    medians = {
        arm: median_rows(rows) for arm, rows in compact_runs.items()
    }
    baseline = medians["baseline"]
    b2 = medians["b2"]

    waterfall_runs = {
        arm: battery(WATERFALL_ROOT, f"{arm}-waterfall")
        for arm in ("baseline", "b2")
    }
    waterfalls = {}
    queues = {}
    assembly = {}
    for arm in ("baseline", "b2"):
        name = f"{arm}-waterfall"
        payload = json.loads((WATERFALL_ROOT / f"{name}.json").read_text())
        all_records = records(
            WATERFALL_ROOT / f"{name}.fire-timing.ndjson"
        )
        waterfalls[arm] = engine_waterfall(payload, all_records)
        queues[arm] = queue_evidence(payload, all_records)
        assembly[arm] = assembly_evidence(all_records)

    reached = [
        row["device_first_full_ms"] is not None
        for row in compact_runs["b2"]
    ]
    whole_delta = relative_delta(
        b2["whole_tok_per_s"], baseline["whole_tok_per_s"]
    )
    steady_delta = relative_delta(
        b2["steady_tok_per_s"], baseline["steady_tok_per_s"]
    )
    paired_missing_limit = baseline["missing_per_wave"] + 0.5
    paired_demotion_limit = baseline["demotions"] * 1.20
    received_span = waterfalls["b2"]["spans_ms"]["received"]
    task_span = waterfalls["b2"]["spans_ms"]["task_start"]
    dispatch_span = waterfalls["b2"]["spans_ms"]["dispatch"]
    occupancy_total = queues["b2"]["register_bind_occupancy_total_ms"]

    verdicts = {
        "P1": {
            "verdict": "FAIL",
            "baseline_median_tok_per_s": baseline["whole_tok_per_s"],
            "b2_median_tok_per_s": b2["whole_tok_per_s"],
            "delta_fraction": whole_delta,
            "required_b2_tok_per_s": baseline["whole_tok_per_s"] * 1.05,
        },
        "P2": {
            "verdict": "PASS",
            "b2_median_device_first_full_ms": b2[
                "device_first_full_ms"
            ],
            "reached_runs": sum(reached),
            "required_runs": len(reached),
            "stretch_passed": b2["device_first_full_ms"] <= 240.0,
        },
        "P3": {
            "verdict": "FLAG",
            "baseline_median_steady_tok_per_s": baseline["steady_tok_per_s"],
            "b2_median_steady_tok_per_s": b2["steady_tok_per_s"],
            "delta_fraction": steady_delta,
        },
        "P4": {
            "verdict": "FAIL",
            "baseline_median_missing_per_wave": baseline["missing_per_wave"],
            "b2_median_missing_per_wave": b2["missing_per_wave"],
            "paired_missing_limit": paired_missing_limit,
            "missing_passed": b2["missing_per_wave"] <= paired_missing_limit,
            "baseline_median_demotions": baseline["demotions"],
            "b2_median_demotions": b2["demotions"],
            "paired_demotion_limit": paired_demotion_limit,
            "paired_demotions_passed": b2["demotions"]
            <= paired_demotion_limit,
            "preregistered_absolute_demotion_limit": 190.8,
            "preregistered_absolute_demotions_passed": b2["demotions"]
            <= 190.8,
        },
        "P5": {
            "verdict": "FAIL",
            "gate_status": "conditional",
            "received_span_ms": received_span,
            "received_span_passed": received_span <= 20.0,
            "task_span_ms": task_span,
            "task_span_passed": task_span <= 20.0,
            "dispatch_span_ms": dispatch_span,
            "preregistered_dispatch_span_ms": 220.0,
            "dispatch_near_preregistered_expectation": False,
            "register_bind_occupancy_total_ms": occupancy_total,
            "preregistered_occupancy_total_ms": 209.0,
            "occupancy_near_preregistered_expectation": False,
            "driver_bind_us": queues["b2"]["driver_bind_us"],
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
        "round": "B2 assembly-aware quorum",
        "status": "complete-stopped-after-P1-failure",
        "provenance": {
            "predictions_commit": "64493c78",
            "b2_commit": "5a65430e",
            "b1_implementation_commit": "ba9a78493fd3996e79f7b82b0ffd4447deee34e0",
            "baseline_source_commit": "de54822a",
            "baseline_engine_sha256": BASELINE_ENGINE_SHA,
            "b2_engine_sha256": B2_ENGINE_SHA,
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
            "PIE_KV_CACHE_ROOTS_MAX": 0,
        },
        "interleaved_order": [
            "baseline-r1",
            "b2-r1",
            "baseline-r2",
            "b2-r2",
            "baseline-r3",
            "b2-r3",
        ],
        "compact_runs": compact_runs,
        "compact_medians": medians,
        "waterfall_runs": waterfall_runs,
        "waterfalls": waterfalls,
        "queue_evidence": queues,
        "assembly_window_evidence": assembly,
        "verification_debug_trace": {
            "path": "profiling-artifacts/b2-assembly-quorum/debug-trace",
            "measured_bind_count": 128,
            "binds_before_first_wave": 128,
            "waves_between_first_last_bind": 0,
            "occupancy_ms": {
                "p50": 0.1355,
                "p90": 0.1546,
                "p99": 0.48752,
                "max": 526.06,
            },
        },
        "verdicts": verdicts,
        "rollback_rule_firing_count": rollback_count,
        "close_failure_count": close_failures,
        "artifacts": {
            "predictions": "profiling-artifacts/b2-assembly-quorum/predictions.json",
            "smoke": "profiling-artifacts/b2-assembly-quorum/smoke",
            "debug_trace": "profiling-artifacts/b2-assembly-quorum/debug-trace",
            "compact": "profiling-artifacts/b2-assembly-quorum/arms/compact",
            "waterfall": "profiling-artifacts/b2-assembly-quorum/arms/waterfall",
            "baseline_binary": "profiling-artifacts/b2-assembly-quorum/binaries/baseline/_engine.cpython-312-x86_64-linux-gnu.so",
            "b2_binary": "profiling-artifacts/b2-assembly-quorum/binaries/b2/_engine.cpython-312-x86_64-linux-gnu.so",
        },
        "stop_rule": "P1 failed; no iteration, tuning, or additional fix was attempted.",
    }
    (ARTIFACT_ROOT / "final-report.json").write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n"
    )


if __name__ == "__main__":
    main()
