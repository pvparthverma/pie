#!/usr/bin/env python3
"""Analyze the N18 nonblocking preparation-KV diagnostic."""

from __future__ import annotations

import json
from pathlib import Path
from statistics import fmean, median

from analyze_b3 import battery


ROOT = Path(__file__).resolve().parents[1]
ARTIFACT_ROOT = ROOT / "profiling-artifacts" / "n18-prep-try-kv"
COMPACT = ARTIFACT_ROOT / "arms" / "compact"


def full_width_wave_metrics(json_path: Path, log_path: Path) -> dict[str, float]:
    summary = json.loads(json_path.read_text())["summary"]
    epoch_us = int(summary["config"]["client timing epoch monotonic ns"]) / 1_000
    wall_s = float(summary["wall_s"])
    n5_start = epoch_us + wall_s * 0.30 * 1_000_000
    n5_end = epoch_us + wall_s * 0.70 * 1_000_000
    waves = []
    for line in log_path.read_text().splitlines():
        if "[pie-fire-timing] " not in line:
            continue
        row = json.loads(line.split("[pie-fire-timing] ", 1)[1])
        if (
            row.get("event") == "scheduler_wave"
            and n5_start <= float(row["dispatch_started_us"]) < n5_end
            and int(row["batch_size"]) == 256
        ):
            waves.append(row)
    return {
        "wave_count": len(waves),
        "driver_submit_us_mean": fmean(
            float(wave["driver_submit_us"]) for wave in waves
        ),
        "native_inflight_us_mean": fmean(
            float(wave["native_inflight_us"]) for wave in waves
        ),
    }


def n5_wave_summary(
    json_path: Path, log_path: Path, full_width: int
) -> dict[str, float]:
    summary = json.loads(json_path.read_text())["summary"]
    epoch_us = int(summary["config"]["client timing epoch monotonic ns"]) / 1_000
    wall_s = float(summary["wall_s"])
    n5_start = epoch_us + wall_s * 0.30 * 1_000_000
    n5_end = epoch_us + wall_s * 0.70 * 1_000_000
    waves = []
    for line in log_path.read_text().splitlines():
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
    return {
        "wave_count": len(waves),
        "mean_width": fmean(float(wave["batch_size"]) for wave in waves),
        "median_width": median(float(wave["batch_size"]) for wave in waves),
        "full_width_share": sum(
            int(wave["batch_size"]) == full_width for wave in waves
        )
        / len(waves),
        "missing_sum": sum(int(wave["missing_pipelines"]) for wave in waves),
        "missing_burst_count": sum(
            int(wave["missing_pipelines"]) >= 32 for wave in waves
        ),
        "deferred_sum": sum(int(wave["deferred_pipelines"]) for wave in waves),
        "period_us_mean": fmean(periods),
        "driver_submit_us_mean": fmean(
            float(wave["driver_submit_us"]) for wave in waves
        ),
        "native_inflight_us_mean": fmean(
            float(wave["native_inflight_us"]) for wave in waves
        ),
    }


def main() -> None:
    baseline = battery(
        COMPACT / "default-r1.json", COMPACT / "default-r1.log"
    )
    completed = battery(
        COMPACT / "try-kv-r2.json", COMPACT / "try-kv-r2.log"
    )
    failed_payload = json.loads((COMPACT / "try-kv-r1.json").read_text())
    failures = [
        request
        for request in failed_payload["requests"]
        if not request.get("ok", False)
    ]
    ub_default = battery(
        ARTIFACT_ROOT / "arms" / "ub" / "ub-default-r1.json",
        ARTIFACT_ROOT / "arms" / "ub" / "ub-default-r1.log",
    )
    dummy_runs = {
        arm: [
            battery(
                ARTIFACT_ROOT / "arms" / "dummy" / f"dummy-{arm}-r{index}.json",
                ARTIFACT_ROOT / "arms" / "dummy" / f"dummy-{arm}-r{index}.log",
            )
            for index in range(1, 4)
        ]
        for arm in ("default", "kv")
    }
    dummy_medians = {
        arm: {
            metric: median(run[metric] for run in runs)
            for metric in (
                "whole_tok_per_s",
                "steady_tok_per_s",
                "missing_per_wave",
                "deferred_per_wave",
                "demotions",
                "device_first_full_ms",
            )
        }
        for arm, runs in dummy_runs.items()
    }
    striped_runs = {
        arm: battery(
            ARTIFACT_ROOT / "arms" / "striped" / f"striped-{arm}-r1.json",
            ARTIFACT_ROOT / "arms" / "striped" / f"striped-{arm}-r1.log",
        )
        for arm in ("default", "kv")
    }
    striped_wave_metrics = {
        arm: full_width_wave_metrics(
            ARTIFACT_ROOT / "arms" / "striped" / f"striped-{arm}-r1.json",
            ARTIFACT_ROOT / "arms" / "striped" / f"striped-{arm}-r1.log",
        )
        for arm in ("default", "kv")
    }
    scattered_512 = battery(
        ARTIFACT_ROOT
        / "arms"
        / "scattered-512"
        / "scattered-512-r1.json",
        ARTIFACT_ROOT
        / "arms"
        / "scattered-512"
        / "scattered-512-r1.log",
    )
    scattered_512_waves = n5_wave_summary(
        ARTIFACT_ROOT
        / "arms"
        / "scattered-512"
        / "scattered-512-r1.json",
        ARTIFACT_ROOT
        / "arms"
        / "scattered-512"
        / "scattered-512-r1.log",
        512,
    )
    scattered_1024 = battery(
        ARTIFACT_ROOT
        / "arms"
        / "scattered-1024"
        / "scattered-1024-r1.json",
        ARTIFACT_ROOT
        / "arms"
        / "scattered-1024"
        / "scattered-1024-r1.log",
    )
    scattered_1024_waves = n5_wave_summary(
        ARTIFACT_ROOT
        / "arms"
        / "scattered-1024"
        / "scattered-1024-r1.json",
        ARTIFACT_ROOT
        / "arms"
        / "scattered-1024"
        / "scattered-1024-r1.log",
        1024,
    )
    report = {
        "schema": 1,
        "date": "2026-07-19",
        "round": "N18 nonblocking preparation KV diagnostic",
        "status": "COMPLETED",
        "verdict": "RETRY_STRATEGY_REFUTED_MUTEX_OVERHEAD_INCONCLUSIVE",
        "verdict_basis": (
            "Replacing blocking waits with immediate Retry raised N5 steady "
            "by only 2.17%, so that retry strategy is refuted. The delta "
            "includes retry/requeue churn and does not isolate mutex overhead."
        ),
        "runs": {
            "default-r1": baseline,
            "try-kv-r2": completed,
        },
        "deltas": {
            "whole": completed["whole_tok_per_s"]
            / baseline["whole_tok_per_s"]
            - 1.0,
            "steady": completed["steady_tok_per_s"]
            / baseline["steady_tok_per_s"]
            - 1.0,
            "missing": completed["missing_per_wave"]
            / baseline["missing_per_wave"]
            - 1.0,
            "deferred": completed["deferred_per_wave"]
            / baseline["deferred_per_wave"]
            - 1.0,
        },
        "initial_try_arm": {
            "completed": 254,
            "failed": 2,
            "whole_tok_per_s": float(
                failed_payload["summary"]["output_tok_per_s"]
            ),
            "failures": failures,
            "reason": "default preparation retry limit of 1024",
        },
        "actual_lockless_arm": {
            "default": ub_default,
            "exit_code": 139,
            "measured_start_seen": True,
            "measured_end_seen": False,
            "committed_fire_records_before_crash": 212,
            "result": "NO_THROUGHPUT_RESULT_SIGSEGV",
            "override_commit": "94a33e02",
            "instrument_commit": "77658a80",
            "engine_sha256": (
                "85f03a63e1b49bf25ff5f2a6f6b2ecfcd78f43dc7cc04bfb"
                "6b2642b98bcce252"
            ),
        },
        "dummy_kv_upper_bound": {
            "runs": dummy_runs,
            "medians": dummy_medians,
            "deltas": {
                "whole": dummy_medians["kv"]["whole_tok_per_s"]
                / dummy_medians["default"]["whole_tok_per_s"]
                - 1.0,
                "steady": dummy_medians["kv"]["steady_tok_per_s"]
                / dummy_medians["default"]["steady_tok_per_s"]
                - 1.0,
            },
            "output_shas": [
                run["output_sha256_prefix"] for run in dummy_runs["kv"]
            ],
            "interpretation": (
                "Upper bound on the complete host KV path. Every logical page "
                "maps to physical page 0, so GPU cache locality and model "
                "semantics are also changed; this is not mutex-only overhead."
            ),
            "override_commit": "2b702d2e",
            "instrument_commit": "5d28be4f",
            "repeat_commit": "f1874f73",
            "engine_sha256": (
                "1990d9626e5f72225115fb6bd8407e83dd58e7475191d02c9"
                "70546c414654add"
            ),
        },
        "scattered_kv_check": {
            "runs": striped_runs,
            "deltas": {
                "whole": striped_runs["kv"]["whole_tok_per_s"]
                / striped_runs["default"]["whole_tok_per_s"]
                - 1.0,
                "steady": striped_runs["kv"]["steady_tok_per_s"]
                / striped_runs["default"]["steady_tok_per_s"]
                - 1.0,
            },
            "full_width_wave_metrics": striped_wave_metrics,
            "full_width_wave_deltas": {
                "driver_submit": striped_wave_metrics["kv"][
                    "driver_submit_us_mean"
                ]
                / striped_wave_metrics["default"]["driver_submit_us_mean"]
                - 1.0,
                "native_inflight": striped_wave_metrics["kv"][
                    "native_inflight_us_mean"
                ]
                / striped_wave_metrics["default"]["native_inflight_us_mean"]
                - 1.0,
            },
            "verdict": "GPU_SIDE_NOT_MATCHED",
            "reason": (
                "Page counts and last-page lengths match and physical IDs are "
                "collision-free and scattered, but full-width driver-submit "
                "and native-inflight time are materially lower. Translation "
                "version, copy plans, and incorrect KV contents still change "
                "the GPU-visible path."
            ),
            "override_commit": "a9008ba3",
            "instrument_commit": "d9da745e",
            "engine_sha256": (
                "c9cd7a7f5aef983539818278a92e09105cc3eda540862123d"
                "1f09a5411434468"
            ),
        },
        "scattered_512": {
            "battery": scattered_512,
            "wave_metrics": scattered_512_waves,
            "vs_scattered_256": {
                "whole": scattered_512["whole_tok_per_s"]
                / striped_runs["kv"]["whole_tok_per_s"]
                - 1.0,
                "steady": scattered_512["steady_tok_per_s"]
                / striped_runs["kv"]["steady_tok_per_s"]
                - 1.0,
            },
            "predictions_commit": "89f927ca",
        },
        "scattered_1024": {
            "battery": scattered_1024,
            "wave_metrics": scattered_1024_waves,
            "vs_scattered_512": {
                "whole": scattered_1024["whole_tok_per_s"]
                / scattered_512["whole_tok_per_s"]
                - 1.0,
                "steady": scattered_1024["steady_tok_per_s"]
                / scattered_512["steady_tok_per_s"]
                - 1.0,
            },
            "verdict": "STRUCTURALLY_PARTITIONED_AT_512",
            "predictions_commit": "8cb7cff5",
            "instrument_commit": "5c76ff71",
        },
        "completed_try_arm": {
            "PIE_FIRE_RETRY_MAX": 1_000_000,
            "wait_behavior": "try_lock once; immediate Retry on contention",
        },
        "interpretation": (
            "Millisecond KV waits explain individual preparation tails but "
            "nonblocking retries move the wait into scheduler churn. Mutual "
            "exclusion, finalizer work, and the retry overhead remain "
            "confounded, so mutex throughput overhead is unresolved."
        ),
        "provenance": {
            "predictions_commit": "3608e5ff",
            "instrument_commit": "08a1c6e8",
            "retry_override_commit": "f6c71e2f",
            "ub_override_commit": "94a33e02",
            "ub_instrument_commit": "77658a80",
            "dummy_override_commit": "2b702d2e",
            "dummy_instrument_commit": "5d28be4f",
            "dummy_repeat_commit": "f1874f73",
            "striped_override_commit": "a9008ba3",
            "striped_instrument_commit": "d9da745e",
            "scattered_512_predictions_commit": "89f927ca",
            "scattered_1024_predictions_commit": "8cb7cff5",
            "wrapped_instrument_commit": "5c76ff71",
            "diagnostic_engine_sha256": (
                "166429d06ae234b77c74749b0bfbc01822dd4a179039c9356"
                "bc08f2b816bb39a"
            ),
        },
        "artifacts": {
            "predictions": (
                "profiling-artifacts/n18-prep-try-kv/predictions.json"
            ),
            "retry_override": (
                "profiling-artifacts/n18-prep-try-kv/retry-override.json"
            ),
            "runs": "profiling-artifacts/n18-prep-try-kv/arms/compact",
            "binary": "profiling-artifacts/n18-prep-try-kv/binaries/diag",
        },
    }
    (ARTIFACT_ROOT / "final-report.json").write_text(
        json.dumps(report, indent=2) + "\n"
    )
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
