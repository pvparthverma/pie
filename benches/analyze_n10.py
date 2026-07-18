#!/usr/bin/env python3
"""Analyze N10 birth-path actor attribution runs."""

from __future__ import annotations

import argparse
import csv
import json
import math
import re
import statistics
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from analyze_gap_ledger import (
    first_fire_record,
    summarize_run,
    timing_records,
)


BOUNDARIES = (
    "client_send",
    "engine_receipt",
    "process_task_start",
    "prewarm_admitted",
    "instantiated",
    "guest_main",
    "execution_admitted",
    "first_prep_complete",
    "first_ready",
)
FIRST_OUTPUT_RE = re.compile(r"FIRST REQUEST OUTPUT \(sha256\[:16\]=([0-9a-f]{16})\)")


def percentile(values: list[float], quantile: float) -> float:
    if not values:
        raise ValueError("cannot take percentile of an empty sequence")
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


def one_by_process(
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
            f"{process_id}: expected one {event} record, found {len(rows)}"
        )
    return rows[0]


def delta_us(row: dict[str, Any], start: str, end: str) -> float:
    left = row.get(start)
    right = row.get(end)
    if not isinstance(left, int) or not isinstance(right, int):
        raise RuntimeError(f"{row.get('event')}: missing {start}/{end}")
    if right < left:
        raise RuntimeError(f"{row.get('event')}: {end} precedes {start}")
    return float(right - left)


def write_csv(path: Path, fieldnames: list[str], rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=fieldnames, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def summarize_one(
    run_dir: Path,
    name: str,
    derived_dir: Path,
    *,
    require_actor_timing: bool,
) -> dict[str, Any]:
    result_path = run_dir / f"{name}.json"
    timing_path = run_dir / f"{name}.fire-timing.ndjson"
    log_path = run_dir / f"{name}.log"
    payload = json.loads(result_path.read_text())
    run = {
        "engine": "pie",
        "repetition": int(name.rsplit("-r", 1)[1]),
        "result": str(result_path),
        "summary": payload["summary"],
        "fire_timing": {"artifact": str(timing_path)},
    }
    run_summary, traces = summarize_run(run, derived_dir)
    records = timing_records(timing_path)
    by_event: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in records:
        by_event[str(record.get("event"))].append(record)

    requests = payload["requests"]
    process_ids = [str(request["process_id"]) for request in requests]
    if len(process_ids) != 256 or len(set(process_ids)) != 256:
        raise RuntimeError(f"{name}: expected 256 distinct measured process ids")
    request_by_process = {
        str(request["process_id"]): request
        for request in requests
    }
    epoch_ns = int(payload["summary"]["config"]["client timing epoch monotonic ns"])
    waves = {
        int(record["wave_id"]): record
        for record in by_event["scheduler_wave"]
    }

    boundary_values: dict[str, list[float]] = {
        boundary: [] for boundary in BOUNDARIES
    }
    process_delay_us: list[float] = []
    linker_delay_us: list[float] = []
    singleton_hop_us: list[float] = []
    launch_rows: list[dict[str, Any]] = []
    actor_ledger = payload["summary"]["config"].get("n10 actor ledger", {})
    session_ledger = actor_ledger.get("session", [])
    session_rows_by_process = {
        str(row["process_id"]): row
        for row in session_ledger
        if str(row.get("process_id")) in request_by_process
    }
    process_task_by_process = {
        str(row["process_id"]): row
        for row in actor_ledger.get("process_tasks", [])
        if str(row.get("process_id")) in request_by_process
    }
    linker_task_by_process = {
        str(row["process_id"]): row
        for row in actor_ledger.get("linker_tasks", [])
        if str(row.get("process_id")) in request_by_process
    }

    for process_id in process_ids:
        request = request_by_process[process_id]
        send_s = request.get("client_send_s")
        if not isinstance(send_s, (int, float)):
            raise RuntimeError(f"{name}: {process_id} lacks client send stamp")
        spawned = one_by_process(by_event, "process_spawned", process_id)
        launch = one_by_process(by_event, "process_launch", process_id)
        instantiated = one_by_process(by_event, "process_instantiated", process_id)
        guest = one_by_process(by_event, "guest_main_entered", process_id)
        admitted = one_by_process(by_event, "process_admitted", process_id)
        linker = one_by_process(by_event, "process_link_work", process_id)
        fire = first_fire_record(records, process_id)
        wave = waves[int(fire["wave_id"])]

        values = {
            "client_send": epoch_ns / 1_000.0 + float(send_s) * 1_000_000.0,
            "engine_receipt": float(spawned["spawned_us"]),
            "process_task_start": float(launch["launched_us"]),
            "prewarm_admitted": float(launch["prewarm_admitted_us"]),
            "instantiated": float(instantiated["instantiate_finished_us"]),
            "guest_main": float(guest["entered_us"]),
            "execution_admitted": float(admitted["admitted_us"]),
            "first_prep_complete": float(fire["prepared_us"]),
            "first_ready": float(fire["ready_us"]),
        }
        for boundary, value in values.items():
            boundary_values[boundary].append(value)

        process_task = process_task_by_process.get(process_id, {})
        linker_task = linker_task_by_process.get(process_id, {})
        process_delay = process_task.get("spawn_to_first_poll_us")
        linker_delay = linker_task.get("spawn_to_first_poll_us")
        linker_mailbox = linker_task.get("actor_mailbox_wait_us")
        program_hops = linker_task.get("program_hop_total_us")
        if require_actor_timing:
            if not all(
                isinstance(value, int)
                for value in (
                    process_delay,
                    linker_delay,
                    linker_mailbox,
                    program_hops,
                )
            ):
                raise RuntimeError(f"{name}: {process_id} lacks N10 task timing")
            process_delay_us.append(float(process_delay))
            linker_delay_us.append(float(linker_delay))
            singleton_hop_us.append(float(linker_mailbox + program_hops))

        session = session_rows_by_process.get(process_id)
        if require_actor_timing and session is None:
            raise RuntimeError(f"{name}: {process_id} lacks Session timing")
        launch_rows.append(
            {
                "process_id": process_id,
                "client_id": session.get("client_id") if session else None,
                "enqueued_us": session.get("enqueued_us") if session else None,
                "process_spawn_to_first_poll_us": process_delay,
                "linker_spawn_to_first_poll_us": linker_delay,
                "linker_actor_mailbox_wait_us": linker_mailbox,
                "program_hop_total_us": program_hops,
                "first_ready_us": int(values["first_ready"]),
                "first_dispatch_us": int(wave["dispatch_started_us"]),
            }
        )

    launch_rows.sort(
        key=lambda row: (
            row["enqueued_us"] is None,
            row["enqueued_us"] or 0,
            row["process_id"],
        )
    )
    for index, row in enumerate(launch_rows):
        row["launch_index"] = index
    write_csv(
        derived_dir / f"{name}.queue-growth.csv",
        [
            "launch_index",
            "process_id",
            "client_id",
            "enqueued_us",
            "process_spawn_to_first_poll_us",
            "linker_spawn_to_first_poll_us",
            "linker_actor_mailbox_wait_us",
            "program_hop_total_us",
            "first_ready_us",
            "first_dispatch_us",
        ],
        launch_rows,
    )

    spreads_ms = {
        boundary: (max(values) - min(values)) / 1_000.0
        for boundary, values in boundary_values.items()
    }
    waterfall = [
        {
            "stage": "inherited_client_send",
            "entry": None,
            "exit": "client_send",
            "spread_added_ms": spreads_ms["client_send"],
        }
    ]
    for entry, exit_ in zip(BOUNDARIES, BOUNDARIES[1:]):
        waterfall.append(
            {
                "stage": f"{entry}_to_{exit_}",
                "entry": entry,
                "exit": exit_,
                "spread_added_ms": spreads_ms[exit_] - spreads_ms[entry],
            }
        )
    residual_ms = spreads_ms["first_ready"] - sum(
        row["spread_added_ms"] for row in waterfall
    )
    waterfall.append(
        {
            "stage": "residual",
            "entry": None,
            "exit": None,
            "spread_added_ms": residual_ms,
        }
    )
    write_csv(
        derived_dir / f"{name}.waterfall.csv",
        ["stage", "entry", "exit", "spread_added_ms"],
        waterfall,
    )

    session_distributions = None
    session_sum_handle_ms = None
    installed_at_window_start = None
    client_counts: dict[str, int] = {}
    if require_actor_timing:
        if len(session_rows_by_process) != 256:
            raise RuntimeError(
                f"{name}: expected 256 measured Session rows, "
                f"found {len(session_rows_by_process)}"
            )
        sessions = list(session_rows_by_process.values())
        metrics_us = {
            "mailbox_wait": [
                delta_us(row, "enqueued_us", "handle_started_us")
                for row in sessions
            ],
            "handle_occupancy": [
                delta_us(row, "handle_started_us", "handle_finished_us")
                for row in sessions
            ],
            "parse": [
                delta_us(row, "handle_started_us", "parse_finished_us")
                for row in sessions
            ],
            "installed_guard": [
                delta_us(row, "parse_finished_us", "spawn_started_us")
                for row in sessions
            ],
            "spawn": [
                delta_us(row, "spawn_started_us", "spawn_returned_us")
                for row in sessions
            ],
            "respond": [
                delta_us(row, "response_started_us", "handle_finished_us")
                for row in sessions
            ],
        }
        session_distributions = {
            metric: distribution_ms(values)
            for metric, values in metrics_us.items()
        }
        session_sum_handle_ms = sum(metrics_us["handle_occupancy"]) / 1_000.0
        installed_at_window_start = all(
            row.get("installed_before_launch") is True
            for row in sessions
        )
        client_counts = {
            str(client_id): count
            for client_id, count in Counter(
                int(row["client_id"]) for row in sessions
            ).items()
        }

    n5 = run_summary["n5_steady"]
    steady_waves = [
        row
        for row in by_event["scheduler_wave"]
        if n5["start_s"]
        <= (int(row["dispatch_started_us"]) * 1_000 - epoch_ns)
        / 1_000_000_000.0
        < n5["end_s"]
    ]
    if not steady_waves:
        raise RuntimeError(f"{name}: no steady waves")
    config = payload["summary"]["config"]
    output_match = FIRST_OUTPUT_RE.search(log_path.read_text(errors="replace"))
    stage_added = {
        row["stage"]: row["spread_added_ms"]
        for row in waterfall
    }
    return {
        "name": name,
        "whole_tok_per_s": float(payload["summary"]["output_tok_per_s"]),
        "steady_tok_per_s": float(n5["aggregate_tok_per_s"]),
        "steady_missing_per_wave": statistics.fmean(
            float(row["missing_pipelines"]) for row in steady_waves
        ),
        "steady_deferred_per_wave": statistics.fmean(
            float(row["deferred_pipelines"]) for row in steady_waves
        ),
        "steady_depth_capped_per_wave": statistics.fmean(
            float(row["depth_capped_pipelines"]) for row in steady_waves
        ),
        "absolute_demotions": int(
            config["default.fire.quorum.straggler_demotions"]
        ),
        "embedded_engine_sha256": config["embedded engine sha256"],
        "first_request_sha256_prefix": (
            output_match.group(1) if output_match else None
        ),
        "launch_connections": int(config["launch connections"]),
        "spreads_ms": spreads_ms,
        "waterfall_added_ms": stage_added,
        "waterfall_residual_ms": residual_ms,
        "session_distributions_ms": session_distributions,
        "session_sum_handle_occupancy_ms": session_sum_handle_ms,
        "program_installed_at_window_start": installed_at_window_start,
        "measured_launches_by_client_id": client_counts,
        "process_spawn_to_first_poll_ms": (
            distribution_ms(process_delay_us) if process_delay_us else None
        ),
        "linker_spawn_to_first_poll_ms": (
            distribution_ms(linker_delay_us) if linker_delay_us else None
        ),
        "singleton_hop_total_ms": (
            distribution_ms(singleton_hop_us) if singleton_hop_us else None
        ),
        "queue_growth_csv": str(derived_dir / f"{name}.queue-growth.csv"),
        "waterfall_csv": str(derived_dir / f"{name}.waterfall.csv"),
    }


def median_field(rows: list[dict[str, Any]], field: str) -> float:
    return statistics.median(float(row[field]) for row in rows)


def aggregate_arm(rows: list[dict[str, Any]]) -> dict[str, Any]:
    median_ready_ms = statistics.median(
        float(row["spreads_ms"]["first_ready"]) for row in rows
    )
    headline = min(
        rows,
        key=lambda row: abs(
            float(row["spreads_ms"]["first_ready"]) - median_ready_ms
        ),
    )
    result: dict[str, Any] = {
        field: median_field(rows, field)
        for field in (
            "whole_tok_per_s",
            "steady_tok_per_s",
            "steady_missing_per_wave",
            "steady_deferred_per_wave",
            "steady_depth_capped_per_wave",
            "absolute_demotions",
        )
    }
    result["conserving_headline_run"] = headline["name"]
    result["spreads_ms"] = headline["spreads_ms"]
    result["waterfall_added_ms"] = headline["waterfall_added_ms"]
    if rows[0]["session_distributions_ms"] is not None:
        result["session_sum_handle_occupancy_ms"] = median_field(
            rows,
            "session_sum_handle_occupancy_ms",
        )
        result["session_distributions_ms"] = {
            metric: {
                quantile: statistics.median(
                    float(row["session_distributions_ms"][metric][quantile])
                    for row in rows
                )
                for quantile in ("p50", "p90", "p99")
            }
            for metric in rows[0]["session_distributions_ms"]
        }
        for field in (
            "process_spawn_to_first_poll_ms",
            "linker_spawn_to_first_poll_ms",
            "singleton_hop_total_ms",
        ):
            result[field] = {
                quantile: statistics.median(
                    float(row[field][quantile]) for row in rows
                )
                for quantile in ("p50", "p90", "p99")
            }
        result["program_installed_at_window_start"] = all(
            row["program_installed_at_window_start"] is True
            for row in rows
        )
    result["embedded_engine_sha256es"] = sorted(
        {row["embedded_engine_sha256"] for row in rows}
    )
    result["first_request_sha256_prefixes"] = sorted(
        {
            row["first_request_sha256_prefix"]
            for row in rows
            if row["first_request_sha256_prefix"] is not None
        }
    )
    result["launch_connections"] = sorted(
        {row["launch_connections"] for row in rows}
    )
    result["max_abs_waterfall_residual_ms"] = max(
        abs(float(row["waterfall_residual_ms"])) for row in rows
    )
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", type=Path)
    parser.add_argument("--json-out", type=Path, required=True)
    args = parser.parse_args()
    derived_dir = args.json_out.parent / "derived"
    derived_dir.mkdir(parents=True, exist_ok=True)

    perturb_off = summarize_one(
        args.run_dir,
        "control-r1",
        derived_dir,
        require_actor_timing=False,
    )
    perturb_on = summarize_one(
        args.run_dir,
        "baseline-r1",
        derived_dir,
        require_actor_timing=True,
    )
    control_runs = [
        summarize_one(
            args.run_dir,
            f"control-r{repetition}",
            derived_dir,
            require_actor_timing=False,
        )
        for repetition in range(1, 4)
    ]
    sharded_run = summarize_one(
        args.run_dir,
        "sharded-r1",
        derived_dir,
        require_actor_timing=False,
    )
    birth6_run = summarize_one(
        args.run_dir,
        "birth6-r1",
        derived_dir,
        require_actor_timing=False,
    )
    arms = {
        "control": aggregate_arm(control_runs),
        "sharded_stopped_n1": aggregate_arm([sharded_run]),
        "birth6_stopped_n1": aggregate_arm([birth6_run]),
    }

    perturbation = {
        field: perturb_on[field] / perturb_off[field] - 1.0
        for field in ("whole_tok_per_s", "steady_tok_per_s")
    }
    perturbation_passed = all(abs(delta) <= 0.005 for delta in perturbation.values())

    control = arms["control"]
    sharded = arms["sharded_stopped_n1"]
    birth6 = arms["birth6_stopped_n1"]
    control_launch_receipt_ms = control["waterfall_added_ms"][
        "client_send_to_engine_receipt"
    ]
    sharding_line_ms = sharded["waterfall_added_ms"][
        "client_send_to_engine_receipt"
    ]
    sharding_compression = (
        control_launch_receipt_ms / sharding_line_ms
        if control_launch_receipt_ms > 0 and sharding_line_ms > 0
        else None
    )
    birth_ready_change = (
        control["spreads_ms"]["first_ready"]
        - birth6["spreads_ms"]["first_ready"]
    ) / control["spreads_ms"]["first_ready"]
    missing_stop_threshold = 2.0 * 7.743243243243243

    output = {
        "schema": 1,
        "status": "partial: actor observer void; E-A3 and E-A4 stopped at n=1",
        "provenance": {
            "predictions_commit": "80761283",
            "diagnostic_source_commit": "afc9e108",
            "embedded_engine_sha256": control["embedded_engine_sha256es"][0],
            "source_clean_before_arms": True,
            "shape": "Qwen3-0.6B, RTX 4090, c0/256 + 2 warmup, 128 output tokens, depth2, workers16, prewarm64",
        },
        "perturbation_gate": {
            "off": perturb_off,
            "on": perturb_on,
            "delta_fraction": perturbation,
            "threshold_fraction": 0.005,
            "passed": perturbation_passed,
            "actor_measurements_admissible": False,
        },
        "runs": {
            "control": control_runs,
            "sharded": [sharded_run],
            "birth6": [birth6_run],
        },
        "arms": arms,
        "verdicts": {
            "H1": {
                "verdict": "VOID: perturbation gate failed",
                "decision_rule_applied": False,
            },
            "H2": {
                "verdict": "VOID: perturbation gate failed",
                "decision_rule_applied": False,
            },
            "H3": {
                "verdict": "VOID: perturbation gate failed",
                "decision_rule_applied": False,
            },
            "E-A3": {
                "verdict": "STOPPED AT N=1: missing stop rule",
                "promoted": False,
                "missing_per_wave": sharded_run["steady_missing_per_wave"],
                "stop_threshold": missing_stop_threshold,
                "launch_to_receipt_compression": sharding_compression,
                "predicted_minimum_compression": 4.0,
                "saved_launch_to_receipt_ms": control_launch_receipt_ms
                - sharding_line_ms,
                "receipt_to_task_start_reappearance_ms": sharded[
                    "waterfall_added_ms"
                ]["engine_receipt_to_process_task_start"]
                - control["waterfall_added_ms"][
                    "engine_receipt_to_process_task_start"
                ],
                "first_ready_span_change_ms": sharded["spreads_ms"][
                    "first_ready"
                ]
                - control["spreads_ms"]["first_ready"],
            },
            "E-A4": {
                "verdict": "STOPPED AT N=1: missing stop rule",
                "promoted": False,
                "missing_per_wave": birth6_run["steady_missing_per_wave"],
                "stop_threshold": missing_stop_threshold,
                "first_ready_span_change_fraction": birth_ready_change,
                "steady_change_fraction": birth6["steady_tok_per_s"]
                / control["steady_tok_per_s"]
                - 1.0,
                "missing_change": birth6["steady_missing_per_wave"]
                - control["steady_missing_per_wave"],
            },
        },
        "process_actor_task": {
            "measured": False,
            "reason": "Process actor creation uses generic service.rs; E-A2 authorized skipping rather than perturbing every service.",
        },
        "code_notes_only": {
            "linker_preinstantiate": "The full WasmLinker is built before an InstancePre cache hit can help; PIE_LINKER_PREINSTANTIATE defaults off. No flag arm was run.",
            "program_install": "Install is inline in ProgramService. All measured Session rows must report installed_before_launch=true.",
        },
    }
    args.json_out.write_text(json.dumps(output, indent=2) + "\n")


if __name__ == "__main__":
    main()
