#!/usr/bin/env python3
"""Analyze the N19 cumulative KvStore ablation ladder."""

from __future__ import annotations

import json
import statistics
from pathlib import Path

from analyze_b3 import battery


ROOT = Path(__file__).resolve().parents[1]
ARTIFACT_ROOT = ROOT / "profiling-artifacts" / "n19-kv-ablation"
COMPACT = ARTIFACT_ROOT / "arms" / "compact"
METRICS = (
    "whole_tok_per_s",
    "steady_tok_per_s",
    "missing_per_wave",
    "deferred_per_wave",
    "demotions",
    "device_first_full_ms",
)


def wave_metrics(
    name: str, artifact_dir: Path = COMPACT
) -> dict[str, float]:
    payload = json.loads((artifact_dir / f"{name}.json").read_text())
    summary = payload["summary"]
    epoch_us = int(summary["config"]["client timing epoch monotonic ns"]) / 1_000
    wall_s = float(summary["wall_s"])
    n5_start = epoch_us + wall_s * 0.30 * 1_000_000
    n5_end = epoch_us + wall_s * 0.70 * 1_000_000
    waves = []
    for line in (artifact_dir / f"{name}.log").read_text().splitlines():
        if "[pie-fire-timing] " not in line:
            continue
        row = json.loads(line.split("[pie-fire-timing] ", 1)[1])
        if (
            row.get("event") == "scheduler_wave"
            and n5_start <= float(row["dispatch_started_us"]) < n5_end
        ):
            waves.append(row)
    waves.sort(key=lambda wave: float(wave["dispatch_started_us"]))
    periods = [
        float(right["dispatch_started_us"]) - float(left["dispatch_started_us"])
        for left, right in zip(waves, waves[1:], strict=False)
    ]
    full = [wave for wave in waves if int(wave["batch_size"]) == 256]
    return {
        "wave_count": len(waves),
        "mean_width": statistics.fmean(
            float(wave["batch_size"]) for wave in waves
        ),
        "full_width_share": len(full) / len(waves),
        "period_us_mean": statistics.fmean(periods),
        "full_driver_submit_us_mean": statistics.fmean(
            float(wave["driver_submit_us"]) for wave in full
        ),
        "full_native_inflight_us_mean": statistics.fmean(
            float(wave["native_inflight_us"]) for wave in full
        ),
    }


def main() -> None:
    runs = {
        level: [
            battery(
                COMPACT / f"L{level}-r{index}.json",
                COMPACT / f"L{level}-r{index}.log",
            )
            for index in range(1, 4)
        ]
        for level in range(3)
    }
    medians = {
        level: {
            metric: statistics.median(run[metric] for run in level_runs)
            for metric in METRICS
        }
        for level, level_runs in runs.items()
    }
    wave_runs = {
        level: [
            wave_metrics(f"L{level}-r{index}") for index in range(1, 4)
        ]
        for level in range(3)
    }
    wave_medians = {
        level: {
            metric: statistics.median(run[metric] for run in level_runs)
            for metric in level_runs[0]
        }
        for level, level_runs in wave_runs.items()
    }
    increments = {}
    for level in (1, 2):
        before = medians[level - 1]
        after = medians[level]
        increments[f"L{level}-L{level - 1}"] = {
            "whole": after["whole_tok_per_s"] / before["whole_tok_per_s"] - 1.0,
            "steady": after["steady_tok_per_s"]
            / before["steady_tok_per_s"]
            - 1.0,
            "missing": (
                after["missing_per_wave"] / before["missing_per_wave"] - 1.0
                if before["missing_per_wave"]
                else None
            ),
            "deferred": (
                after["deferred_per_wave"] / before["deferred_per_wave"] - 1.0
                if before["deferred_per_wave"]
                else None
            ),
        }
    cumulative_l2 = {
        "whole": medians[2]["whole_tok_per_s"]
        / medians[0]["whole_tok_per_s"]
        - 1.0,
        "steady": medians[2]["steady_tok_per_s"]
        / medians[0]["steady_tok_per_s"]
        - 1.0,
        "missing": -1.0,
        "deferred": medians[2]["deferred_per_wave"]
        / medians[0]["deferred_per_wave"]
        - 1.0,
    }
    level3 = battery(COMPACT / "L3-r1.json", COMPACT / "L3-r1.log")
    level3_wave = wave_metrics("L3-r1")
    refined_dir = ARTIFACT_ROOT / "arms" / "refined"
    refined_runs = {
        level: [
            battery(
                refined_dir / f"R{level}-r{index}.json",
                refined_dir / f"R{level}-r{index}.log",
            )
            for index in range(1, 4)
        ]
        for level in range(4)
    }
    refined_medians = {
        level: {
            metric: statistics.median(run[metric] for run in level_runs)
            for metric in METRICS
        }
        for level, level_runs in refined_runs.items()
    }
    refined_wave_runs = {
        level: [
            wave_metrics(f"R{level}-r{index}", refined_dir)
            for index in range(1, 4)
        ]
        for level in range(4)
    }
    refined_wave_medians = {
        level: {
            metric: statistics.median(run[metric] for run in level_runs)
            for metric in level_runs[0]
        }
        for level, level_runs in refined_wave_runs.items()
    }
    refined_increments = {}
    for level in range(1, 4):
        before = refined_medians[level - 1]
        after = refined_medians[level]
        refined_increments[f"R{level}-R{level - 1}"] = {
            "whole": after["whole_tok_per_s"] / before["whole_tok_per_s"] - 1.0,
            "steady": after["steady_tok_per_s"]
            / before["steady_tok_per_s"]
            - 1.0,
            "missing": (
                after["missing_per_wave"] / before["missing_per_wave"] - 1.0
                if before["missing_per_wave"]
                else None
            ),
            "deferred": (
                after["deferred_per_wave"] / before["deferred_per_wave"] - 1.0
                if before["deferred_per_wave"]
                else None
            ),
        }
    report = {
        "schema": 1,
        "date": "2026-07-19",
        "round": "N19 cumulative KvStore ablation",
        "status": "COMPLETED",
        "runs": runs,
        "medians": medians,
        "wave_runs": wave_runs,
        "wave_medians": wave_medians,
        "incremental_deltas": increments,
        "L2_vs_L0": cumulative_l2,
        "L3_context": {
            "battery": level3,
            "wave_metrics": level3_wave,
            "vs_L2_r1": {
                "whole": level3["whole_tok_per_s"]
                / runs[2][0]["whole_tok_per_s"]
                - 1.0,
                "steady": level3["steady_tok_per_s"]
                / runs[2][0]["steady_tok_per_s"]
                - 1.0,
            },
            "gpu_contaminated": True,
        },
        "refined": {
            "runs": refined_runs,
            "medians": refined_medians,
            "wave_runs": refined_wave_runs,
            "wave_medians": refined_wave_medians,
            "incremental_deltas": refined_increments,
            "verdict": (
                "COMMIT_BOOKKEEPING_GLOBAL_COLLECTION_DOMINANT; "
                "DEFERRED_EXECUTOR_SMALL"
            ),
        },
        "verdicts": {
            "L1_commit_metadata": (
                "SMALL"
                if increments["L1-L0"]["steady"] < 0.03
                else "MATERIAL"
            ),
            "L2_deferred_finalize": (
                "SUPPORTED"
                if medians[2]["missing_per_wave"] == 0
                and medians[2]["whole_tok_per_s"]
                > medians[1]["whole_tok_per_s"]
                else "REFUTED"
            ),
            "L3_total_path": "UPPER_BOUND_GPU_CONTAMINATED",
        },
        "provenance": {
            "predictions_commit": "3828329f",
            "implementation_commit": "5e05fc0b",
            "repeat_predictions_commit": "b3a4e8f4",
            "engine_sha256": (
                "4dcb70197741b0314dc3d3ef40f48eb93b5709a955cc7b150"
                "1ebb868b2564d14"
            ),
            "refined_predictions_commit": "3f31d64c",
            "refined_implementation_commit": "95256ce6",
            "refined_repeat_commit": "753d8908",
        },
        "artifacts": {
            "runs": "profiling-artifacts/n19-kv-ablation/arms/compact",
            "binary": "profiling-artifacts/n19-kv-ablation/binaries/diag",
        },
    }
    (ARTIFACT_ROOT / "final-report.json").write_text(
        json.dumps(report, indent=2) + "\n"
    )
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
