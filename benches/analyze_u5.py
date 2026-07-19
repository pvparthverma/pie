#!/usr/bin/env python3
"""Analyze the intentionally unsound U5 visible-bound experiment."""

from __future__ import annotations

import json
from pathlib import Path

from analyze_b3 import battery, median_rows


ROOT = Path(__file__).resolve().parents[1]
ARTIFACT_ROOT = ROOT / "profiling-artifacts" / "u5-unsound-visible-bound"
COMPACT = ARTIFACT_ROOT / "arms" / "compact"


def main() -> None:
    runs = {}
    medians = {}
    for arm in ("A", "U5"):
        rows = []
        for repetition in (1, 2, 3):
            name = f"{arm}-r{repetition}"
            rows.append(
                {
                    "name": name,
                    **battery(
                        COMPACT / f"{name}.json",
                        COMPACT / f"{name}.log",
                    ),
                }
            )
        runs[arm] = rows
        medians[arm] = median_rows(rows)
    a = medians["A"]
    u5 = medians["U5"]
    p1 = u5["whole_tok_per_s"] >= a["whole_tok_per_s"]
    p2 = u5["steady_tok_per_s"] >= a["steady_tok_per_s"] * 0.97
    p3 = all(
        row["device_first_full_ms"] is not None
        and row["device_first_full_ms"] <= 220
        for row in runs["U5"]
    )
    p4_missing = u5["missing_per_wave"] <= a["missing_per_wave"] + 0.5
    p4_deferred = u5["deferred_per_wave"] <= a["deferred_per_wave"] + 2.0
    report = {
        "schema": 1,
        "round": "U5 ordering-free exact visible-bound performance experiment",
        "soundness": "intentionally unsound; performance evidence only",
        "runs": runs,
        "medians": medians,
        "verdicts": {
            "P1": {
                "passed": p1,
                "delta_fraction": u5["whole_tok_per_s"] / a["whole_tok_per_s"]
                - 1.0,
            },
            "P2": {
                "passed": p2,
                "delta_fraction": u5["steady_tok_per_s"]
                / a["steady_tok_per_s"]
                - 1.0,
            },
            "P3": {
                "passed": p3,
                "first_full_ms": [
                    row["device_first_full_ms"] for row in runs["U5"]
                ],
            },
            "P4": {
                "passed": p4_missing and p4_deferred,
                "missing_passed": p4_missing,
                "deferred_passed": p4_deferred,
            },
        },
        "historical_b4_context": {
            "C4_whole_tok_per_s": 27_347.920731626444,
            "C4_steady_tok_per_s": 34_482.71970807198,
            "U5_vs_C4_whole_delta_fraction": u5["whole_tok_per_s"]
            / 27_347.920731626444
            - 1.0,
            "U5_vs_C4_steady_delta_fraction": u5["steady_tok_per_s"]
            / 34_482.71970807198
            - 1.0,
            "status": "context only; not interleaved",
        },
        "integrity": {
            "all_completed": all(
                row["completed"] == 256 and row["failed"] == 0
                for arm_rows in runs.values()
                for row in arm_rows
            ),
            "all_output_identical": all(
                row["output_sha256_prefix"] == "66fdcecbbed100f1"
                for arm_rows in runs.values()
                for row in arm_rows
            ),
            "zero_rollbacks": all(
                row["rollback_rule_firings"] == 0
                for arm_rows in runs.values()
                for row in arm_rows
            ),
        },
        "conclusion": (
            "Removing the last known submit-path global mutex does not recover "
            "baseline whole or steady throughput; the residual is not explained "
            "by the serial-lock convoy account."
        ),
        "provenance": {
            "predictions_commit": "3a0106fd",
            "implementation_commit": "0e2cc129",
            "baseline_engine_sha256": "8db6b8ebbf566369626374665c6b87f46eba770a0768b582c152ee3aeac31ae3",
            "U5_engine_sha256": "32316e186bf466e834a260d722039aa8a6bdb7e90683cfc5015fda124fa72e2e",
            "guest3_wasm_sha256": "f5a7f4f6ee657eb7c7df2e26d3a2c4eae5a6c6a9feebd630684dee2fc4231732",
        },
        "artifacts": {
            "predictions": "profiling-artifacts/u5-unsound-visible-bound/predictions.json",
            "matrix": "profiling-artifacts/u5-unsound-visible-bound/arms/compact",
            "smoke": "profiling-artifacts/u5-unsound-visible-bound/smoke",
            "binary": "profiling-artifacts/u5-unsound-visible-bound/binaries/U5",
        },
    }
    (ARTIFACT_ROOT / "final-report.json").write_text(
        json.dumps(report, indent=2) + "\n"
    )
    print(json.dumps(report["verdicts"], indent=2))
    print(json.dumps(report["historical_b4_context"], indent=2))


if __name__ == "__main__":
    main()
