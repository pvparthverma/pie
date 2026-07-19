#!/usr/bin/env python3
"""Analyze the N21 homogeneous stage-grouping ablation."""

from __future__ import annotations

import json
import math
import statistics
from pathlib import Path

from analyze_b3 import battery


ROOT = Path(__file__).resolve().parents[1]
ARTIFACT_ROOT = ROOT / "profiling-artifacts" / "n21-static-stage-ablation"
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


def wave_metrics(name: str) -> dict[str, float]:
    summary = json.loads((COMPACT / f"{name}.json").read_text())["summary"]
    epoch_us = int(summary["config"]["client timing epoch monotonic ns"]) / 1_000
    wall_s = float(summary["wall_s"])
    lower = epoch_us + wall_s * 0.30 * 1_000_000
    upper = epoch_us + wall_s * 0.70 * 1_000_000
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
    full = [wave for wave in waves if int(wave["batch_size"]) == 256]
    return {
        "wave_count": len(waves),
        "mean_width": statistics.fmean(
            float(wave["batch_size"]) for wave in waves
        ),
        "full_width_count": len(full),
        "driver_submit_us_p50": percentile(
            [float(wave["driver_submit_us"]) for wave in full], 0.50
        ),
        "native_inflight_us_p50": percentile(
            [float(wave["native_inflight_us"]) for wave in full], 0.50
        ),
    }


def main() -> None:
    runs = {
        name: battery(COMPACT / f"{name}.json", COMPACT / f"{name}.log")
        for name in ("G0-r1", "G1-r1")
    }
    waves = {name: wave_metrics(name) for name in runs}
    report = {
        "schema": 1,
        "date": "2026-07-19",
        "round": "N21 homogeneous PTIR stage grouping ablation",
        "status": "COMPLETED_STOPPED",
        "verdict": "REFUTED",
        "runs": runs,
        "wave_metrics": waves,
        "deltas": {
            "whole": runs["G1-r1"]["whole_tok_per_s"]
            / runs["G0-r1"]["whole_tok_per_s"]
            - 1.0,
            "steady": runs["G1-r1"]["steady_tok_per_s"]
            / runs["G0-r1"]["steady_tok_per_s"]
            - 1.0,
            "driver_submit": waves["G1-r1"]["driver_submit_us_p50"]
            / waves["G0-r1"]["driver_submit_us_p50"]
            - 1.0,
            "native_inflight": waves["G1-r1"]["native_inflight_us_p50"]
            / waves["G0-r1"]["native_inflight_us_p50"]
            - 1.0,
        },
        "conclusion": (
            "The grouping scan enforces per-wave slot-alias and ordering "
            "compatibility. Forcing all lanes into one group saves only 53 us "
            "of full-width submit time but creates missing/deferred waves. A "
            "valid cache must be keyed by exact binding/alias topology."
        ),
        "provenance": {
            "predictions_commit": "44404aab",
            "implementation_commit": "0e64a94b",
            "engine_sha256": (
                "68686b19d381a9df195226a6992023d5c9a4256ad488a438f"
                "76febc49283cfb3"
            ),
        },
    }
    (ARTIFACT_ROOT / "final-report.json").write_text(
        json.dumps(report, indent=2) + "\n"
    )
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
