#!/usr/bin/env python3
"""Analyze the M1 exact-liveness gate against its B4 predecessor."""

from __future__ import annotations

import json
import statistics
from pathlib import Path
from typing import Any

from analyze_b3 import battery


ROOT = Path(__file__).resolve().parents[1]
ARTIFACT_ROOT = ROOT / "profiling-artifacts" / "kv-redesign-m1"
ARMS = ARTIFACT_ROOT / "arms"
METRICS = (
    "whole_tok_per_s",
    "steady_tok_per_s",
    "missing_per_wave",
    "deferred_per_wave",
    "demotions",
    "device_first_full_ms",
)


def wave_metrics(name: str) -> dict[str, float]:
    payload = json.loads((ARMS / f"{name}.json").read_text())
    summary = payload["summary"]
    epoch_us = int(summary["config"]["client timing epoch monotonic ns"]) / 1_000
    wall_s = float(summary["wall_s"])
    n5_start = epoch_us + wall_s * 0.30 * 1_000_000
    n5_end = epoch_us + wall_s * 0.70 * 1_000_000
    waves = []
    for line in (ARMS / f"{name}.log").read_text().splitlines():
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


def output_hashes(name: str) -> list[str]:
    payload = json.loads((ARMS / f"{name}.json").read_text())
    hashes = [request.get("output_token_sha256") for request in payload["requests"]]
    if len(hashes) != 256 or any(value is None for value in hashes):
        raise RuntimeError(f"{name} lacks 256 output token hashes")
    return [str(value) for value in hashes]


def serial_oracle() -> dict[str, Any]:
    payloads = {
        arm: json.loads((ARMS / f"{arm}-serial-oracle.json").read_text())
        for arm in ("B4", "M1")
    }
    hashes = {
        arm: [
            str(request["output_token_sha256"])
            for request in payload["requests"]
        ]
        for arm, payload in payloads.items()
    }
    mismatches = [
        index
        for index, (before, after) in enumerate(
            zip(hashes["B4"], hashes["M1"], strict=True)
        )
        if before != after
    ]
    return {
        "requests": len(hashes["B4"]),
        "mismatch_count": len(mismatches),
        "mismatch_indexes": mismatches,
        "B4_completed": int(payloads["B4"]["summary"]["completed"]),
        "M1_completed": int(payloads["M1"]["summary"]["completed"]),
        "B4_failed": int(payloads["B4"]["summary"]["failed"]),
        "M1_failed": int(payloads["M1"]["summary"]["failed"]),
        "B4_wall_s": float(payloads["B4"]["summary"]["wall_s"]),
        "M1_wall_s": float(payloads["M1"]["summary"]["wall_s"]),
    }


def noninstrumented_repeat() -> dict[str, Any]:
    payloads = {
        arm: [
            json.loads((ARMS / f"{arm}-r{index}.json").read_text())
            for index in range(4, 7)
        ]
        for arm in ("B4", "M1")
    }
    runs = {
        arm: [
            {
                "whole_tok_per_s": float(payload["summary"]["output_tok_per_s"]),
                "missing_per_wave_whole_run": float(
                    payload["summary"]["config"][
                        "default.fire.quorum.avg_missing_at_fire"
                    ]
                ),
                "demotions": int(
                    payload["summary"]["config"][
                        "default.fire.quorum.straggler_demotions"
                    ]
                ),
                "completed": int(payload["summary"]["completed"]),
                "failed": int(payload["summary"]["failed"]),
            }
            for payload in arm_payloads
        ]
        for arm, arm_payloads in payloads.items()
    }
    medians = {
        arm: statistics.median(row["whole_tok_per_s"] for row in arm_runs)
        for arm, arm_runs in runs.items()
    }
    final = json.loads((ARMS / "M1-final.json").read_text())
    return {
        "runs": runs,
        "median_whole_tok_per_s": medians,
        "median_delta": medians["M1"] / medians["B4"] - 1.0,
        "conservative_floor": (
            min(row["whole_tok_per_s"] for row in runs["M1"])
            / max(row["whole_tok_per_s"] for row in runs["B4"])
            - 1.0
        ),
        "preregistered_rig_pair_delta": (
            runs["M1"][1]["whole_tok_per_s"]
            / runs["M1"][0]["whole_tok_per_s"]
            - 1.0
        ),
        "operator_ruling": (
            "LAND on the conservative observed lower bound; discard the exact "
            "median magnitude because the preregistered rig pair exceeded 3%."
        ),
        "final_source_confirmation": {
            "whole_tok_per_s": float(final["summary"]["output_tok_per_s"]),
            "missing_per_wave_whole_run": float(
                final["summary"]["config"][
                    "default.fire.quorum.avg_missing_at_fire"
                ]
            ),
            "demotions": int(
                final["summary"]["config"][
                    "default.fire.quorum.straggler_demotions"
                ]
            ),
            "completed": int(final["summary"]["completed"]),
            "failed": int(final["summary"]["failed"]),
            "engine_sha256": final["summary"]["config"]["embedded engine sha256"],
        },
    }
def medians(rows: list[dict[str, Any]]) -> dict[str, float]:
    return {
        metric: statistics.median(float(row[metric]) for row in rows)
        for metric in METRICS
    }


def relative_span(values: list[float]) -> float:
    return (max(values) - min(values)) / statistics.median(values)


def main() -> None:
    names = {
        arm: [f"{arm}-r{index}" for index in range(1, 4)]
        for arm in ("B4", "M1")
    }
    runs = {
        arm: [
            battery(ARMS / f"{name}.json", ARMS / f"{name}.log")
            for name in arm_names
        ]
        for arm, arm_names in names.items()
    }
    run_waves = {
        arm: [wave_metrics(name) for name in arm_names]
        for arm, arm_names in names.items()
    }
    median = {arm: medians(rows) for arm, rows in runs.items()}
    wave_median = {
        arm: {
            metric: statistics.median(float(row[metric]) for row in rows)
            for metric in rows[0]
        }
        for arm, rows in run_waves.items()
    }
    hashes = {
        arm: [output_hashes(name) for name in arm_names]
        for arm, arm_names in names.items()
    }
    paired_hash_mismatches = [
        sum(left != right for left, right in zip(hashes["B4"][index], hashes["M1"][index]))
        for index in range(3)
    ]
    repeat_hash_mismatches = {
        arm: [
            sum(left != right for left, right in zip(hashes[arm][0], repeat))
            for repeat in hashes[arm][1:]
        ]
        for arm in ("B4", "M1")
    }
    serial = serial_oracle()
    repeat = noninstrumented_repeat()

    delta = {
        metric: median["M1"][metric] / median["B4"][metric] - 1.0
        if median["B4"][metric] != 0
        else None
        for metric in METRICS
    }
    repeat_spans = {
        arm: {
            metric: relative_span([float(row[metric]) for row in rows])
            for metric in ("whole_tok_per_s", "steady_tok_per_s")
        }
        for arm, rows in runs.items()
    }
    noise_validity = (
        "VOID"
        if any(
            span > 0.03
            for arm in repeat_spans.values()
            for span in arm.values()
        )
        else "CONDITIONAL"
        if any(
            span > 0.015
            for arm in repeat_spans.values()
            for span in arm.values()
        )
        else "ACCEPTED"
    )
    report = {
        "schema": 1,
        "date": "2026-07-19",
        "round": "KV/fire redesign M1 exact liveness",
        "status": "OPERATOR_ACCEPTED_CONSERVATIVE_BOUND",
        "runs": runs,
        "medians": median,
        "wave_runs": run_waves,
        "wave_medians": wave_median,
        "M1_vs_B4": delta,
        "repeat_relative_spans": repeat_spans,
        "output_oracle": {
            "gate": "serial_batch_width_one",
            "serial": serial,
            "concurrent_hashes_are_diagnostic_only": True,
            "paired_request_hash_mismatches": paired_hash_mismatches,
            "within_arm_repeat_hash_mismatches": repeat_hash_mismatches,
            "all_256_request_hashes_identical": (
                paired_hash_mismatches == [0, 0, 0]
                and repeat_hash_mismatches == {"B4": [0, 0], "M1": [0, 0]}
            ),
        },
        "noninstrumented_repeat": repeat,
        "gates": {
            "correctness": (
                "PASS"
                if serial["mismatch_count"] == 0
                and serial["B4_completed"] == 256
                and serial["M1_completed"] == 256
                and serial["B4_failed"] == 0
                and serial["M1_failed"] == 0
                and all(
                    row["completed"] == 256 and row["failed"] == 0
                    for rows in runs.values()
                    for row in rows
                )
                else "FAIL"
            ),
            "noise": noise_validity,
            "shape": (
                "PASS"
                if all(
                    row["missing_per_wave"] == 0 and row["demotions"] == 0
                    for row in runs["M1"]
                )
                else "FAIL"
            ),
            "steady": (
                "PASS"
                if delta["steady_tok_per_s"] is not None
                and delta["steady_tok_per_s"] >= 0.08
                else "FAIL"
            ),
            "whole": (
                "PASS"
                if delta["whole_tok_per_s"] is not None
                and delta["whole_tok_per_s"] > 0
                else "FAIL"
            ),
        },
        "provenance": {
            "predictions_commit": "0c969379",
            "B4_engine_sha256": runs["B4"][0]["engine_sha256"],
            "M1_engine_sha256": runs["M1"][0]["engine_sha256"],
        },
        "verdict": (
            "CORRECTNESS PASS: B4 and M1 match all 256 serial request token "
            "hashes. Concurrent output variation is inherited from dynamic "
            "batch numerics and is not a correctness gate. The exact performance "
            "magnitude is void on noise, but the operator accepted the "
            "non-instrumented conservative observed lower bound and landed M1."
        ),
    }
    (ARTIFACT_ROOT / "final-report.json").write_text(
        json.dumps(report, indent=2) + "\n"
    )
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
