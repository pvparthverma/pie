#!/usr/bin/env python3
"""Conservatively attribute N16 missing lanes from existing fire traces."""

from __future__ import annotations

import csv
import json
import math
import statistics
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
ARTIFACT_ROOT = ROOT / "profiling-artifacts" / "n16-phase-jitter"
FULL = ARTIFACT_ROOT / "arms" / "full"
DERIVED = ARTIFACT_ROOT / "derived"
REPEAT_REPORT = (
    ROOT / "profiling-artifacts" / "n16b-wake-jitter" / "repeat-report.json"
)


def percentile(values: list[float], quantile: float) -> float:
    ordered = sorted(values)
    position = (len(ordered) - 1) * quantile
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    weight = position - lower
    return ordered[lower] * (1.0 - weight) + ordered[upper] * weight


def distribution(values: list[float]) -> dict[str, float]:
    return {
        "p50": percentile(values, 0.50),
        "p90": percentile(values, 0.90),
        "p99": percentile(values, 0.99),
        "max": max(values),
        "mean": statistics.fmean(values),
    }


def read_records(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines() if line]


def classify_arm(arm: str) -> dict[str, Any]:
    result_path = FULL / f"{arm}-full.json"
    timing_path = FULL / f"{arm}-full.fire-timing.ndjson"
    summary = json.loads(result_path.read_text())["summary"]
    records = read_records(timing_path)
    epoch_us = int(summary["config"]["client timing epoch monotonic ns"]) / 1_000
    wall_s = float(summary["wall_s"])
    n5_start = epoch_us + wall_s * 0.30 * 1_000_000
    n5_end = epoch_us + wall_s * 0.70 * 1_000_000

    all_waves = {
        int(row["wave_id"]): row
        for row in records
        if row.get("event") == "scheduler_wave"
    }
    waves = sorted(
        (
            row
            for row in all_waves.values()
            if n5_start <= float(row["dispatch_started_us"]) < n5_end
        ),
        key=lambda row: float(row["dispatch_started_us"]),
    )
    demotions = sorted(
        (
            row
            for row in records
            if row.get("event") == "straggler_demotion"
            and isinstance(row.get("missing"), list)
        ),
        key=lambda row: float(row["at_us"]),
    )
    fires = [
        row
        for row in records
        if row.get("event") == "scheduler_fire"
        and row.get("outcome") == "committed"
        and row.get("process_id")
    ]
    fires_by_wave: dict[int, set[str]] = defaultdict(set)
    fires_by_process: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for fire in fires:
        fires_by_wave[int(fire["wave_id"])].add(str(fire["process_id"]))
        fires_by_process[str(fire["process_id"])].append(fire)
    for process_fires in fires_by_process.values():
        process_fires.sort(key=lambda fire: int(fire["logical_fire_id"]))

    active_processes = set().union(
        *(fires_by_wave[int(wave["wave_id"])] for wave in waves)
    )
    totals: Counter[str] = Counter()
    burst_totals: Counter[str] = Counter()
    ready_missing_ages: list[float] = []
    deferred_ages: list[float] = []
    wave_rows: list[dict[str, Any]] = []
    previous_dispatch_us = float("-inf")

    for wave_index, wave in enumerate(waves):
        wave_id = int(wave["wave_id"])
        dispatch_us = float(wave["dispatch_started_us"])
        absent = active_processes - fires_by_wave[wave_id]
        missing = int(wave["missing_pipelines"])
        decisions = [
            row
            for row in demotions
            if previous_dispatch_us < float(row["at_us"]) <= dispatch_us
        ]
        detail = decisions[-1]["missing"] if missing else []
        assert len(detail) == missing
        missing_detail = {str(row["pid"]): row for row in detail}
        missing_processes = set(missing_detail)
        deferred_processes = absent - missing_processes
        assert len(deferred_processes) == int(wave["deferred_pipelines"])
        decision_us = (
            float(decisions[-1]["at_us"]) if missing else dispatch_us
        )
        stages: Counter[str] = Counter()

        for process_id in missing_processes:
            process_fires = fires_by_process[process_id]
            future = min(
                (
                    fire
                    for fire in process_fires
                    if float(
                        all_waves[int(fire["wave_id"])]["dispatch_started_us"]
                    )
                    > dispatch_us
                ),
                key=lambda fire: float(
                    all_waves[int(fire["wave_id"])]["dispatch_started_us"]
                ),
                default=None,
            )
            assert future is not None

            if int(missing_detail[process_id]["wave_ready"]) > 0:
                assert float(future["ready_us"]) <= decision_us
                stages["policy_ready_missing"] += 1
                ready_missing_ages.append(
                    decision_us - float(future["ready_us"])
                )
                continue

            submitted_us = float(future["submitted_us"])
            enqueued_us = float(future["enqueued_us"])
            prepare_started_us = float(future["prepare_started_us"])
            prepared_us = float(future["prepared_us"])
            ready_us = float(future["ready_us"])
            if submitted_us > decision_us:
                previous = [
                    fire
                    for fire in process_fires
                    if int(fire["logical_fire_id"])
                    < int(future["logical_fire_id"])
                ]
                last = previous[-1] if previous else None
                if last is not None and float(last["settled_us"]) > decision_us:
                    stages["prior_fire_in_flight"] += 1
                else:
                    stages["guest_after_settle"] += 1
            elif enqueued_us > decision_us:
                stages["submit_to_enqueue"] += 1
            elif prepare_started_us > decision_us:
                stages["prepare_admission"] += 1
            elif prepared_us > decision_us:
                stages["prepare_execution"] += 1
            elif ready_us > decision_us:
                stages["result_publication"] += 1
            else:
                raise AssertionError(
                    "quorum reports wave_ready=0 for a ready successor"
                )

        for process_id in deferred_processes:
            future = min(
                (
                    fire
                    for fire in fires_by_process[process_id]
                    if float(
                        all_waves[int(fire["wave_id"])]["dispatch_started_us"]
                    )
                    > dispatch_us
                ),
                key=lambda fire: float(
                    all_waves[int(fire["wave_id"])]["dispatch_started_us"]
                ),
                default=None,
            )
            assert future is not None
            assert float(future["ready_us"]) <= dispatch_us
            deferred_ages.append(dispatch_us - float(future["ready_us"]))

        deferred = len(deferred_processes)
        stages["composer_deferred"] = deferred
        assert len(absent) == missing + deferred
        assert sum(
            value
            for stage, value in stages.items()
            if stage != "composer_deferred"
        ) == missing

        totals.update(stages)
        if missing >= 32:
            burst_totals.update(stages)
        wave_rows.append(
            {
                "wave_index": wave_index,
                "wave_id": wave_id,
                "batch_size": int(wave["batch_size"]),
                "missing": missing,
                "deferred": deferred,
                **{
                    stage: stages[stage]
                    for stage in (
                        "prior_fire_in_flight",
                        "guest_after_settle",
                        "submit_to_enqueue",
                        "prepare_admission",
                        "prepare_execution",
                        "result_publication",
                        "policy_ready_missing",
                        "composer_deferred",
                    )
                },
            }
        )
        previous_dispatch_us = dispatch_us

    DERIVED.mkdir(parents=True, exist_ok=True)
    csv_path = DERIVED / f"{arm}-full.n5-missing-stage-attribution.csv"
    with csv_path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(
            stream, fieldnames=list(wave_rows[0]), lineterminator="\n"
        )
        writer.writeheader()
        writer.writerows(wave_rows)

    def stage_summary(counts: Counter[str]) -> dict[str, Any]:
        missing_total = sum(
            value
            for stage, value in counts.items()
            if stage != "composer_deferred"
        )
        return {
            "missing": missing_total,
            "deferred": counts["composer_deferred"],
            "counts": dict(counts),
            "missing_shares": {
                stage: value / missing_total
                for stage, value in counts.items()
                if stage != "composer_deferred" and missing_total
            },
        }

    return {
        "wave_count": len(waves),
        "active_processes": len(active_processes),
        "wave_geometry": {
            "mean_batch_size": statistics.fmean(
                int(wave["batch_size"]) for wave in waves
            ),
            "median_batch_size": statistics.median(
                int(wave["batch_size"]) for wave in waves
            ),
            "full_width_share": sum(
                int(wave["batch_size"]) == len(active_processes)
                for wave in waves
            )
            / len(waves),
            "wave_frequency_hz": len(waves) / (n5_end - n5_start) * 1_000_000,
            "effective_period_us": (n5_end - n5_start) / len(waves),
            "exact_lane_rate": sum(int(wave["batch_size"]) for wave in waves)
            / (n5_end - n5_start)
            * 1_000_000,
        },
        "all_n5": stage_summary(totals),
        "burst_missing_ge_32": {
            "wave_count": sum(row["missing"] >= 32 for row in wave_rows),
            **stage_summary(burst_totals),
        },
        "policy_ready_missing_age_us": (
            distribution(ready_missing_ages) if ready_missing_ages else None
        ),
        "composer_deferred_age_us": (
            distribution(deferred_ages) if deferred_ages else None
        ),
        "reconciliation": {
            "absent_equals_missing_plus_deferred": True,
            "missing_stage_residual": 0,
        },
        "wave_csv": str(csv_path.relative_to(ROOT)),
    }


def main() -> None:
    repeat = json.loads(REPEAT_REPORT.read_text())
    medians = repeat["medians"]
    a = medians["A"]
    j0 = medians["J0"]
    j1500 = medians["J1500"]
    steady_gap = a["steady_tok_per_s"] - j0["steady_tok_per_s"]
    whole_gap = a["whole_tok_per_s"] - j0["whole_tok_per_s"]
    arms = {arm: classify_arm(arm) for arm in ("A", "U5")}
    a_geometry = arms["A"]["wave_geometry"]
    u5_geometry = arms["U5"]["wave_geometry"]
    a_density = a_geometry["mean_batch_size"]
    u5_density = u5_geometry["mean_batch_size"]
    a_frequency = a_geometry["wave_frequency_hz"]
    u5_frequency = u5_geometry["wave_frequency_hz"]
    a_lane_rate = a_geometry["exact_lane_rate"]
    u5_lane_rate = u5_geometry["exact_lane_rate"]
    density_at_a_frequency = (u5_density - a_density) * a_frequency
    density_at_u5_frequency = (u5_density - a_density) * u5_frequency
    frequency_at_a_density = a_density * (u5_frequency - a_frequency)
    frequency_at_u5_density = u5_density * (u5_frequency - a_frequency)
    report = {
        "schema": 1,
        "date": "2026-07-19",
        "scope": "analysis of existing artifacts only",
        "trace_caveat": (
            "U5 full fire timing perturbed whole throughput by -3.40%, so its "
            "stage magnitudes are conditional despite exact internal "
            "reconciliation."
        ),
        "classification": {
            "prior_fire_in_flight": "the prior logical fire had not settled",
            "guest_after_settle": "the prior fire settled but the successor had not submitted",
            "submit_to_enqueue": "submitted but not scheduler-enqueued",
            "prepare_admission": "enqueued but preparation had not started",
            "prepare_execution": "preparation was executing",
            "result_publication": "preparation finished but readiness was not published",
            "policy_ready_missing": (
                "the quorum's named missing record had wave_ready > 0"
            ),
            "composer_deferred": "reported deferred, not missing",
        },
        "arms": arms,
        "conditional_wave_rate_decomposition": {
            "A_lane_rate": a_lane_rate,
            "U5_lane_rate": u5_lane_rate,
            "delta": u5_lane_rate - a_lane_rate,
            "delta_fraction": u5_lane_rate / a_lane_rate - 1.0,
            "descriptive_shapley_density_effect": (
                density_at_a_frequency + density_at_u5_frequency
            )
            / 2,
            "descriptive_shapley_frequency_effect": (
                frequency_at_a_density + frequency_at_u5_density
            )
            / 2,
        },
        "n16b_n10_gap": {
            "A_steady_tok_per_s": a["steady_tok_per_s"],
            "J0_steady_tok_per_s": j0["steady_tok_per_s"],
            "steady_gap_tok_per_s": steady_gap,
            "J1500_steady_tok_per_s": j1500["steady_tok_per_s"],
            "J1500_recovered_tok_per_s": (
                j1500["steady_tok_per_s"] - j0["steady_tok_per_s"]
            ),
            "J1500_fraction_of_steady_gap": (
                j1500["steady_tok_per_s"] - j0["steady_tok_per_s"]
            )
            / steady_gap,
            "A_whole_tok_per_s": a["whole_tok_per_s"],
            "J0_whole_tok_per_s": j0["whole_tok_per_s"],
            "whole_gap_tok_per_s": whole_gap,
            "J1500_whole_tok_per_s": j1500["whole_tok_per_s"],
            "J1500_fraction_of_whole_gap": (
                j1500["whole_tok_per_s"] - j0["whole_tok_per_s"]
            )
            / whole_gap,
        },
        "sources": {
            "full_timing": (
                "profiling-artifacts/n16-phase-jitter/arms/full"
            ),
            "n10_repeat_report": (
                "profiling-artifacts/n16b-wake-jitter/repeat-report.json"
            ),
        },
    }
    output = ARTIFACT_ROOT / "residual-stage-attribution.json"
    output.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
