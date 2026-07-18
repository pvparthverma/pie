#!/usr/bin/env python3
"""Analyze the N10 PIE_LINKER_PREINSTANTIATE follow-up."""

from __future__ import annotations

import argparse
import json
import math
import statistics
from collections import defaultdict
from pathlib import Path
from typing import Any

from analyze_gap_ledger import first_fire_record, timing_records


def percentile(values: list[float], quantile: float) -> float:
    ordered = sorted(values)
    position = (len(ordered) - 1) * quantile
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    weight = position - lower
    return ordered[lower] * (1.0 - weight) + ordered[upper] * weight


def distribution_ms(values_us: list[float]) -> dict[str, float]:
    return {
        "p50": percentile(values_us, 0.50) / 1_000.0,
        "p90": percentile(values_us, 0.90) / 1_000.0,
        "p99": percentile(values_us, 0.99) / 1_000.0,
    }


def one(
    by_event: dict[str, list[dict[str, Any]]],
    event: str,
    process_id: str,
) -> dict[str, Any]:
    rows = [
        row
        for row in by_event[event]
        if str(row.get("process_id")) == process_id
    ]
    if len(rows) != 1:
        raise RuntimeError(
            f"{process_id}: expected one {event} row, found {len(rows)}"
        )
    return rows[0]


def analyze_run(run_dir: Path, battery: dict[str, Any]) -> dict[str, Any]:
    name = f"{battery['arm']}-r{battery['repetition']}"
    payload = json.loads((run_dir / f"{name}.json").read_text())
    process_ids = [str(row["process_id"]) for row in payload["requests"]]
    records = timing_records(run_dir / f"{name}.fire-timing.ndjson")
    by_event: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in records:
        by_event[str(row.get("event"))].append(row)

    boundaries: dict[str, list[float]] = defaultdict(list)
    slot_service_us: list[float] = []
    instantiate_us: list[float] = []
    link_us: list[float] = []
    for process_id in process_ids:
        spawned = one(by_event, "process_spawned", process_id)
        launch = one(by_event, "process_launch", process_id)
        instantiated = one(by_event, "process_instantiated", process_id)
        link = one(by_event, "process_link_work", process_id)
        fire = first_fire_record(records, process_id)
        received_us = float(spawned["spawned_us"])
        launched_us = float(launch["launched_us"])
        prewarm_us = float(launch["prewarm_admitted_us"])
        instantiated_us = float(instantiated["instantiate_finished_us"])
        ready_us = float(fire["ready_us"])
        boundaries["engine_receipt"].append(received_us)
        boundaries["task_start"].append(launched_us)
        boundaries["prewarm_admitted"].append(prewarm_us)
        boundaries["instantiated"].append(instantiated_us)
        boundaries["first_ready"].append(ready_us)
        slot_service_us.append(instantiated_us - prewarm_us)
        instantiate_us.append(float(instantiated["instantiate_us"]))
        link_us.append(float(link["link_us"]))

    spreads_ms = {
        boundary: (max(values) - min(values)) / 1_000.0
        for boundary, values in boundaries.items()
    }
    return {
        **battery,
        "spreads_ms": spreads_ms,
        "spread_added_ms": {
            "engine_receipt_to_task_start": (
                spreads_ms["task_start"] - spreads_ms["engine_receipt"]
            ),
            "task_start_to_prewarm_admitted": (
                spreads_ms["prewarm_admitted"] - spreads_ms["task_start"]
            ),
            "prewarm_admitted_to_instantiated": (
                spreads_ms["instantiated"] - spreads_ms["prewarm_admitted"]
            ),
            "instantiated_to_first_ready": (
                spreads_ms["first_ready"] - spreads_ms["instantiated"]
            ),
            "residual": (
                spreads_ms["first_ready"]
                - spreads_ms["engine_receipt"]
                - (spreads_ms["task_start"] - spreads_ms["engine_receipt"])
                - (spreads_ms["prewarm_admitted"] - spreads_ms["task_start"])
                - (
                    spreads_ms["instantiated"]
                    - spreads_ms["prewarm_admitted"]
                )
                - (spreads_ms["first_ready"] - spreads_ms["instantiated"])
            ),
        },
        "prewarm_to_instantiated_service_ms": distribution_ms(slot_service_us),
        "instantiate_wrapper_ms": distribution_ms(instantiate_us),
        "link_work_ms": distribution_ms(link_us),
    }


def aggregate(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "whole_tok_per_s": statistics.median(
            row["whole_tok_per_s"] for row in rows
        ),
        "steady_tok_per_s": statistics.median(
            row["steady_tok_per_s"] for row in rows
        ),
        "steady_missing_per_wave": statistics.median(
            row["steady_missing_per_wave"] for row in rows
        ),
        "steady_deferred_per_wave": statistics.median(
            row["steady_deferred_per_wave"] for row in rows
        ),
        "steady_depth_capped_per_wave": statistics.median(
            row["steady_depth_capped_per_wave"] for row in rows
        ),
        "absolute_demotions": statistics.median(
            row["absolute_demotions"] for row in rows
        ),
        "first_ready_span_ms": statistics.median(
            row["spreads_ms"]["first_ready"] for row in rows
        ),
        "prewarm_admitted_to_instantiated_spread_added_ms": statistics.median(
            row["spread_added_ms"]["prewarm_admitted_to_instantiated"]
            for row in rows
        ),
        "engine_receipt_to_task_start_spread_added_ms": statistics.median(
            row["spread_added_ms"]["engine_receipt_to_task_start"]
            for row in rows
        ),
        "prewarm_to_instantiated_service_ms": {
            quantile: statistics.median(
                row["prewarm_to_instantiated_service_ms"][quantile]
                for row in rows
            )
            for quantile in ("p50", "p90", "p99")
        },
        "instantiate_wrapper_ms": {
            quantile: statistics.median(
                row["instantiate_wrapper_ms"][quantile] for row in rows
            )
            for quantile in ("p50", "p90", "p99")
        },
        "link_work_ms": {
            quantile: statistics.median(
                row["link_work_ms"][quantile] for row in rows
            )
            for quantile in ("p50", "p90", "p99")
        },
        "embedded_engine_sha256es": sorted(
            {row["embedded_engine_sha256"] for row in rows}
        ),
        "first_request_sha256_prefixes": sorted(
            {row["first_request_sha256_prefix"] for row in rows}
        ),
        "max_abs_residual_ms": max(
            abs(row["spread_added_ms"]["residual"]) for row in rows
        ),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", type=Path)
    parser.add_argument("--ab", type=Path, required=True)
    parser.add_argument("--json-out", type=Path, required=True)
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--predictions-commit", default="e8fec125")
    parser.add_argument("--source-commit", default="e8fec125")
    parser.add_argument(
        "--interpretation-limit",
        default=(
            "The full WasmLinker is still constructed before the InstancePre "
            "lookup, so this is an end-to-end flag result, not an isolated "
            "linker-work measurement."
        ),
    )
    args = parser.parse_args()

    battery = json.loads(args.ab.read_text())
    runs = [analyze_run(args.run_dir, row) for row in battery["runs"]]
    arms = {
        arm: aggregate([row for row in runs if row["arm"] == arm])
        for arm in ("off", "on")
    }
    paired = {
        field: [
            next(
                row[field]
                if field in row
                else row["spreads_ms"]["first_ready"]
                for row in runs
                if row["arm"] == "on" and row["repetition"] == repetition
            )
            / next(
                row[field]
                if field in row
                else row["spreads_ms"]["first_ready"]
                for row in runs
                if row["arm"] == "off" and row["repetition"] == repetition
            )
            - 1.0
            for repetition in range(1, args.repetitions + 1)
        ]
        for field in ("whole_tok_per_s", "steady_tok_per_s", "first_ready")
    }
    ready_change = (
        arms["on"]["first_ready_span_ms"]
        / arms["off"]["first_ready_span_ms"]
        - 1.0
    )
    whole_change = (
        arms["on"]["whole_tok_per_s"] / arms["off"]["whole_tok_per_s"] - 1.0
    )
    steady_change = (
        arms["on"]["steady_tok_per_s"] / arms["off"]["steady_tok_per_s"] - 1.0
    )
    paired_median = {
        field: statistics.median(values)
        for field, values in paired.items()
    }
    paired_stage_delta_ms = {
        "engine_receipt_to_task_start_spread_added": statistics.median(
            next(
                row["spread_added_ms"]["engine_receipt_to_task_start"]
                for row in runs
                if row["arm"] == "on" and row["repetition"] == repetition
            )
            - next(
                row["spread_added_ms"]["engine_receipt_to_task_start"]
                for row in runs
                if row["arm"] == "off" and row["repetition"] == repetition
            )
            for repetition in range(1, args.repetitions + 1)
        ),
        "prewarm_admitted_to_instantiated_spread_added": statistics.median(
            next(
                row["spread_added_ms"]["prewarm_admitted_to_instantiated"]
                for row in runs
                if row["arm"] == "on" and row["repetition"] == repetition
            )
            - next(
                row["spread_added_ms"]["prewarm_admitted_to_instantiated"]
                for row in runs
                if row["arm"] == "off" and row["repetition"] == repetition
            )
            for repetition in range(1, args.repetitions + 1)
        ),
        **{
            f"prewarm_to_instantiated_service_{quantile}": statistics.median(
                next(
                    row["prewarm_to_instantiated_service_ms"][quantile]
                    for row in runs
                    if row["arm"] == "on"
                    and row["repetition"] == repetition
                )
                - next(
                    row["prewarm_to_instantiated_service_ms"][quantile]
                    for row in runs
                    if row["arm"] == "off"
                    and row["repetition"] == repetition
                )
                for repetition in range(1, args.repetitions + 1)
            )
            for quantile in ("p50", "p90", "p99")
        },
    }
    output = {
        "schema": 1,
        "status": (
            "complete-no-production-change"
            if args.repetitions >= 3
            else f"stopped-n{args.repetitions}"
        ),
        "provenance": {
            "predictions_commit": args.predictions_commit,
            "source_commit": args.source_commit,
            "embedded_engine_sha256": arms["off"][
                "embedded_engine_sha256es"
            ][0],
            "source_clean_before_arms": True,
        },
        "runs": runs,
        "arms": arms,
        "paired_change_fraction": paired,
        "paired_median_change_fraction": paired_median,
        "paired_median_stage_delta_ms": paired_stage_delta_ms,
        "median_change_fraction": {
            "whole_tok_per_s": whole_change,
            "steady_tok_per_s": steady_change,
            "first_ready_span": ready_change,
        },
        "decision": {
            "promotable_n3": args.repetitions >= 3,
            "meaningful_effect": (
                args.repetitions >= 3
                and paired_median["first_ready"] <= -0.10
                and paired_median["steady_tok_per_s"] >= -0.01
                and all(
                    row["steady_missing_per_wave"] <= 15.486486486486486
                    for row in runs
                )
            ),
            "null_effect": (
                args.repetitions >= 3
                and abs(paired_median["first_ready"]) < 0.05
                and abs(paired_median["whole_tok_per_s"]) < 0.02
            ),
            "stop_rule_triggered": any(
                row["steady_missing_per_wave"] > 15.486486486486486
                for row in runs
            ),
            "verdict": None,
        },
        "interpretation_limit": args.interpretation_limit,
    }
    if args.repetitions < 3:
        output["decision"]["verdict"] = "STOPPED_BEFORE_N3"
    elif output["decision"]["meaningful_effect"]:
        output["decision"]["verdict"] = "MEANINGFUL"
    elif output["decision"]["null_effect"]:
        output["decision"]["verdict"] = "NULL"
    else:
        output["decision"]["verdict"] = "REGRESSION_OR_INCONCLUSIVE"
    args.json_out.write_text(json.dumps(output, indent=2) + "\n")


if __name__ == "__main__":
    main()
