#!/usr/bin/env python3
"""Analyze the stopped N16b wake-jitter causality round."""

from __future__ import annotations

import json
from pathlib import Path

from analyze_b3 import battery


ROOT = Path(__file__).resolve().parents[1]
ARTIFACT_ROOT = ROOT / "profiling-artifacts" / "n16b-wake-jitter"
COMPACT = ARTIFACT_ROOT / "arms" / "compact"
B4_MEDIAN = 27_347.920731626444


def main() -> None:
    names = ("J0-dormancy", "J0-r1", "J500-r1", "J1500-r1", "J3000-r1")
    runs = {
        name: battery(COMPACT / f"{name}.json", COMPACT / f"{name}.log")
        for name in names
    }
    j0 = runs["J0-r1"]
    partial = {}
    for name in ("J500-r1", "J1500-r1", "J3000-r1"):
        row = runs[name]
        partial[name] = {
            "steady_delta_vs_J0": row["steady_tok_per_s"] / j0["steady_tok_per_s"]
            - 1.0,
            "missing_delta_vs_J0": row["missing_per_wave"] / j0["missing_per_wave"]
            - 1.0,
        }
    report = {
        "schema": 1,
        "round": "N16b wake-jitter causality",
        "status": "VOID_STOPPED",
        "reason": (
            "J=3000 changed the first-output SHA from 66fdcecbbed100f1 "
            "to 0839ba59cffdd058."
        ),
        "dormancy": {
            "whole_tok_per_s": runs["J0-dormancy"]["whole_tok_per_s"],
            "B4_matrix_median_tok_per_s": B4_MEDIAN,
            "delta_fraction": runs["J0-dormancy"]["whole_tok_per_s"] / B4_MEDIAN
            - 1.0,
            "passed": abs(
                runs["J0-dormancy"]["whole_tok_per_s"] / B4_MEDIAN - 1.0
            )
            <= 0.015,
        },
        "runs": runs,
        "partial_deltas": partial,
        "preregistered_reading": {
            "verdict": "NONE_ROUND_VOID",
            "note": (
                "J500 and J1500 are suggestive single runs, but n=2 was not "
                "completed and the token gate voided the round."
            ),
        },
        "bit_identity": {
            name: runs[name]["output_sha256_prefix"] for name in names
        },
        "provenance": {
            "predictions_commit": "7a5d993d",
            "instrument_commit": "3828ab5b",
            "instrument_removal_commit": "243b1293",
            "baseline_engine_sha256": "8db6b8ebbf566369626374665c6b87f46eba770a0768b582c152ee3aeac31ae3",
            "instrumented_engine_sha256": "2cabd7536406592c50c3f77de356d192f85ff92ec7c853677581d4e4b0490071",
            "guest3_wasm_sha256": "f5a7f4f6ee657eb7c7df2e26d3a2c4eae5a6c6a9feebd630684dee2fc4231732",
        },
        "artifacts": {
            "predictions": "profiling-artifacts/n16b-wake-jitter/predictions.json",
            "partial_runs": "profiling-artifacts/n16b-wake-jitter/arms/compact",
            "binary": "profiling-artifacts/n16b-wake-jitter/binaries/instrumented",
        },
    }
    (ARTIFACT_ROOT / "final-report.json").write_text(
        json.dumps(report, indent=2) + "\n"
    )
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
