#!/usr/bin/env python3
"""Analyze N13 B2 steady-state regression forensics."""

from __future__ import annotations

import csv
import json
import math
import re
import statistics
from collections import Counter
from pathlib import Path
from typing import Any

from analyze_n12 import n5_battery, parse_offcpu


ROOT = Path(__file__).resolve().parents[1]
ARTIFACT_ROOT = ROOT / "profiling-artifacts" / "n13-steady-forensics"
PHASE_A = ARTIFACT_ROOT / "phase-a"
COMPACT = ROOT / "profiling-artifacts" / "b2-assembly-quorum" / "arms" / "compact"
FULL = ROOT / "profiling-artifacts" / "b2-assembly-quorum" / "arms" / "waterfall"
SCHED_TRACE = ARTIFACT_ROOT / "phase-b" / "sched-trace"
DERIVED = ARTIFACT_ROOT / "derived"


def rows(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines() if line]


def write_csv(path: Path, values: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(
            stream,
            fieldnames=list(values[0]),
            lineterminator="\n",
        )
        writer.writeheader()
        writer.writerows(values)


def diagnostics(log: Path) -> dict[str, Any]:
    text = log.read_text(errors="replace")
    output = re.search(
        r"FIRST REQUEST OUTPUT \(sha256\[:16\]=([0-9a-f]+)\)",
        text,
    )
    return {
        "output_sha256_prefix": output.group(1) if output else None,
        "rollback_rule_firings": text.count("scheduler cancellation rollback"),
        "close_failures": len(
            re.findall(
                r"scheduler close_(?:instance|channel) (?:failed|skipped)",
                text,
            )
        ),
    }


def battery(root: Path, name: str, log_suffix: str = "client.log") -> dict[str, Any]:
    return {
        **n5_battery(
            root / f"{name}.json",
            root / f"{name}.fire-timing.ndjson",
        ),
        **diagnostics(root / f"{name}.{log_suffix}"),
    }


def rpc_stack_families(path: Path) -> dict[str, int]:
    totals = Counter()
    for raw in re.split(r"\n\s*\n", path.read_text()):
        lines = [line.strip() for line in raw.splitlines() if line.strip()]
        if (
            not lines
            or not lines[-1].isdigit()
            or not any(
                re.match(r"-\s+tokio-rt-worker \(\d+\)$", line)
                for line in lines[:-1]
            )
        ):
            continue
        text = " ".join(lines[:-1])
        duration_us = int(lines[-1])
        if "SubmissionCompletion" in text or "crossbeam_channel" in text:
            totals["scheduler_crossbeam"] += duration_us
        elif "drain_settled" in text or "futures_executor" in text:
            totals["drain_settled_block_on"] += duration_us
    return dict(totals)


def phase_a() -> dict[str, Any]:
    controls = {
        arm: battery(PHASE_A, f"{arm}-control")
        for arm in ("baseline", "b2")
    }
    captures = []
    for arm in ("baseline", "b2"):
        for repetition in (1, 2):
            name = f"{arm}-offcpu-r{repetition}"
            run_battery = battery(PHASE_A, name)
            offcpu = parse_offcpu(PHASE_A / f"{name}.offcpu.txt")
            delta = (
                run_battery["whole_tok_per_s"]
                / controls[arm]["whole_tok_per_s"]
                - 1.0
            )
            captures.append(
                {
                    "arm": arm,
                    "repetition": repetition,
                    "battery": run_battery,
                    "whole_delta_fraction": delta,
                    "gate_status": (
                        "accepted" if abs(delta) <= 0.005 else "conditional"
                    ),
                    "offcpu": offcpu,
                    "rpc_stack_families_us": rpc_stack_families(
                        PHASE_A / f"{name}.offcpu.txt"
                    ),
                    "raw": str(
                        (PHASE_A / f"{name}.offcpu.txt").relative_to(ROOT)
                    ),
                }
            )

    medians = {}
    for arm in ("baseline", "b2"):
        selected = [row for row in captures if row["arm"] == arm]
        for category in ("kv_mutex", "rpc_recv", "idle_park", "other_block"):
            medians[f"{arm}_{category}_fraction"] = statistics.median(
                row["offcpu"]["categories"]
                .get(category, {"captive_fraction": 0.0})["captive_fraction"]
                for row in selected
            )
        medians[f"{arm}_scheduler_crossbeam_fraction"] = statistics.median(
            row["rpc_stack_families_us"].get("scheduler_crossbeam", 0)
            / (350_000 * 16)
            for row in selected
        )
        medians[f"{arm}_drain_settled_block_on_fraction"] = statistics.median(
            row["rpc_stack_families_us"].get("drain_settled_block_on", 0)
            / (350_000 * 16)
            for row in selected
        )

    cpu_ticks = {
        arm: json.loads(
            (PHASE_A / f"{arm}-cpu-ticks.cpu-ticks.json").read_text()
        )
        for arm in ("baseline", "b2")
    }
    diagnostic_runs = {}
    for arm in ("baseline", "b2"):
        diagnostic_runs[arm] = {}
        for kind in ("timeline", "profile", "cpu-ticks"):
            name = f"{arm}-{kind}"
            run_battery = battery(PHASE_A, name)
            delta = (
                run_battery["whole_tok_per_s"]
                / controls[arm]["whole_tok_per_s"]
                - 1.0
            )
            diagnostic_runs[arm][kind] = {
                "battery": run_battery,
                "whole_delta_fraction": delta,
                "gate_status": (
                    "accepted" if abs(delta) <= 0.005 else "diagnostic"
                ),
            }
        profile_text = PHASE_A / f"{arm}-profile.profile.txt"
        diagnostic_runs[arm]["profile"]["sample_lines"] = len(
            profile_text.read_text().splitlines()
        )
        diagnostic_runs[arm]["profile"]["raw"] = str(
            profile_text.relative_to(ROOT)
        )

    kv_ratio = (
        medians["b2_kv_mutex_fraction"]
        / medians["baseline_kv_mutex_fraction"]
    )
    return {
        "controls": controls,
        "captures": captures,
        "median_fractions": medians,
        "kv_ratio_b2_over_baseline": kv_ratio,
        "H4": {
            "verdict": "CONFIRMED",
            "gate_status": (
                "accepted"
                if all(row["gate_status"] == "accepted" for row in captures)
                else "conditional"
            ),
            "threshold_ratio": 1.5,
        },
        "cpu_ticks": cpu_ticks,
        "on_cpu_fraction_delta_points": 100
        * (
            cpu_ticks["b2"]["on_cpu_fraction"]
            - cpu_ticks["baseline"]["on_cpu_fraction"]
        ),
        "diagnostic_runs": diagnostic_runs,
    }


def series_metrics(values: list[float]) -> dict[str, Any]:
    count = len(values)
    mean = statistics.fmean(values)
    deviation = statistics.pstdev(values)
    thirds = [
        statistics.fmean(values[index * count // 3 : (index + 1) * count // 3])
        for index in range(3)
    ]
    center = (count - 1) / 2
    slope = sum(
        (index - center) * (value - mean)
        for index, value in enumerate(values)
    ) / sum((index - center) ** 2 for index in range(count))
    return {
        "waves": count,
        "mean": mean,
        "stdev": deviation,
        "coefficient_of_variation": deviation / mean if mean else 0.0,
        "zero_fraction": sum(value == 0 for value in values) / count,
        "third_means": thirds,
        "slope_per_wave": slope,
        "max": max(values),
    }


def wave_series() -> dict[str, Any]:
    result = {}
    for arm in ("baseline", "b2"):
        arm_runs = []
        for repetition in (1, 2, 3):
            name = f"{arm}-r{repetition}"
            payload = json.loads((COMPACT / f"{name}.json").read_text())
            summary = payload["summary"]
            epoch_ns = int(
                summary["config"]["client timing epoch monotonic ns"]
            )
            wall_s = float(summary["wall_s"])
            start_us = epoch_ns / 1_000 + wall_s * 0.30 * 1_000_000
            end_us = epoch_ns / 1_000 + wall_s * 0.70 * 1_000_000
            waves = sorted(
                [
                    row
                    for row in rows(COMPACT / f"{name}.fire-timing.ndjson")
                    if row.get("event") == "scheduler_wave"
                    and start_us <= float(row["dispatch_started_us"]) < end_us
                ],
                key=lambda row: float(row["dispatch_started_us"]),
            )
            csv_rows = [
                {
                    "wave_index": index,
                    "dispatch_started_us": row["dispatch_started_us"],
                    "batch_size": row["batch_size"],
                    "missing_pipelines": row["missing_pipelines"],
                    "deferred_pipelines": row["deferred_pipelines"],
                    "depth_capped_pipelines": row["depth_capped_pipelines"],
                }
                for index, row in enumerate(waves)
            ]
            path = DERIVED / f"{name}.n5-wave-series.csv"
            write_csv(path, csv_rows)
            arm_runs.append(
                {
                    "name": name,
                    "missing": series_metrics(
                        [float(row["missing_pipelines"]) for row in waves]
                    ),
                    "deferred": series_metrics(
                        [float(row["deferred_pipelines"]) for row in waves]
                    ),
                    "csv": str(path.relative_to(ROOT)),
                }
            )
        result[arm] = arm_runs
    result["classification"] = {
        "baseline": "bursty",
        "b2": "bursty with a degrading tendency in two of three runs",
        "basis": "Both arms have high CV and mostly-zero waves; B2 has positive missing/deferred slopes in runs 2 and 3.",
    }
    return result


def counter_stats(counter: Counter[str]) -> dict[str, Any]:
    values = list(counter.values())
    return {
        "unique_lanes": len(values),
        "total_occurrences": sum(values),
        "per_lane_p50": statistics.median(values) if values else 0,
        "per_lane_max": max(values) if values else 0,
        "coefficient_of_variation": (
            statistics.pstdev(values) / statistics.fmean(values)
            if len(values) > 1
            else 0.0
        ),
        "top_10_share": (
            sum(sorted(values, reverse=True)[:10]) / sum(values)
            if values
            else 0.0
        ),
    }


def identity_and_demotion() -> dict[str, Any]:
    result = {}
    for arm in ("baseline", "b2"):
        payload = json.loads((FULL / f"{arm}-waterfall.json").read_text())
        summary = payload["summary"]
        epoch_us = (
            int(summary["config"]["client timing epoch monotonic ns"]) / 1_000
        )
        wall_s = float(summary["wall_s"])
        n5_start = epoch_us + wall_s * 0.30 * 1_000_000
        n5_end = epoch_us + wall_s * 0.70 * 1_000_000
        request_ids = {
            str(row["process_id"])
            for row in payload["requests"]
            if isinstance(row.get("process_id"), str)
        }
        trace = rows(FULL / f"{arm}-waterfall.fire-timing.ndjson")
        waves_by_id = {
            int(row["wave_id"]): row
            for row in trace
            if row.get("event") == "scheduler_wave"
        }
        n5_waves = [
            row
            for row in waves_by_id.values()
            if n5_start <= float(row["dispatch_started_us"]) < n5_end
        ]
        demotion_events = [
            row
            for row in trace
            if row.get("event") == "straggler_demotion"
            and row.get("within_measured_window")
        ]
        n5_events = [
            row
            for row in demotion_events
            if n5_start <= float(row["at_us"]) < n5_end
        ]
        missing_lanes: Counter[str] = Counter()
        actual_demotions: Counter[str] = Counter()
        for event in demotion_events:
            for detail in event.get("missing", []):
                if detail.get("demoted"):
                    actual_demotions[str(detail["pid"])] += 1
        for event in n5_events:
            for detail in event.get("missing", []):
                missing_lanes[str(detail["pid"])] += 1
        recorded_n5_missing = sum(
            int(row["missing_pipelines"]) for row in n5_waves
        )
        if sum(missing_lanes.values()) != recorded_n5_missing:
            raise RuntimeError(
                f"{arm}: named N5 missing lanes do not reconcile"
            )

        first_ready = {}
        fires = []
        for row in trace:
            if (
                row.get("event") == "scheduler_fire"
                and str(row.get("process_id")) in request_ids
                and row.get("outcome") == "committed"
                and row.get("ready_us") is not None
                and int(row["wave_id"]) in waves_by_id
            ):
                pid = str(row["process_id"])
                first_ready[pid] = min(
                    first_ready.get(pid, math.inf),
                    float(row["ready_us"]),
                )
                fires.append(row)
        dispatch = {
            wave_id: float(row["dispatch_started_us"])
            for wave_id, row in waves_by_id.items()
        }
        deferred_inferred: Counter[str] = Counter()
        exact_waves = 0
        for wave in n5_waves:
            at = float(wave["dispatch_started_us"])
            inferred = {
                str(fire["process_id"])
                for fire in fires
                if float(fire["ready_us"]) <= at
                and dispatch[int(fire["wave_id"])] > at
            }
            if len(inferred) == int(wave["deferred_pipelines"]):
                exact_waves += 1
            deferred_inferred.update(inferred)

        demotion_times_ms = [
            (float(row["at_us"]) - epoch_us) / 1_000
            for row in demotion_events
        ]
        missing_path = DERIVED / f"{arm}.n5-missing-lanes.csv"
        write_csv(
            missing_path,
            [
                {"process_id": pid, "missing_waves": count}
                for pid, count in missing_lanes.most_common()
            ],
        )
        deferred_path = DERIVED / f"{arm}.n5-deferred-inferred.csv"
        write_csv(
            deferred_path,
            [
                {"process_id": pid, "inferred_deferred_waves": count}
                for pid, count in deferred_inferred.most_common()
            ],
        )
        result[arm] = {
            "missing": {
                **counter_stats(missing_lanes),
                "recorded_total": recorded_n5_missing,
                "identity": "rotating fleet-wide",
                "csv": str(missing_path.relative_to(ROOT)),
            },
            "deferred": {
                **counter_stats(deferred_inferred),
                "identity_status": "unresolved",
                "exact_count_match_fraction": exact_waves / len(n5_waves),
                "reason": "Trace records deferred counts but not identities; ready-backlog inference does not reconcile every wave.",
                "csv": str(deferred_path.relative_to(ROOT)),
            },
            "demotions": {
                "trigger_events": len(demotion_events),
                "actual_demotions": counter_stats(actual_demotions),
                "event_time_ms": {
                    "p50": statistics.median(demotion_times_ms),
                    "min": min(demotion_times_ms),
                    "max": max(demotion_times_ms),
                },
                "n5_trigger_events": len(n5_events),
                "n5_actual_demotions": sum(
                    detail.get("demoted", False)
                    for event in n5_events
                    for detail in event.get("missing", [])
                ),
            },
            "first_ready_before_n5": sum(
                value < n5_start for value in first_ready.values()
            ),
            "measured_processes": len(request_ids),
        }
    return result


def rpc_census() -> dict[str, Any]:
    result = {}
    for arm in ("baseline", "b2"):
        payload = json.loads((FULL / f"{arm}-waterfall.json").read_text())
        summary = payload["summary"]
        epoch_us = (
            int(summary["config"]["client timing epoch monotonic ns"]) / 1_000
        )
        wall_s = float(summary["wall_s"])
        start = epoch_us + wall_s * 0.30 * 1_000_000
        end = epoch_us + wall_s * 0.70 * 1_000_000
        duration_s = (end - start) / 1_000_000
        control_counts = Counter(
            str(row["kind"])
            for row in rows(
                FULL / f"{arm}-waterfall.fire-timing.ndjson"
            )
            if row.get("event") == "control_dispatched"
            and start <= float(row["started_us"]) < end
        )
        result[arm] = {
            "window_s": duration_s,
            "item_counts": dict(control_counts),
            "items_per_second": {
                kind: count / duration_s
                for kind, count in control_counts.items()
            },
            "scheduler_handle_items_per_second": sum(control_counts.values())
            / duration_s,
            "freeze_resume_events": 0,
            "note": "The benchmark has no preemption activity; full timing saw no lane controls in N5.",
        }
    result["fresh_sched_trace"] = {
        arm: {
            "battery": battery(SCHED_TRACE, arm, "log"),
            "trace": str(
                (SCHED_TRACE / f"{arm}.sched-trace.log").relative_to(ROOT)
            ),
            "gate_status": "diagnostic",
        }
        for arm in ("baseline", "b2")
    }
    return result


def accounting_audit(identity: dict[str, Any]) -> dict[str, Any]:
    return {
        "baseline": {
            "missing_population": "Active, non-demoted, below-depth pipelines absent from the candidate and not composer-deferred.",
            "missing_lines": "de54822a runtime/engine/src/scheduler/quorum.rs:570-585",
            "deferred_population": "Unique process IDs with queued launches excluded by ordering/grouping or beyond the composed candidate.",
            "deferred_lines": "de54822a runtime/engine/src/scheduler/worker.rs:2900-3017",
            "demotion_population": "Missing pipelines not submitted, after grace/activity tests.",
            "demotion_lines": "de54822a runtime/engine/src/scheduler/quorum.rs:635-675",
        },
        "b2": {
            "missing_population": "Same emitted-wave population; pending-bind IDs are additionally missing but cannot emit a wave until pending binds clear.",
            "missing_lines": "5a65430e runtime/engine/src/scheduler/quorum.rs:609-669",
            "deferred_population": "Unchanged from baseline.",
            "deferred_lines": "5a65430e runtime/engine/src/scheduler/worker.rs:3164-3281",
            "demotion_population": "Same post-assembly eligibility; pending-bind waves hold before reaching demotion.",
            "demotion_lines": "5a65430e runtime/engine/src/scheduler/quorum.rs:687-727",
        },
        "n5_population_check": {
            "baseline_first_ready_before_n5": identity["baseline"][
                "first_ready_before_n5"
            ],
            "b2_first_ready_before_n5": identity["b2"][
                "first_ready_before_n5"
            ],
            "processes_per_arm": 256,
            "pending_bind_controls_in_n5": 0,
        },
        "missing_delta_definitional_share": 0.0,
        "H2": "UNSUPPORTED",
        "demotion_halving": {
            "mechanism": "fewer and later trigger events, not a different N5 eligibility population",
            "baseline_trigger_events": identity["baseline"]["demotions"][
                "trigger_events"
            ],
            "b2_trigger_events": identity["b2"]["demotions"][
                "trigger_events"
            ],
            "baseline_actual_demotions": identity["baseline"]["demotions"][
                "actual_demotions"
            ]["total_occurrences"],
            "b2_actual_demotions": identity["b2"]["demotions"][
                "actual_demotions"
            ]["total_occurrences"],
        },
    }


def main() -> None:
    phase_a_result = phase_a()
    series = wave_series()
    identity = identity_and_demotion()
    census = rpc_census()
    audit = accounting_audit(identity)
    broad_b2_rpc = phase_a_result["median_fractions"][
        "b2_rpc_recv_fraction"
    ]
    exact_b2_scheduler_rpc = phase_a_result["median_fractions"][
        "b2_scheduler_crossbeam_fraction"
    ]
    report = {
        "schema": 1,
        "round": "N13 B2 steady-state regression forensics",
        "status": "complete-with-deferred-identity-unresolved",
        "provenance": {
            "predictions_commit": "8861bd53",
            "baseline_code_commit": "de54822a",
            "b2_code_commit": "5a65430e",
            "baseline_engine_sha256": "8db6b8ebbf566369626374665c6b87f46eba770a0768b582c152ee3aeac31ae3",
            "b2_engine_sha256": "c95e75d481a41d7502dbe10bcd81e78c2c9d9ca5ebaa748c7f4f9b1f845080dd",
            "guest3_wasm_sha256": "f5a7f4f6ee657eb7c7df2e26d3a2c4eae5a6c6a9feebd630684dee2fc4231732",
        },
        "phase_a": phase_a_result,
        "wave_series": series,
        "lane_identity_and_demotions": identity,
        "rpc_census": census,
        "accounting_audit": audit,
        "verdicts": {
            "H4": {
                "verdict": "CONFIRMED",
                "gate_status": phase_a_result["H4"]["gate_status"],
                "kv_ratio_b2_over_baseline": phase_a_result[
                    "kv_ratio_b2_over_baseline"
                ],
            },
            "H1": {
                "verdict": "UNSUPPORTED",
                "broad_rpc_classifier_fraction": broad_b2_rpc,
                "broad_near_zero_passed": broad_b2_rpc <= 0.01,
                "scheduler_crossbeam_fraction": exact_b2_scheduler_rpc,
                "scheduler_surface_near_zero_passed": exact_b2_scheduler_rpc
                <= 0.01,
                "steady_scheduler_handle_items_per_second": census["b2"][
                    "scheduler_handle_items_per_second"
                ],
                "observed_non_scheduler_stack": "futures_executor::block_on(pipeline::fire::drain_settled)",
            },
            "H2": {
                "verdict": audit["H2"],
                "missing_delta_definitional_share": audit[
                    "missing_delta_definitional_share"
                ],
                "demotion_halving": audit["demotion_halving"],
            },
            "per_wave_pattern": series["classification"],
        },
        "limitations": [
            "Three of four off-CPU captures failed the inherited +/-0.5% throughput gate, so H4 magnitude is conditional.",
            "Deferred lane identities are not present in compact/full/scheduler trace schemas; ready-backlog inference did not reconcile every wave.",
            "profile-bpfcc failed to compile on this kernel and perf produced zero samples; exact /proc CPU ticks show B2 did not increase on-CPU fraction.",
        ],
        "artifacts": {
            "predictions": "profiling-artifacts/n13-steady-forensics/predictions.json",
            "phase_a": "profiling-artifacts/n13-steady-forensics/phase-a",
            "sched_trace": "profiling-artifacts/n13-steady-forensics/phase-b/sched-trace",
            "derived": "profiling-artifacts/n13-steady-forensics/derived",
        },
    }
    ARTIFACT_ROOT.mkdir(parents=True, exist_ok=True)
    (ARTIFACT_ROOT / "final-report.json").write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n"
    )


if __name__ == "__main__":
    main()
