#!/usr/bin/env python3
"""Build a conserved detailed ramp state ledger for the reviewed engine."""

from __future__ import annotations

import csv
import json
import statistics
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from analyze_gap_ledger import intersection_s, summarize_run, timing_records, Window


ROOT = Path(__file__).resolve().parents[1]
ARTIFACTS = ROOT / "profiling-artifacts" / "kv-redesign-ramp-profile"
ARMS = ARTIFACTS / "arms"
DERIVED = ARTIFACTS / "derived"


def percentile(values: list[float], q: float) -> float:
    selected = sorted(values)
    position = (len(selected) - 1) * q
    lower = int(position)
    upper = min(lower + 1, len(selected) - 1)
    fraction = position - lower
    return selected[lower] * (1 - fraction) + selected[upper] * fraction


def distribution(values: list[float]) -> dict[str, float]:
    return {
        "mean_ms": statistics.fmean(values) * 1e3,
        "p50_ms": statistics.median(values) * 1e3,
        "p95_ms": percentile(values, 0.95) * 1e3,
        "max_ms": max(values) * 1e3,
    }


def one(records: dict[str, list[dict[str, Any]]], event: str, pid: str) -> dict[str, Any]:
    selected = [row for row in records[event] if str(row.get("process_id")) == pid]
    if len(selected) != 1:
        raise RuntimeError(f"{pid}: expected one {event}, found {len(selected)}")
    return selected[0]


def main() -> None:
    DERIVED.mkdir(parents=True, exist_ok=True)
    run_reports = []
    for repetition in range(1, 4):
        result = ARMS / f"ramp-r{repetition}.json"
        log = ARMS / f"ramp-r{repetition}.log"
        timing = DERIVED / f"ramp-r{repetition}.fire-timing.ndjson"
        timing.write_text(
            "\n".join(
                line.split("[pie-fire-timing] ", 1)[1]
                for line in log.read_text(errors="replace").splitlines()
                if "[pie-fire-timing] " in line
            )
            + "\n"
        )
        payload = json.loads(result.read_text())
        run = {
            "engine": "pie",
            "repetition": repetition,
            "result": str(result),
            "summary": payload["summary"],
            "fire_timing": {"artifact": str(timing)},
        }
        summary, traces = summarize_run(run, DERIVED)
        ramp_row = next(row for row in summary["windows"] if row["name"] == "ramp")
        ramp = Window("ramp", float(ramp_row["start_s"]), float(ramp_row["end_s"]))
        epoch_ns = int(payload["summary"]["config"]["client timing epoch monotonic ns"])

        def client_s(engine_us: int | float) -> float:
            return (float(engine_us) * 1_000 - epoch_ns) / 1e9

        records = timing_records(timing)
        by_event: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for record in records:
            by_event[str(record.get("event"))].append(record)
        waves = {
            int(record["wave_id"]): record
            for record in by_event["scheduler_wave"]
        }
        settled = {
            int(record["wave_id"]): record
            for record in by_event["cuda_settled"]
        }
        requests = {
            str(request["process_id"]): request
            for request in payload["requests"]
        }
        trace_by_pid = {trace.process_id: trace for trace in traces}
        state_lane_seconds: Counter[str] = Counter()
        state_durations: dict[str, list[float]] = defaultdict(list)
        timeline_rows = []
        prefill_binds = []
        decode_binds = []
        prefill_prepares = []
        decode_prepares = []
        settle_after_token = []
        point_values: dict[str, list[float]] = defaultdict(list)

        for pid, request in requests.items():
            trace = trace_by_pid[pid]
            spawn = one(by_event, "process_spawned", pid)
            launch = one(by_event, "process_launch", pid)
            instantiated = one(by_event, "process_instantiated", pid)
            guest = one(by_event, "guest_main_entered", pid)
            admitted = one(by_event, "process_admitted", pid)
            binds = sorted(
                (
                    row
                    for row in by_event["forward_pass_bound"]
                    if str(row.get("process_id")) == pid
                ),
                key=lambda row: int(row["bind_started_us"]),
            )
            prepares = sorted(
                (
                    row
                    for row in by_event["inline_kv_prepare"]
                    if str(row.get("process_id")) == pid
                ),
                key=lambda row: int(row["prepare_started_us"]),
            )
            if len(binds) != 2 or len(prepares) != 2:
                raise RuntimeError(
                    f"{pid}: expected two binds/prepares, got {len(binds)}/{len(prepares)}"
                )
            fires = sorted(
                (
                    row
                    for row in by_event["scheduler_fire"]
                    if str(row.get("process_id")) == pid
                    and row.get("outcome") == "committed"
                ),
                key=lambda row: int(row["submitted_us"]),
            )
            first_fire = fires[0]
            first_wave = waves[int(first_fire["wave_id"])]
            first_settle = settled[int(first_fire["wave_id"])]
            prefill_bind, decode_bind = binds
            prefill_prepare, decode_prepare = prepares
            prefill_binds.append(prefill_bind)
            decode_binds.append(decode_bind)
            prefill_prepares.append(float(prefill_prepare["prepare_us"]) / 1e6)
            decode_prepares.append(float(decode_prepare["prepare_us"]) / 1e6)
            settle_s = (
                int(first_settle["settled_monotonic_ns"]) - epoch_ns
            ) / 1e9
            settle_after_token.append(settle_s - trace.active_start_s)

            points = [
                ("campaign_start", 0.0),
                ("client_send", float(request["client_send_s"])),
                ("process_received", client_s(spawn["spawned_us"])),
                ("process_task_started", client_s(launch["launched_us"])),
                ("prewarm_admitted", client_s(launch["prewarm_admitted_us"])),
                (
                    "instantiate_started",
                    client_s(instantiated["instantiate_started_us"]),
                ),
                (
                    "instantiated",
                    client_s(instantiated["instantiate_finished_us"]),
                ),
                ("guest_main", client_s(guest["entered_us"])),
                ("execution_admitted", client_s(admitted["admitted_us"])),
                (
                    "prefill_bind_started",
                    client_s(prefill_bind["bind_started_us"]),
                ),
                (
                    "prefill_bind_finished",
                    client_s(prefill_bind["bind_finished_us"]),
                ),
                (
                    "prefill_prepare_started",
                    client_s(prefill_prepare["prepare_started_us"]),
                ),
                (
                    "prefill_prepare_finished",
                    client_s(prefill_prepare["prepared_us"]),
                ),
                ("first_fire_submitted", client_s(first_fire["submitted_us"])),
                ("first_fire_enqueued", client_s(first_fire["enqueued_us"])),
                ("first_ready", client_s(first_fire["ready_us"])),
                (
                    "first_wave_dispatch",
                    client_s(first_wave["dispatch_started_us"]),
                ),
                ("client_first_token", trace.active_start_s),
            ]
            for (left_name, left), (right_name, right) in zip(points, points[1:]):
                if right < left:
                    raise RuntimeError(
                        f"{pid}: {left_name}={left:.6f} after {right_name}={right:.6f}"
                    )
                state = f"{left_name}_to_{right_name}"
                duration = right - left
                state_durations[state].append(duration)
                state_lane_seconds[state] += intersection_s(left, right, ramp)
            for name, value in points:
                point_values[name].append(value)
            timeline_rows.append({"process_id": pid, **dict(points)})

        timeline = DERIVED / f"ramp-r{repetition}.ramp-timelines.csv"
        with timeline.open("w", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(timeline_rows[0]))
            writer.writeheader()
            writer.writerows(timeline_rows)

        layer1 = float(ramp_row["occupancy_deficit_lane_seconds"])
        layer2 = sum(state_lane_seconds.values())
        state_rows = {
            state: {
                "lane_seconds": lane_seconds,
                "fraction_of_ramp_deficit": lane_seconds / layer1,
                **distribution(state_durations[state]),
            }
            for state, lane_seconds in state_lane_seconds.items()
        }
        bind_fields = (
            "bind_us",
            "program_compile_us",
            "bind_validate_us",
            "channel_register_us",
            "driver_bind_us",
            "bind_finalize_us",
        )
        bind_summary = {}
        for label, rows in (("prefill", prefill_binds), ("decode", decode_binds)):
            bind_summary[label] = {
                field: {
                    "p50_us": statistics.median(float(row[field]) for row in rows),
                    "p95_us": percentile([float(row[field]) for row in rows], 0.95),
                    "max_us": max(float(row[field]) for row in rows),
                }
                for field in bind_fields
            }
        bind_summary["prefill"]["cohort_span_ms"] = (
            max(point_values["prefill_bind_finished"])
            - min(point_values["prefill_bind_finished"])
        ) * 1e3
        bind_summary["decode"]["cohort_span_ms"] = (
            max(client_s(row["bind_finished_us"]) for row in decode_binds)
            - min(client_s(row["bind_finished_us"]) for row in decode_binds)
        ) * 1e3

        register_bind_controls = [
            row
            for row in by_event["control_dispatched"]
            if row.get("kind") == "register_channels_bind"
            and 0.0 <= client_s(row["started_us"]) <= ramp.end_s
        ]
        ramp_waves = [
            row
            for row in by_event["scheduler_wave"]
            if 0.0 <= client_s(row["dispatch_started_us"]) <= ramp.end_s
        ]
        run_reports.append(
            {
                "wall_s": float(summary["wall_s"]),
                "ramp_end_s": ramp.end_s,
                "ramp_deficit_lane_seconds": layer1,
                "state_total_lane_seconds": layer2,
                "residual_lane_seconds": layer1 - layer2,
                "residual_fraction": abs(layer1 - layer2) / layer1,
                "states": state_rows,
                "binds": bind_summary,
                "prepare": {
                    "prefill": distribution(prefill_prepares),
                    "decode": distribution(decode_prepares),
                    "driver_settle_minus_first_token": distribution(
                        settle_after_token
                    ),
                },
                "cohort_spans_ms": {
                    name: (max(values) - min(values)) * 1e3
                    for name, values in point_values.items()
                },
                "register_bind_control": {
                    "count_in_ramp": len(register_bind_controls),
                    "occupancy_p50_us": statistics.median(
                        float(row["occupancy_us"])
                        for row in register_bind_controls
                    ),
                    "occupancy_p95_us": percentile(
                        [
                            float(row["occupancy_us"])
                            for row in register_bind_controls
                        ],
                        0.95,
                    ),
                    "occupancy_total_ms": sum(
                        float(row["occupancy_us"])
                        for row in register_bind_controls
                    )
                    / 1e3,
                },
                "ramp_wave_summary": {
                    "count": len(ramp_waves),
                    "batch_p50": statistics.median(
                        float(row["batch_size"]) for row in ramp_waves
                    ),
                    "batch_max": max(
                        int(row["batch_size"]) for row in ramp_waves
                    ),
                    "deferred_total": sum(
                        int(row["deferred_pipelines"]) for row in ramp_waves
                    ),
                    "missing_total": sum(
                        int(row["missing_pipelines"]) for row in ramp_waves
                    ),
                },
                "ramp_waves": [
                    {
                        key: row[key]
                        for key in (
                            "dispatch_started_us",
                            "batch_size",
                            "tokens",
                            "active_pipelines",
                            "missing_pipelines",
                            "deferred_pipelines",
                            "driver_submit_us",
                            "native_inflight_us",
                        )
                    }
                    for row in ramp_waves
                ],
            }
        )

    states = sorted(run_reports[0]["states"])
    state_medians = {
        state: {
            key: statistics.median(
                float(run["states"][state][key]) for run in run_reports
            )
            for key in (
                "lane_seconds",
                "fraction_of_ramp_deficit",
                "mean_ms",
                "p50_ms",
                "p95_ms",
                "max_ms",
            )
        }
        for state in states
    }
    ranked = sorted(
        state_medians.items(),
        key=lambda item: item[1]["lane_seconds"],
        reverse=True,
    )
    report = {
        "schema": 1,
        "date": "2026-07-19",
        "round": "Reviewed-final ramp root-cause profile",
        "status": "COMPLETED",
        "engine_sha256": "87447fb8571dc012c1a3934f9ea3dcbf9b6b0d4126955247abbb023734efd35a",
        "perturbation_delta": (
            json.loads((ARMS / "ramp-r1.json").read_text())["summary"][
                "output_tok_per_s"
            ]
            / json.loads((ARMS / "ledger-control.json").read_text())["summary"][
                "output_tok_per_s"
            ]
            - 1.0
        ),
        "runs": run_reports,
        "medians": {
            "ramp_end_ms": statistics.median(
                run["ramp_end_s"] for run in run_reports
            )
            * 1e3,
            "ramp_deficit_lane_seconds": statistics.median(
                run["ramp_deficit_lane_seconds"] for run in run_reports
            ),
            "residual_fraction": statistics.median(
                run["residual_fraction"] for run in run_reports
            ),
            "states_ranked": [
                {"state": state, **values} for state, values in ranked
            ],
            "binds": {
                label: {
                    "stages": {
                        field: {
                            key: statistics.median(
                                run["binds"][label][field][key]
                                for run in run_reports
                            )
                            for key in ("p50_us", "p95_us", "max_us")
                        }
                        for field in (
                            "bind_us",
                            "program_compile_us",
                            "bind_validate_us",
                            "channel_register_us",
                            "driver_bind_us",
                            "bind_finalize_us",
                        )
                    },
                    "cohort_span_ms": statistics.median(
                        run["binds"][label]["cohort_span_ms"]
                        for run in run_reports
                    ),
                }
                for label in ("prefill", "decode")
            },
            "prepare": {
                label: {
                    key: statistics.median(
                        run["prepare"][label][key] for run in run_reports
                    )
                    for key in ("mean_ms", "p50_ms", "p95_ms", "max_ms")
                }
                for label in ("prefill", "decode")
            },
            "register_bind_control": {
                key: statistics.median(
                    run["register_bind_control"][key]
                    for run in run_reports
                )
                for key in (
                    "count_in_ramp",
                    "occupancy_p50_us",
                    "occupancy_p95_us",
                    "occupancy_total_ms",
                )
            },
            "ramp_waves": {
                key: statistics.median(
                    run["ramp_wave_summary"][key] for run in run_reports
                )
                for key in (
                    "count",
                    "batch_p50",
                    "batch_max",
                    "deferred_total",
                    "missing_total",
                )
            },
        },
        "verdict": "RAMP_DOMINATED_BY_FLEET_ASSEMBLY_AND_READY_TO_DISPATCH_NOT_KV_PREP",
    }
    (ARTIFACTS / "final-report.json").write_text(
        json.dumps(report, indent=2) + "\n"
    )
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
