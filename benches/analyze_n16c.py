#!/usr/bin/env python3
"""Analyze the N16c bounded preparation-pump diagnostic."""

from __future__ import annotations

import json
from pathlib import Path

from analyze_b3 import battery


ROOT = Path(__file__).resolve().parents[1]
ARTIFACT_ROOT = ROOT / "profiling-artifacts" / "n16c-prep-cap"
COMPACT = ARTIFACT_ROOT / "arms" / "compact"
RUNS = ("unlimited-r1", "cap32-r1", "cap8-r1", "cap1-r1")


def main() -> None:
    runs = {
        name: battery(COMPACT / f"{name}.json", COMPACT / f"{name}.log")
        for name in RUNS
    }
    baseline = runs["unlimited-r1"]
    deltas = {
        name: {
            "whole_vs_unlimited": row["whole_tok_per_s"]
            / baseline["whole_tok_per_s"]
            - 1.0,
            "steady_vs_unlimited": row["steady_tok_per_s"]
            / baseline["steady_tok_per_s"]
            - 1.0,
            "missing_vs_unlimited": row["missing_per_wave"]
            / baseline["missing_per_wave"]
            - 1.0,
            "deferred_vs_unlimited": row["deferred_per_wave"]
            / baseline["deferred_per_wave"]
            - 1.0,
        }
        for name, row in runs.items()
        if name != "unlimited-r1"
    }
    report = {
        "schema": 1,
        "date": "2026-07-19",
        "round": "N16c bounded preparation pumping",
        "status": "COMPLETED_ONE_SHOT",
        "verdict": "PARTIAL",
        "verdict_basis": (
            "cap32 raised steady by at least 8% but reduced missing by "
            "47.14%, narrowly missing the preregistered 50% requirement."
        ),
        "runs": runs,
        "deltas": deltas,
        "conditional_repeat_triggered": False,
        "interpretation": (
            "Moderate preparation backpressure is a material contributor, "
            "but tighter caps regress missing and/or whole throughput."
        ),
        "provenance": {
            "predictions_commit": "84a11a6b",
            "instrument_commit": "c49c3153",
            "diagnostic_engine_sha256": (
                "26dadfdba4592cb35758d735711de122f0b36ca3a8c6429c"
                "828f007cbff93546"
            ),
        },
        "artifacts": {
            "predictions": (
                "profiling-artifacts/n16c-prep-cap/predictions.json"
            ),
            "runs": "profiling-artifacts/n16c-prep-cap/arms/compact",
            "binary": "profiling-artifacts/n16c-prep-cap/binaries/diag",
        },
    }
    output = ARTIFACT_ROOT / "final-report.json"
    output.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
