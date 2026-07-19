#!/usr/bin/env python3
"""Analyze the N16d preparation-epoch diagnostic."""

from __future__ import annotations

import json
import math
import statistics
from collections import Counter
from pathlib import Path

from analyze_b3 import battery


ROOT = Path(__file__).resolve().parents[1]
ARTIFACT_ROOT = ROOT / "profiling-artifacts" / "n16d-prep-epoch"
COMPACT = ARTIFACT_ROOT / "arms" / "compact"


def percentile(values: list[int], quantile: float) -> float:
    ordered = sorted(values)
    position = (len(ordered) - 1) * quantile
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return float(ordered[lower])
    weight = position - lower
    return ordered[lower] * (1.0 - weight) + ordered[upper] * weight


def main() -> None:
    runs = {
        name: battery(COMPACT / f"{name}.json", COMPACT / f"{name}.log")
        for name in ("default-r1", "epoch-r1")
    }
    epoch_sizes = []
    for line in (COMPACT / "epoch-r1.log").read_text().splitlines():
        if "[pie-fire-timing] " not in line:
            continue
        row = json.loads(line.split("[pie-fire-timing] ", 1)[1])
        if row.get("event") == "preparation_epoch":
            epoch_sizes.append(int(row["size"]))
    baseline = runs["default-r1"]
    epoch = runs["epoch-r1"]
    report = {
        "schema": 1,
        "date": "2026-07-19",
        "round": "N16d preparation-epoch double-buffer diagnostic",
        "status": "COMPLETED_STOPPED",
        "verdict": "REFUTED_PROXY",
        "verdict_basis": (
            "Scheduler-pass epochs reduced steady by 6.20% and created "
            "missing/deferred work. Their median size was only 3, so they did "
            "not approximate one prepared wave."
        ),
        "runs": runs,
        "deltas": {
            "whole": epoch["whole_tok_per_s"] / baseline["whole_tok_per_s"] - 1.0,
            "steady": epoch["steady_tok_per_s"]
            / baseline["steady_tok_per_s"]
            - 1.0,
            "deferred": epoch["deferred_per_wave"]
            / baseline["deferred_per_wave"]
            - 1.0,
        },
        "epoch_sizes": {
            "count": len(epoch_sizes),
            "total_preparations": sum(epoch_sizes),
            "min": min(epoch_sizes),
            "p50": percentile(epoch_sizes, 0.50),
            "p90": percentile(epoch_sizes, 0.90),
            "p99": percentile(epoch_sizes, 0.99),
            "max": max(epoch_sizes),
            "mean": statistics.fmean(epoch_sizes),
            "most_common": Counter(epoch_sizes).most_common(15),
        },
        "interpretation": (
            "Batching by scheduler dispatch pass is not wave double-buffering. "
            "It fragments the preparation stream into small publication "
            "epochs and delays credits without a complete ReadyWavePlan."
        ),
        "provenance": {
            "predictions_commit": "c2a10d28",
            "instrument_commit": "46c41ff5",
            "diagnostic_engine_sha256": (
                "0610ce87ca7481d2cb44028f35f946f2ad30594366787e3ba"
                "8f0415b1462cefd"
            ),
        },
        "artifacts": {
            "predictions": (
                "profiling-artifacts/n16d-prep-epoch/predictions.json"
            ),
            "runs": "profiling-artifacts/n16d-prep-epoch/arms/compact",
            "binary": "profiling-artifacts/n16d-prep-epoch/binaries/diag",
        },
    }
    (ARTIFACT_ROOT / "final-report.json").write_text(
        json.dumps(report, indent=2) + "\n"
    )
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
