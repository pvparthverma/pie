#!/usr/bin/env python3
"""Analyze remaining ramp/steady/drain costs on the reviewed final engine."""

from __future__ import annotations

import json
import statistics
from pathlib import Path
from typing import Any

from analyze_b3 import battery
from analyze_gap_ledger import summarize_run, timing_records, steady_wave_run


ROOT = Path(__file__).resolve().parents[1]
ARTIFACTS = ROOT / "profiling-artifacts" / "kv-redesign-final-bottleneck"
ARMS = ARTIFACTS / "arms"
DERIVED = ARTIFACTS / "derived"


def median(rows: list[dict[str, Any]], key: str) -> float:
    return statistics.median(float(row[key]) for row in rows)


def classify_waves(
    run: dict[str, Any], summary: dict[str, Any]
) -> dict[str, dict[str, float]]:
    epoch_ns = int(run["summary"]["config"]["client timing epoch monotonic ns"])
    windows = {
        row["name"]: (float(row["start_s"]), float(row["end_s"]))
        for row in summary["windows"]
    }
    buckets: dict[str, list[dict[str, Any]]] = {name: [] for name in windows}
    for record in timing_records(Path(run["fire_timing"]["artifact"])):
        if record.get("event") != "scheduler_wave":
            continue
        at_s = (int(record["dispatch_started_us"]) * 1_000 - epoch_ns) / 1e9
        for name, (start, end) in windows.items():
            if start <= at_s <= end:
                buckets[name].append({**record, "_at_s": at_s})
                break
    result = {}
    for name, waves in buckets.items():
        result[name] = {
            "waves": len(waves),
            "mean_batch": (
                statistics.fmean(float(wave["batch_size"]) for wave in waves)
                if waves
                else 0.0
            ),
            "mean_missing": (
                statistics.fmean(float(wave["missing_pipelines"]) for wave in waves)
                if waves
                else 0.0
            ),
            "mean_deferred": (
                statistics.fmean(float(wave["deferred_pipelines"]) for wave in waves)
                if waves
                else 0.0
            ),
            "missing_total": sum(
                int(wave["missing_pipelines"]) for wave in waves
            ),
            "deferred_total": sum(
                int(wave["deferred_pipelines"]) for wave in waves
            ),
            "missing_wave_count": sum(
                int(wave["missing_pipelines"]) > 0 for wave in waves
            ),
            "max_missing": max(
                (int(wave["missing_pipelines"]) for wave in waves),
                default=0,
            ),
            "first_missing_offset_s": next(
                (
                    float(wave["_at_s"]) - windows[name][0]
                    for wave in waves
                    if int(wave["missing_pipelines"]) > 0
                ),
                0.0,
            ),
        }
    return result


def n5_scheduler_phases(
    run: dict[str, Any], summary: dict[str, Any]
) -> dict[str, float]:
    epoch_ns = int(run["summary"]["config"]["client timing epoch monotonic ns"])
    n5 = summary["n5_steady"]
    waves = [
        record
        for record in timing_records(Path(run["fire_timing"]["artifact"]))
        if record.get("event") == "scheduler_wave"
        and float(n5["start_s"])
        <= (int(record["dispatch_started_us"]) * 1_000 - epoch_ns) / 1e9
        < float(n5["end_s"])
    ]
    return {
        field: statistics.median(float(wave[field]) for wave in waves)
        for field in (
            "batch_build_us",
            "driver_submit_us",
            "native_inflight_us",
            "retire_settle_us",
        )
    }


def main() -> None:
    DERIVED.mkdir(parents=True, exist_ok=True)
    run_records = []
    summaries = []
    traces = []
    batteries = []
    waves = []
    scheduler_phases = []
    for repetition in range(1, 4):
        result = ARMS / f"profile-r{repetition}.json"
        log = ARMS / f"profile-r{repetition}.log"
        timing = DERIVED / f"profile-r{repetition}.fire-timing.ndjson"
        timing.write_text(
            "\n".join(
                line.split("[pie-fire-timing] ", 1)[1]
                for line in log.read_text(errors="replace").splitlines()
                if "[pie-fire-timing] " in line
            )
            + "\n"
        )
        payload = json.loads(result.read_text())
        occupancy_payload = json.loads(json.dumps(payload))
        raw_arrivals_are_relative = all(
            request.get("token_arrival_monotonic_ns")
            and float(request["client_send_s"])
            <= request["token_arrival_monotonic_ns"][0] / 1e9
            <= request["token_arrival_monotonic_ns"][-1] / 1e9
            <= float(request["client_return_s"])
            for request in occupancy_payload["requests"]
        )
        if raw_arrivals_are_relative:
            occupancy_payload["summary"]["config"].pop(
                "client timing epoch monotonic ns", None
            )
            for request in occupancy_payload["requests"]:
                request["token_arrival_s"] = [
                    value / 1e9
                    for value in request["token_arrival_monotonic_ns"]
                ]
                request["token_arrival_monotonic_ns"] = None
        occupancy_result = DERIVED / f"profile-r{repetition}.occupancy-input.json"
        occupancy_result.write_text(json.dumps(occupancy_payload))
        run = {
            "engine": "pie",
            "repetition": repetition,
            "result": str(result),
            "summary": payload["summary"],
            "fire_timing": {"artifact": str(timing)},
        }
        occupancy_run = {**run, "result": str(occupancy_result)}
        summary, request_traces = summarize_run(occupancy_run, DERIVED)
        run_records.append(run)
        summaries.append(summary)
        traces.append(request_traces)
        batteries.append(battery(result, log))
        waves.append(classify_waves(run, summary))
        scheduler_phases.append(n5_scheduler_phases(run, summary))

    steady_waves = [
        steady_wave_run(run, summary, trace)
        for run, summary, trace in zip(run_records, summaries, traces)
    ]
    per_run = []
    for summary, wave, row in zip(summaries, waves, batteries):
        lane_rate = float(summary["n5_steady"]["per_lane_tok_per_s"])
        wall = float(summary["wall_s"])
        windows = {}
        for window in summary["windows"]:
            ideal_tokens = (
                float(window["ideal_lane_seconds"]) * lane_rate
            )
            deficit_tokens = ideal_tokens - int(window["tokens"])
            windows[window["name"]] = {
                **window,
                "ideal_tokens_at_n5_lane_rate": ideal_tokens,
                "token_deficit_at_n5_lane_rate": deficit_tokens,
                "whole_rate_penalty_tok_per_s": deficit_tokens / wall,
            }
        per_run.append(
            {
                "whole_tok_per_s": row["whole_tok_per_s"],
                "n5_steady_tok_per_s": row["steady_tok_per_s"],
                "device_first_full_ms": row["device_first_full_ms"],
                "demotions": row["demotions"],
                "windows": windows,
                "scheduler_windows": wave,
            }
        )

    window_aggregate = {}
    for name in ("ramp", "steady", "drain"):
        window_aggregate[name] = {
            key: statistics.median(
                float(run["windows"][name][key]) for run in per_run
            )
            for key in (
                "duration_s",
                "tokens",
                "occupancy_deficit_lane_seconds",
                "token_deficit_at_n5_lane_rate",
                "whole_rate_penalty_tok_per_s",
            )
        }
        window_aggregate[name]["scheduler"] = {
            key: statistics.median(
                float(run["scheduler_windows"][name][key]) for run in per_run
            )
            for key in (
                "waves",
                "mean_batch",
                "mean_missing",
                "mean_deferred",
                "missing_total",
                "deferred_total",
                "missing_wave_count",
                "max_missing",
                "first_missing_offset_s",
            )
        }

    stage_names = sorted(
        {
            name
            for run in steady_waves
            for name in run.get("host_stage_median_us", {})
        }
    )
    steady_wave_aggregate = {
        key: statistics.median(float(run[key]) for run in steady_waves)
        for key in (
            "waves",
            "mean_batch",
            "median_batch",
            "mean_period_us",
            "median_period_us",
        )
    }
    steady_wave_aggregate["host_stage_median_us"] = {
        name: statistics.median(
            float(run["host_stage_median_us"][name])
            for run in steady_waves
            if name in run["host_stage_median_us"]
        )
        for name in stage_names
    }
    steady_wave_aggregate["scheduler_phase_median_us"] = {
        field: statistics.median(run[field] for run in scheduler_phases)
        for field in scheduler_phases[0]
    }

    whole = median(batteries, "whole_tok_per_s")
    client_steady = statistics.median(
        float(summary["n5_steady"]["aggregate_tok_per_s"])
        for summary in summaries
    )
    scheduler_steady = median(batteries, "steady_tok_per_s")
    report = {
        "schema": 1,
        "date": "2026-07-19",
        "round": "Reviewed-final remaining bottleneck",
        "status": "COMPLETED",
        "engine_sha256": batteries[0]["engine_sha256"],
        "perturbation_delta": (
            json.loads((ARMS / "profile-r1.json").read_text())["summary"][
                "output_tok_per_s"
            ]
            / json.loads((ARMS / "control.json").read_text())["summary"][
                "output_tok_per_s"
            ]
            - 1.0
        ),
        "runs": per_run,
        "medians": {
            "whole_tok_per_s": whole,
            "client_n5_steady_tok_per_s": client_steady,
            "scheduler_n5_steady_tok_per_s": scheduler_steady,
            "steady_minus_whole_tok_per_s": client_steady - whole,
            "steady_over_whole": client_steady / whole - 1.0,
            "device_first_full_ms": median(
                batteries, "device_first_full_ms"
            ),
            "missing_per_n5_wave": median(batteries, "missing_per_wave"),
            "deferred_per_n5_wave": median(
                batteries, "deferred_per_wave"
            ),
            "demotions": median(batteries, "demotions"),
        },
        "windows": window_aggregate,
        "steady_wave": steady_wave_aggregate,
        "verdict": (
            "NO_STEADY_LAGGARD_BOTTLENECK; EDGE_OCCUPANCY_AND_STEADY_PERIOD_REMAIN"
        ),
    }
    (ARTIFACTS / "final-report.json").write_text(
        json.dumps(report, indent=2) + "\n"
    )
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
