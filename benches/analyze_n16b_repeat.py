#!/usr/bin/env python3
"""Analyze the operator-overridden N16b wake-jitter repeats."""

from __future__ import annotations

import json
from pathlib import Path
from statistics import median

from analyze_b3 import battery


ROOT = Path(__file__).resolve().parents[1]
ARTIFACT_ROOT = ROOT / "profiling-artifacts" / "n16b-wake-jitter"
COMPACT = ARTIFACT_ROOT / "arms" / "compact"
GROUPS = {
    "J0": ("J0-r1", "J0-r2", "J0-r3"),
    "J500": ("J500-r1", "J500-r2", "J500-r3"),
    "J1500": ("J1500-r1", "J1500-r2", "J1500-r3"),
    "A": ("A-r1", "A-r2"),
}
METRICS = (
    "whole_tok_per_s",
    "steady_tok_per_s",
    "missing_per_wave",
    "deferred_per_wave",
    "demotions",
    "device_first_full_ms",
)


def main() -> None:
    runs = {
        name: battery(COMPACT / f"{name}.json", COMPACT / f"{name}.log")
        for names in GROUPS.values()
        for name in names
    }
    medians = {
        group: {
            metric: median(runs[name][metric] for name in names)
            for metric in METRICS
        }
        for group, names in GROUPS.items()
    }
    j0 = medians["J0"]
    deltas = {
        group: {
            "whole_vs_J0": medians[group]["whole_tok_per_s"]
            / j0["whole_tok_per_s"]
            - 1.0,
            "steady_vs_J0": medians[group]["steady_tok_per_s"]
            / j0["steady_tok_per_s"]
            - 1.0,
            "missing_vs_J0": medians[group]["missing_per_wave"]
            / j0["missing_per_wave"]
            - 1.0,
        }
        for group in ("J500", "J1500")
    }
    best = medians["J1500"]
    control = medians["A"]
    report = {
        "schema": 2,
        "round": "N16b wake-jitter repeats",
        "date": "2026-07-19",
        "status": "COMPLETED_OPERATOR_OVERRIDE",
        "strict_status": "NON_EQUIVALENT_OUTPUTS",
        "verdict": "PARTIAL_CONDITIONAL",
        "verdict_basis": (
            "J1500 median steady improved between 3% and 8%; missing did not "
            "halve. Output divergence makes this conditional, not same-operation "
            "causal evidence."
        ),
        "runs": runs,
        "groups": GROUPS,
        "medians": medians,
        "deltas": deltas,
        "best_J_vs_A": {
            "best_J": 1500,
            "whole_delta": best["whole_tok_per_s"]
            / control["whole_tok_per_s"]
            - 1.0,
            "steady_delta": best["steady_tok_per_s"]
            / control["steady_tok_per_s"]
            - 1.0,
        },
        "bit_identity": {
            name: runs[name]["output_sha256_prefix"] for name in runs
        },
        "provenance": {
            "original_predictions_commit": "7a5d993d",
            "repeat_predictions_commit": "197c08af",
            "operator_override_commit": "dcacc946",
            "instrument_commit": "3828ab5b",
            "instrument_removal_commit": "243b1293",
            "instrumented_engine_sha256": (
                "2cabd7536406592c50c3f77de356d192f85ff92ec7c853677"
                "581d4e4b0490071"
            ),
            "baseline_engine_sha256": (
                "8db6b8ebbf566369626374665c6b87f46eba770a0768b582c"
                "152ee3aeac31ae3"
            ),
        },
        "artifacts": {
            "override": (
                "profiling-artifacts/n16b-wake-jitter/repeat-override.json"
            ),
            "runs": "profiling-artifacts/n16b-wake-jitter/arms/compact",
        },
    }
    (ARTIFACT_ROOT / "repeat-report.json").write_text(
        json.dumps(report, indent=2) + "\n"
    )
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
