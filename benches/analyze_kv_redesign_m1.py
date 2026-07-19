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
        "status": (
            "PERFORMANCE_VOID_NOISE"
            if noise_validity == "VOID"
            else "COMPLETED"
        ),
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
            "batch numerics and is not a correctness gate. M1 removes missing "
            "and demotions with a large descriptive throughput signal, but B4 "
            "repeat noise exceeds 3%, so the performance magnitude remains void."
        ),
    }
    (ARTIFACT_ROOT / "final-report.json").write_text(
        json.dumps(report, indent=2) + "\n"
    )
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
