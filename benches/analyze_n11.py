#!/usr/bin/env python3
"""Analyze N11 fire-timing and singleton addenda."""

from __future__ import annotations

import argparse
import csv
import json
import math
import statistics
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable


ARMS = ("A", "B", "C", "D")
BOUNDARIES = (
    "received",
    "task_start",
    "prewarm_admitted",
    "instantiated",
    "guest_main",
    "execution_admitted",
    "prep_complete",
    "ready",
    "dispatch",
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


def records(path: Path) -> list[dict[str, Any]]:
    return [
        json.loads(line)
        for line in path.read_text().splitlines()
        if line
    ]


def write_csv(
    path: Path,
    fieldnames: list[str],
    rows: Iterable[dict[str, Any]],
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(
            stream,
            fieldnames=fieldnames,
            lineterminator="\n",
        )
        writer.writeheader()
        writer.writerows(rows)


def first_fire(
    all_records: list[dict[str, Any]],
    process_id: str,
) -> dict[str, Any]:
    selected = [
        row
        for row in all_records
        if row.get("event") == "scheduler_fire"
        and str(row.get("process_id")) == process_id
        and row.get("outcome") == "committed"
    ]
    if not selected:
        raise RuntimeError(f"{process_id}: first fire missing")
    return min(selected, key=lambda row: int(row["submitted_us"]))


def engine_waterfall(
    payload: dict[str, Any],
    all_records: list[dict[str, Any]],
) -> dict[str, Any] | None:
    request_ids = [
        str(row["process_id"])
        for row in payload["requests"]
        if isinstance(row.get("process_id"), str)
    ]
    if len(request_ids) != 256:
        return None
    by_event: dict[str, dict[str, dict[str, Any]]] = {}
    for event in (
        "process_spawned",
        "process_launch",
        "process_instantiated",
        "guest_main_entered",
        "process_admitted",
    ):
        by_event[event] = {
            str(row["process_id"]): row
            for row in all_records
            if row.get("event") == event
            and str(row.get("process_id")) in request_ids
        }
        if len(by_event[event]) != 256:
            return None
    waves = {
        int(row["wave_id"]): row
        for row in all_records
        if row.get("event") == "scheduler_wave"
    }
    values: dict[str, list[float]] = defaultdict(list)
    for process_id in request_ids:
        launch = by_event["process_launch"][process_id]
        instantiated = by_event["process_instantiated"][process_id]
        fire = first_fire(all_records, process_id)
        wave = waves[int(fire["wave_id"])]
        points = {
            "received": float(
                by_event["process_spawned"][process_id]["spawned_us"]
            ),
            "task_start": float(launch["launched_us"]),
            "prewarm_admitted": float(launch["prewarm_admitted_us"]),
            "instantiated": float(instantiated["instantiate_finished_us"]),
            "guest_main": float(
                by_event["guest_main_entered"][process_id]["entered_us"]
            ),
            "execution_admitted": float(
                by_event["process_admitted"][process_id]["admitted_us"]
            ),
            "prep_complete": float(fire["prepared_us"]),
            "ready": float(fire["ready_us"]),
            "dispatch": float(wave["dispatch_started_us"]),
        }
        for name, value in points.items():
            values[name].append(value)
    spans = {
        name: (max(points) - min(points)) / 1_000
        for name, points in values.items()
    }
    waterfall = [
        {
            "stage": f"{left}_to_{right}",
            "spread_added_ms": spans[right] - spans[left],
        }
        for left, right in zip(BOUNDARIES, BOUNDARIES[1:])
    ]
    return {
        "spans_ms": spans,
        "spread_added_ms": {
            row["stage"]: row["spread_added_ms"] for row in waterfall
        },
        "ready_to_dispatch_ms": spans["dispatch"] - spans["ready"],
        "residual_ms": spans["dispatch"]
        - spans["received"]
        - sum(row["spread_added_ms"] for row in waterfall),
    }


def worker_states(path: Path) -> dict[str, Any]:
    rows = list(csv.DictReader(path.open()))
    workers = [row for row in rows if row["group"] == "tokio_workers"]
    states = Counter(row["state"] for row in workers)
    sleeping = [row for row in workers if row["state"] in ("S", "D")]
    wchans = Counter(row["wchan"] for row in sleeping)
    filesystem = sum(
        count
        for name, count in wchans.items()
        if any(
            token in name.lower()
            for token in (
                "inode",
                "mkdir",
                "rwsem",
                "vfs",
                "ext4",
                "xfs",
                "dentry",
                "path_",
            )
        )
    )
    return {
        "samples": len(workers),
        "state_fraction": {
            state: count / len(workers)
            for state, count in sorted(states.items())
        },
        "top_sleep_wchans": [
            {"wchan": name, "samples": count}
            for name, count in wchans.most_common(12)
        ],
        "filesystem_sleep_fraction": (
            filesystem / len(sleeping) if sleeping else 0.0
        ),
    }


def timestamp_us(row: dict[str, Any]) -> int | None:
    if isinstance(row.get("settled_monotonic_ns"), int):
        return int(row["settled_monotonic_ns"]) // 1_000
    for field in (
        "at_us",
        "dispatch_started_us",
        "submitted_us",
        "started_us",
        "instantiate_started_us",
        "link_started_us",
        "admitted_us",
        "entered_us",
        "spawned_us",
        "launched_us",
    ):
        if isinstance(row.get(field), int):
            return int(row[field])
    return None


def event_overlay(
    all_records: list[dict[str, Any]],
    epoch_ns: int,
    thread_path: Path,
    output: Path,
) -> dict[str, Any]:
    event_counts = Counter()
    for row in all_records:
        at_us = timestamp_us(row)
        if at_us is None:
            continue
        relative_ms = (at_us * 1_000 - epoch_ns) / 1_000_000
        if 0 <= relative_ms < 300:
            event_counts[int(relative_ms // 10)] += 1
    threads = list(csv.DictReader(thread_path.open()))
    output_rows = []
    for bucket in range(30):
        workers = [
            row
            for row in threads
            if row["group"] == "tokio_workers"
            and int(row["sample"]) == bucket + 1
        ]
        states = Counter(row["state"] for row in workers)
        sleeping = [row for row in workers if row["state"] in ("S", "D")]
        wchans = Counter(row["wchan"] for row in sleeping)
        output_rows.append(
            {
                "start_ms": bucket * 10,
                "end_ms": (bucket + 1) * 10,
                "state_R_fraction": states["R"] / len(workers),
                "state_S_fraction": states["S"] / len(workers),
                "state_D_fraction": states["D"] / len(workers),
                "top_sleep_wchan": (
                    wchans.most_common(1)[0][0] if wchans else ""
                ),
                "timing_events": event_counts[bucket],
                "timing_events_per_s": event_counts[bucket] * 100,
            }
        )
    write_csv(output, list(output_rows[0]), output_rows)
    return {
        "csv": str(output),
        "events_0_300ms": sum(event_counts.values()),
        "peak_events_per_10ms": max(event_counts.values(), default=0),
    }


def roundtrip_summary(payload: dict[str, Any]) -> dict[str, Any]:
    rows = payload["summary"]["config"]["n11 roundtrip ledger"]
    process = [row for row in rows if row["kind"] == "process_poll"]
    program = [row for row in rows if row["kind"] == "program_lookup"]
    sends = [row for row in rows if row["kind"] == "session_send"]
    process_ids = {str(row["process_id"]) for row in payload["requests"]}
    process = [
        row for row in process if str(row["process_id"]) in process_ids
    ]
    program = [
        row for row in program if str(row["process_id"]) in process_ids
    ]
    first_spawn = min(int(row["spawn_us"]) for row in process)
    measured_sends = [
        row for row in sends if int(row["started_us"]) >= first_spawn
    ]
    component_ms = [
        (
            int(row["component_received_us"])
            - int(row["component_send_us"])
        )
        / 1_000
        for row in program
    ]
    manifest_ms = [
        (
            int(row["manifest_received_us"])
            - int(row["manifest_send_us"])
        )
        / 1_000
        for row in program
    ]
    poll_ms = [
        (int(row["first_poll_us"]) - int(row["spawn_us"])) / 1_000
        for row in process
    ]
    send_us = [
        int(row["finished_us"]) - int(row["started_us"])
        for row in measured_sends
    ]
    message_kinds = Counter(
        (
            row["message_kind"],
            row.get("event_kind"),
        )
        for row in measured_sends
    )
    launch_responses = [
        row
        for row in measured_sends
        if row["message_kind"] == "response"
    ]
    launch_send_us = [
        int(row["finished_us"]) - int(row["started_us"])
        for row in launch_responses
    ]
    return {
        "rows": len(rows),
        "measured_process_rows": len(process),
        "measured_program_rows": len(program),
        "measured_send_rows": len(measured_sends),
        "component_roundtrip_ms": distribution(component_ms),
        "manifest_roundtrip_ms": distribution(manifest_ms),
        "spawn_to_first_poll_ms": distribution(poll_ms),
        "session_send_us": distribution(send_us),
        "launch_response_send_us": distribution(launch_send_us),
        "launch_response_total_await_ms": sum(launch_send_us) / 1_000,
        "minimum_capacity_before_send": min(
            int(row["capacity_before"]) for row in measured_sends
        ),
        "maximum_outbox_depth_before_send": max(
            1_000 - int(row["capacity_before"])
            for row in measured_sends
        ),
        "message_counts": [
            {
                "message_kind": key[0],
                "event_kind": key[1],
                "count": count,
            }
            for key, count in sorted(
                message_kinds.items(),
                key=lambda item: (item[0][0], item[0][1] or ""),
            )
        ],
    }


def analyze_run(
    root: Path,
    arm: str,
    repetition: int,
    output_dir: Path,
) -> dict[str, Any]:
    result_path = root / arm / f"{arm}-r{repetition}.json"
    timing_path = root / arm / f"{arm}-r{repetition}.fire-timing.ndjson"
    payload = json.loads(result_path.read_text())
    all_records = records(timing_path)
    summary = payload["summary"]
    config = summary["config"]
    epoch_ns = int(config["client timing epoch monotonic ns"])
    wall_s = float(summary["wall_s"])
    steady_start_us = epoch_ns / 1_000 + wall_s * 0.30 * 1_000_000
    steady_end_us = epoch_ns / 1_000 + wall_s * 0.70 * 1_000_000
    waves = [
        row
        for row in all_records
        if row.get("event") == "scheduler_wave"
        and steady_start_us
        <= float(row["dispatch_started_us"])
        < steady_end_us
    ]
    cuda = sorted(
        [
            row
            for row in all_records
            if row.get("event") == "cuda_settled"
            and isinstance(row.get("settled_monotonic_ns"), int)
            and int(row["settled_monotonic_ns"]) >= epoch_ns
        ],
        key=lambda row: int(row["settled_monotonic_ns"]),
    )
    curve = [
        {
            "t_ms": (
                int(row["settled_monotonic_ns"]) - epoch_ns
            )
            / 1_000_000,
            "fire_count": int(row["fire_count"]),
            "wave_id": int(row["wave_id"]),
        }
        for row in cuda
    ]
    curve_path = output_dir / f"{arm}-r{repetition}.device-curve.csv"
    write_csv(curve_path, ["t_ms", "fire_count", "wave_id"], curve)
    first_full = next(
        (row for row in curve if row["fire_count"] >= 256),
        None,
    )
    sustained = None
    for index in range(len(curve) - 2):
        if all(
            row["fire_count"] >= 250
            for row in curve[index : index + 3]
        ):
            sustained = curve[index]
            break
    worker_path = root / arm / f"{arm}-r{repetition}.threads.csv"
    row = {
        "arm": arm,
        "repetition": repetition,
        "whole_tok_per_s": float(summary["output_tok_per_s"]),
        "steady_tok_per_s": sum(
            int(wave["batch_size"]) for wave in waves
        )
        / (wall_s * 0.40),
        "steady_missing_per_wave": statistics.fmean(
            float(wave["missing_pipelines"]) for wave in waves
        ),
        "steady_deferred_per_wave": statistics.fmean(
            float(wave["deferred_pipelines"]) for wave in waves
        ),
        "steady_depth_capped_per_wave": statistics.fmean(
            float(wave["depth_capped_pipelines"]) for wave in waves
        ),
        "absolute_demotions": int(
            config["default.fire.quorum.straggler_demotions"]
        ),
        "device_first_full_ms": (
            first_full["t_ms"] if first_full else None
        ),
        "device_sustained_full_ms": (
            sustained["t_ms"] if sustained else None
        ),
        "device_curve_csv": str(curve_path),
        "worker_states": worker_states(worker_path),
        "engine_waterfall": (
            engine_waterfall(payload, all_records)
            if arm in ("B", "C")
            else None
        ),
        "roundtrip": (
            roundtrip_summary(payload) if arm == "D" else None
        ),
        "embedded_engine_sha256": config["embedded engine sha256"],
    }
    if arm in ("B", "C"):
        row["event_overlay"] = event_overlay(
            all_records,
            epoch_ns,
            worker_path,
            output_dir / f"{arm}-r{repetition}.event-overlay.csv",
        )
    return row


def arm_median(rows: list[dict[str, Any]]) -> dict[str, Any]:
    scalar_fields = (
        "whole_tok_per_s",
        "steady_tok_per_s",
        "steady_missing_per_wave",
        "steady_deferred_per_wave",
        "steady_depth_capped_per_wave",
        "absolute_demotions",
        "device_first_full_ms",
        "device_sustained_full_ms",
    )
    return {
        field: statistics.median(
            float(row[field])
            for row in rows
            if row[field] is not None
        )
        for field in scalar_fields
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("arm_root", type=Path)
    parser.add_argument("--singleton-reanalysis", type=Path, required=True)
    parser.add_argument("--bisect", type=Path, required=True)
    parser.add_argument("--offcpu-stacks", type=Path, required=True)
    parser.add_argument("--bcc-offcpu-summary", type=Path)
    parser.add_argument("--json-out", type=Path, required=True)
    args = parser.parse_args()
    output_dir = args.json_out.parent / "derived"
    output_dir.mkdir(parents=True, exist_ok=True)
    runs = [
        analyze_run(
            args.arm_root,
            arm,
            repetition,
            output_dir,
        )
        for arm in ARMS
        for repetition in range(1, 4)
    ]
    by_arm = {
        arm: [row for row in runs if row["arm"] == arm]
        for arm in ARMS
    }
    medians = {
        arm: arm_median(rows) for arm, rows in by_arm.items()
    }
    envelope_ratio = (
        medians["A"]["device_first_full_ms"]
        / medians["B"]["device_first_full_ms"]
    )
    d_gate = {
        field: medians["D"][field] / medians["A"][field] - 1.0
        for field in ("whole_tok_per_s", "steady_tok_per_s")
    }
    d_admissible = all(abs(value) <= 0.005 for value in d_gate.values())
    d_roundtrips = {
        field: {
            quantile: statistics.median(
                row["roundtrip"][field][quantile]
                for row in by_arm["D"]
            )
            for quantile in ("p50", "p90", "p99", "max", "mean")
        }
        for field in (
            "component_roundtrip_ms",
            "manifest_roundtrip_ms",
            "spawn_to_first_poll_ms",
            "session_send_us",
            "launch_response_send_us",
        )
    }
    singleton = json.loads(args.singleton_reanalysis.read_text())
    bisect = json.loads(args.bisect.read_text())
    s2_ctx = [
        {"repetition": 1, "p99_ms": 0.0100, "max_ms": 0.014},
        {"repetition": 2, "p99_ms": 0.01045, "max_ms": 0.019},
        {"repetition": 3, "p99_ms": 0.0080, "max_ms": 0.020},
    ]
    s2_fs_fraction = statistics.median(
        row["worker_states"]["filesystem_sleep_fraction"]
        for row in by_arm["A"]
    )
    s1_p99 = d_roundtrips["session_send_us"]["p99"]
    d_component_p90 = d_roundtrips["component_roundtrip_ms"]["p90"]
    d_manifest_p90 = d_roundtrips["manifest_roundtrip_ms"]["p90"]
    offcpu_rows = list(csv.DictReader(args.offcpu_stacks.open()))
    offcpu_errors = Counter(row["error"] for row in offcpu_rows)
    offcpu_wchans = Counter(row["wchan"] for row in offcpu_rows)
    bcc_offcpu = (
        json.loads(args.bcc_offcpu_summary.read_text())
        if args.bcc_offcpu_summary is not None
        else None
    )
    output = {
        "schema": 1,
        "status": "complete-under-operator-stop-override",
        "provenance": {
            "behavioral_base": "dd87bef6443fb06c6917a587d8856d4dcf067208",
            "predictions_commit": "58da1a4b",
            "addendum2_commit": "a6306de1",
            "instrumentation_commit": "32c3eac9",
            "operator_override_commit": "ae6add76",
            "embedded_engine_sha256es": sorted(
                {row["embedded_engine_sha256"] for row in runs}
            ),
            "inferlet_sha256": "8eea2f7769373f1536941eeab42dfa4c5667d9bfc88f90bd6cbfb8fa675ba424",
            "stderr_routing": {
                "A": "workspace regular file; no pipe/consumer; pipe buffer N/A",
                "B": "prior-round workspace regular file; no pipe/consumer; pipe buffer N/A",
                "C": "/dev/shm tmpfs regular file; no pipe/consumer; pipe buffer N/A",
                "D": "workspace regular file with compact ledger only; no full timing",
            },
        },
        "runs": runs,
        "arm_medians": medians,
        "instrument_vs_phenomenon": {
            "device_envelope_A_over_B": envelope_ratio,
            "instrument_material": envelope_ratio <= 0.60,
            "fire_timing_envelope_acquitted": envelope_ratio >= 0.85,
            "tree_drift_stop_triggered": (
                medians["A"]["whole_tok_per_s"] <= 28_000
                or medians["A"]["absolute_demotions"] >= 200
            ),
            "tree_bisect": bisect,
            "B_vs_A": {
                field: medians["B"][field] / medians["A"][field] - 1.0
                for field in (
                    "whole_tok_per_s",
                    "steady_tok_per_s",
                    "device_first_full_ms",
                )
            },
            "C_vs_A": {
                field: medians["C"][field] / medians["A"][field] - 1.0
                for field in (
                    "whole_tok_per_s",
                    "steady_tok_per_s",
                    "device_first_full_ms",
                )
            },
            "C_vs_B": {
                field: medians["C"][field] / medians["B"][field] - 1.0
                for field in (
                    "whole_tok_per_s",
                    "steady_tok_per_s",
                    "device_first_full_ms",
                )
            },
        },
        "roundtrip_addendum": {
            "D_gate_delta_fraction": d_gate,
            "D_gate_passed": d_admissible,
            "roundtrip_distributions": d_roundtrips,
            "roundtrip_verdict": (
                "VOID: D perturbation gate failed"
                if not d_admissible
                else (
                    "instrument-manufactured; singleton demoted to artifact"
                    if max(d_component_p90, d_manifest_p90) <= 2.0
                    else (
                        "genuine wake-topology pathology confirmed"
                        if min(d_component_p90, d_manifest_p90) >= 20.0
                        else "between thresholds; no verdict"
                    )
                )
            ),
            "R1": singleton["R1"],
            "R2": singleton["R2"],
        },
        "S1_outbox": {
            "code_audit_message_count": 512,
            "arithmetic_threshold_acquitted": False,
            "D_session_send_p99_us": s1_p99,
            "D_launch_response_total_await_ms_median": statistics.median(
                row["roundtrip"]["launch_response_total_await_ms"]
                for row in by_arm["D"]
            ),
            "D_maximum_outbox_depth_before_send": max(
                row["roundtrip"]["maximum_outbox_depth_before_send"]
                for row in by_arm["D"]
            ),
            "verdict": (
                "VOID: D perturbation gate failed"
                if not d_admissible
                else (
                    "ACQUITTED"
                    if s1_p99 <= 50
                    else "not acquitted; launch-share threshold requires comparison"
                )
            ),
        },
        "S2_filesystem": {
            "filesystem_wchan_fraction_median": s2_fs_fraction,
            "ctx_store_tail_ms": s2_ctx,
            "verdict": (
                "CONFIRMED" if s2_fs_fraction > 0 else "ACQUITTED"
            ),
            "tail_bound": "p99 and max are sub-ms; at most a tail contributor",
        },
        "conditional_offcpu": {
            "triggered": True,
            "samples_attempted": len(offcpu_rows),
            "stack_errors": dict(offcpu_errors),
            "wchan_counts": dict(offcpu_wchans),
            "kernel_stack_attribution": (
                "Privileged BCC captured one second of ramp plus early steady; "
                "no throughput claim and ramp-only shares remain conditional."
                if bcc_offcpu is not None
                else (
                    "BLOCKED: /proc thread stacks denied by kernel permissions; "
                    "bpftrace/perf off-CPU tracing unavailable."
                )
            ),
            "bcc_one_second": bcc_offcpu,
            "throughput_claimed": False,
        },
    }
    args.json_out.write_text(json.dumps(output, indent=2) + "\n")


if __name__ == "__main__":
    main()
