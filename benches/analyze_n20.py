#!/usr/bin/env python3
"""Analyze N20 CUDA driver submit stages and ablations."""

from __future__ import annotations

import json
import math
import statistics
from pathlib import Path

from analyze_b3 import battery


ROOT = Path(__file__).resolve().parents[1]
ARTIFACT_ROOT = ROOT / "profiling-artifacts" / "n20-driver-submit-ablation"
PHASE0 = ARTIFACT_ROOT / "phase0"
COMPACT = ARTIFACT_ROOT / "arms" / "compact"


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
        "mean": statistics.fmean(values),
        "max": max(values),
    }


def n5_bounds(path: Path) -> tuple[float, float]:
    summary = json.loads(path.read_text())["summary"]
    epoch_us = int(summary["config"]["client timing epoch monotonic ns"]) / 1_000
    wall_s = float(summary["wall_s"])
    return (
        epoch_us + wall_s * 0.30 * 1_000_000,
        epoch_us + wall_s * 0.70 * 1_000_000,
    )


def compact_wave_metrics(name: str) -> dict[str, float]:
    lower, upper = n5_bounds(COMPACT / f"{name}.json")
    waves = []
    for line in (COMPACT / f"{name}.log").read_text().splitlines():
        if "[pie-fire-timing] " not in line:
            continue
        row = json.loads(line.split("[pie-fire-timing] ", 1)[1])
        if (
            row.get("event") == "scheduler_wave"
            and lower <= float(row["dispatch_started_us"]) < upper
        ):
            waves.append(row)
    waves.sort(key=lambda wave: float(wave["dispatch_started_us"]))
    full = [wave for wave in waves if int(wave["batch_size"]) == 256]
    periods = [
        float(right["dispatch_started_us"]) - float(left["dispatch_started_us"])
        for left, right in zip(waves, waves[1:], strict=False)
    ]
    return {
        "wave_count": len(waves),
        "mean_width": statistics.fmean(
            float(wave["batch_size"]) for wave in waves
        ),
        "full_width_share": len(full) / len(waves),
        "period_us": statistics.fmean(periods),
        "full_driver_submit_us": percentile(
            [float(wave["driver_submit_us"]) for wave in full], 0.50
        ),
        "full_native_inflight_us": percentile(
            [float(wave["native_inflight_us"]) for wave in full], 0.50
        ),
    }


def main() -> None:
    phase0_battery = battery(
        PHASE0 / "R2-full.json", PHASE0 / "R2-full.log"
    )
    phase0_rows = [
        json.loads(line)
        for line in (PHASE0 / "R2-full.fire-timing.ndjson").read_text().splitlines()
        if line
    ]
    lower, upper = n5_bounds(PHASE0 / "R2-full.json")
    full_wave_ids = {
        int(row["wave_id"])
        for row in phase0_rows
        if row.get("event") == "scheduler_wave"
        and lower <= float(row["dispatch_started_us"]) < upper
        and int(row["batch_size"]) == 256
    }
    submits = [
        row
        for row in phase0_rows
        if row.get("event") == "cuda_submit"
        and int(row["wave_id"]) in full_wave_ids
        and row.get("status") == "enqueued"
    ]
    stage_fields = (
        "host_total_us",
        "begin_us",
        "begin_prologue_us",
        "begin_pass_a_us",
        "begin_tickets_us",
        "begin_pass_c_us",
        "begin_pull_validate_us",
        "descriptor_resolve_us",
        "geometry_compose_us",
        "wire_finalize_us",
        "plan_us",
        "h2d_prepare_us",
        "forward_enqueue_us",
        "settlement_enqueue_us",
        "finish_epilogue_us",
        "finish_settle_lock_us",
        "finish_settle_prep_us",
        "finish_epilogue_assemble_us",
        "finish_epilogue_group_us",
        "finish_epilogue_execute_us",
    )
    stages = {
        field: distribution(
            [float(row[field]) for row in submits if field in row]
        )
        for field in stage_fields
    }
    stages["begin_generated_prologue_us"] = distribution(
        [
            float(row["begin_us"])
            - float(row["begin_prologue_us"])
            - float(row["begin_pass_a_us"])
            - float(row["begin_tickets_us"])
            - float(row["begin_pass_c_us"])
            - float(row["begin_pull_validate_us"])
            for row in submits
        ]
    )
    stages["teardown_unstamped_us"] = distribution(
        [
            float(row["host_total_us"])
            - sum(
                float(row[field])
                for field in (
                    "begin_us",
                    "descriptor_resolve_us",
                    "geometry_compose_us",
                    "wire_finalize_us",
                    "plan_us",
                    "h2d_prepare_us",
                    "forward_enqueue_us",
                    "settlement_enqueue_us",
                )
            )
            for row in submits
        ]
    )
    runs = {
        level: battery(
            COMPACT / f"D{level}-r1.json", COMPACT / f"D{level}-r1.log"
        )
        for level in range(3)
    }
    waves = {
        level: compact_wave_metrics(f"D{level}-r1") for level in range(3)
    }
    increments = {
        "D1-D0": {
            "driver_submit": waves[1]["full_driver_submit_us"]
            / waves[0]["full_driver_submit_us"]
            - 1.0,
            "whole": runs[1]["whole_tok_per_s"] / runs[0]["whole_tok_per_s"]
            - 1.0,
            "steady": runs[1]["steady_tok_per_s"]
            / runs[0]["steady_tok_per_s"]
            - 1.0,
        },
        "D2-D1": {
            "driver_submit": waves[2]["full_driver_submit_us"]
            / waves[1]["full_driver_submit_us"]
            - 1.0,
            "whole": runs[2]["whole_tok_per_s"] / runs[1]["whole_tok_per_s"]
            - 1.0,
            "steady": runs[2]["steady_tok_per_s"]
            / runs[1]["steady_tok_per_s"]
            - 1.0,
        },
    }
    report = {
        "schema": 1,
        "date": "2026-07-19",
        "round": "N20 CUDA driver submit ablation",
        "phase0": {
            "battery": phase0_battery,
            "whole_delta_vs_reference": phase0_battery["whole_tok_per_s"]
            / 29_761.835804967137
            - 1.0,
            "full_width_records": len(submits),
            "stages": stages,
        },
        "behavior": {
            "runs": runs,
            "wave_metrics": waves,
            "incremental_deltas": increments,
            "verdicts": {
                "validation": "DEAD_BELOW_3PCT",
                "device_layer_allocation": "REFUTED",
            },
        },
        "conclusion": (
            "Validation and the per-wave 4-byte CUDA allocation do not explain "
            "driver submit. The remaining dominant synchronous work is "
            "Dispatch::begin per-lane state construction and Dispatch::finish "
            "epilogue/settlement preparation."
        ),
        "provenance": {
            "predictions_commit": "f22d8414",
            "behavior_predictions_commit": "845d34cd",
            "implementation_commit": "e9a7e61f",
            "base_correction_commit": "1f3d5589",
            "engine_sha256": (
                "ecb5aa854d034e27953f2cc2ee5687d66f5a4a4568302bb8"
                "4374d37b668446f1"
            ),
        },
    }
    (ARTIFACT_ROOT / "final-report.json").write_text(
        json.dumps(report, indent=2) + "\n"
    )
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
