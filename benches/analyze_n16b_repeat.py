#!/usr/bin/env python3
"""Analyze the operator-overridden N16b wake-jitter repeats."""

from __future__ import annotations

import json
import random
from collections import Counter
from pathlib import Path
from statistics import mean, median, quantiles, stdev

from analyze_b3 import battery


ROOT = Path(__file__).resolve().parents[1]
ARTIFACT_ROOT = ROOT / "profiling-artifacts" / "n16b-wake-jitter"
COMPACT = ARTIFACT_ROOT / "arms" / "compact"
GROUPS = {
    group: tuple(f"{group}-r{i}" for i in range(1, 11))
    for group in ("J0", "J500", "J1500", "A")
}
METRICS = (
    "whole_tok_per_s",
    "steady_tok_per_s",
    "missing_per_wave",
    "deferred_per_wave",
    "demotions",
    "device_first_full_ms",
)


def summarize(values: list[float]) -> dict[str, float]:
    quartiles = quantiles(values, n=4, method="inclusive")
    return {
        "median": median(values),
        "mean": mean(values),
        "sample_stdev": stdev(values),
        "q1": quartiles[0],
        "q3": quartiles[2],
    }


def bootstrap_median_delta(
    baseline: list[float], candidate: list[float], *, seed: int
) -> dict[str, float]:
    rng = random.Random(seed)
    deltas = []
    for _ in range(100_000):
        baseline_sample = rng.choices(baseline, k=len(baseline))
        candidate_sample = rng.choices(candidate, k=len(candidate))
        deltas.append(
            median(candidate_sample) / median(baseline_sample) - 1.0
        )
    deltas.sort()
    return {
        "lower_95": deltas[2_499],
        "upper_95": deltas[97_499],
    }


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
    distributions = {
        group: {
            metric: summarize([runs[name][metric] for name in names])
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
    bootstrap_intervals = {
        group: {
            metric: bootstrap_median_delta(
                [runs[name][metric] for name in GROUPS["J0"]],
                [runs[name][metric] for name in GROUPS[group]],
                seed=0x16B + group_index * 10 + metric_index,
            )
            for metric_index, metric in enumerate(
                ("steady_tok_per_s", "missing_per_wave")
            )
        }
        for group_index, group in enumerate(("J500", "J1500"))
    }
    best = medians["J1500"]
    control = medians["A"]
    report = {
        "schema": 3,
        "round": "N16b wake-jitter repeats",
        "date": "2026-07-19",
        "status": "N10_COMPLETED_OPERATOR_OVERRIDE",
        "strict_status": "NON_EQUIVALENT_OUTPUTS",
        "verdict": "PARTIAL_CONDITIONAL",
        "verdict_basis": (
            "At n=10, J1500 median steady improved between 3% and 8%; "
            "missing did not halve. Output divergence makes this conditional, "
            "not same-operation causal evidence."
        ),
        "runs": runs,
        "groups": GROUPS,
        "medians": medians,
        "distributions": distributions,
        "deltas": deltas,
        "bootstrap_median_delta_intervals": bootstrap_intervals,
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
        "output_sha_distribution": {
            group: dict(
                Counter(
                    runs[name]["output_sha256_prefix"] for name in names
                )
            )
            for group, names in GROUPS.items()
        },
        "provenance": {
            "original_predictions_commit": "7a5d993d",
            "repeat_predictions_commit": "197c08af",
            "operator_override_commit": "dcacc946",
            "n10_predictions_commit": "61258e60",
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
            "n10_predictions": (
                "profiling-artifacts/n16b-wake-jitter/n10-predictions.json"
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
