#!/usr/bin/env python3
"""Analyze N12 guest3/cap2 worker-captivity measurements."""

from __future__ import annotations

import argparse
import csv
import json
import math
import re
import statistics
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable


def percentile(values: list[float], quantile: float) -> float:
    ordered = sorted(values)
    position = (len(ordered) - 1) * quantile
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    weight = position - lower
    return ordered[lower] * (1.0 - weight) + ordered[upper] * weight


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


def user_frames(frames: list[str]) -> list[str]:
    try:
        syscall = max(
            index for index, frame in enumerate(frames) if frame == "syscall"
        )
    except ValueError:
        return [frame for frame in frames if frame != "[unknown]"]
    return [
        frame for frame in frames[syscall + 1 :] if frame != "[unknown]"
    ]


def classify(user: str, kernel: str = "") -> str:
    text = user
    if any(
        token in text
        for token in (
            "SubmissionCompletion",
            "crossbeam_channel",
            "SchedulerHandle",
            "drain_settled",
        )
    ):
        return "rpc_recv"
    if any(
        token in text
        for token in (
            "KvStore",
            "store2kv",
            "kv_working_set",
            "KvLifecycle",
            "preemption",
            "reclaim",
        )
    ) and any(
        token in text.lower()
        for token in ("mutex", "lock", "maybe_release", "working_set")
    ):
        return "kv_mutex"
    if (
        not text
        or "epoll_wait" in text
        or "mio4poll" in text
        or text.strip() == "syscall"
    ) and any(
        token in kernel for token in ("futex", "ep_poll", "schedule")
    ):
        return "idle_park"
    return "other_block"


def parse_offcpu(path: Path) -> dict[str, Any]:
    text = path.read_text()
    blocks = []
    for raw in re.split(r"\n\s*\n", text):
        lines = [line.strip() for line in raw.splitlines() if line.strip()]
        if not lines or not lines[-1].isdigit():
            continue
        if not any(
            re.match(r"-\s+tokio-rt-worker \(\d+\)$", line)
            for line in lines[:-1]
        ):
            continue
        for index in range(len(lines) - 2, -1, -1):
            match = re.match(r"-\s+(.+) \((\d+)\)$", lines[index])
            if match:
                blocks.append(
                    {
                        "comm": match.group(1).strip(),
                        "tid": int(match.group(2)),
                        "us": int(lines[-1]),
                        "frames": lines[:index],
                    }
                )
                break
    main = [row for row in blocks if row["comm"] == "tokio-rt-worker"]
    totals = Counter()
    examples: dict[str, dict[str, Any]] = {}
    for row in main:
        user = user_frames(row["frames"])
        kernel = row["frames"][: len(row["frames"]) - len(user)]
        category = classify(" ".join(user), " ".join(kernel))
        totals[category] += row["us"]
        if category not in examples or row["us"] > examples[category]["us"]:
            examples[category] = {
                "us": row["us"],
                "tid": row["tid"],
                "frames": row["frames"][-24:],
            }
    denominator_us = 350_000 * 16
    return {
        "main_worker_threads": len({row["tid"] for row in main}),
        "categories": {
            category: {
                "us": value,
                "captive_fraction": value / denominator_us,
            }
            for category, value in totals.items()
        },
        "rpc_plus_kv_captive_fraction": (
            totals["rpc_recv"] + totals["kv_mutex"]
        )
        / denominator_us,
        "examples": examples,
    }


def n5_battery(result: Path, timing: Path) -> dict[str, Any]:
    payload = json.loads(result.read_text())
    summary = payload["summary"]
    config = summary["config"]
    epoch_ns = int(config["client timing epoch monotonic ns"])
    wall_s = float(summary["wall_s"])
    rows = [
        json.loads(line) for line in timing.read_text().splitlines() if line
    ]
    start_us = epoch_ns / 1_000 + wall_s * 0.30 * 1_000_000
    end_us = epoch_ns / 1_000 + wall_s * 0.70 * 1_000_000
    waves = [
        row
        for row in rows
        if row.get("event") == "scheduler_wave"
        and start_us
        <= float(row["dispatch_started_us"])
        < end_us
    ]
    cuda = sorted(
        [
            row
            for row in rows
            if row.get("event") == "cuda_settled"
            and isinstance(row.get("settled_monotonic_ns"), int)
            and int(row["settled_monotonic_ns"]) >= epoch_ns
        ],
        key=lambda row: int(row["settled_monotonic_ns"]),
    )
    first_full = next(
        (row for row in cuda if int(row["fire_count"]) >= 256),
        None,
    )
    return {
        "whole_tok_per_s": float(summary["output_tok_per_s"]),
        "steady_tok_per_s": sum(
            int(row["batch_size"]) for row in waves
        )
        / (wall_s * 0.40),
        "missing_per_wave": statistics.fmean(
            float(row["missing_pipelines"]) for row in waves
        ),
        "deferred_per_wave": statistics.fmean(
            float(row["deferred_pipelines"]) for row in waves
        ),
        "depth_capped_per_wave": statistics.fmean(
            float(row["depth_capped_pipelines"]) for row in waves
        ),
        "demotions": int(config["default.fire.quorum.straggler_demotions"]),
        "device_first_full_ms": (
            (
                int(first_full["settled_monotonic_ns"]) - epoch_ns
            )
            / 1_000_000
            if first_full
            else None
        ),
        "engine_sha256": config["embedded engine sha256"],
    }


def phase1(existing: Path) -> dict[str, Any]:
    text = existing.read_text()
    exact_rpc_us = 0
    exact_kv_us = 0
    rpc_example = None
    kv_example = None
    for raw in re.split(r"\n\s*\n", text):
        lines = [line.strip() for line in raw.splitlines() if line.strip()]
        if not lines or not lines[-1].isdigit():
            continue
        if not any(
            re.match(r"-\s+tokio-rt-worker \(\d+\)$", line)
            for line in lines[:-1]
        ):
            continue
        duration_us = int(lines[-1])
        joined = " ".join(lines[:-1])
        if "SubmissionCompletion" in joined or "crossbeam_channel" in joined:
            exact_rpc_us += duration_us
            if rpc_example is None or duration_us > rpc_example["us"]:
                rpc_example = {"us": duration_us, "frames": lines[-24:-1]}
        if "KvStore" in joined and (
            "mutex" in joined.lower() or "lock" in joined.lower()
        ):
            exact_kv_us += duration_us
            if kv_example is None or duration_us > kv_example["us"]:
                kv_example = {"us": duration_us, "frames": lines[-24:-1]}
    # The optimized binary preserves the blocking primitive but does not retain
    # its caller above recv()/Mutex::lock in these stacks.
    return {
        "source": str(existing),
        "submission_completion": {
            "core_seconds": exact_rpc_us / 1_000_000,
            "call_site": "unresolved",
            "split_possible": False,
            "top_raw_stack": rpc_example,
        },
        "kv_mutex": {
            "core_seconds": exact_kv_us / 1_000_000,
            "caller_family": "unresolved",
            "split_possible": False,
            "top_raw_stack": kv_example,
        },
    }


def phase2(root: Path) -> dict[str, Any]:
    control_names = {
        "ramp": "ramp-control",
        "steady": "steady-control",
    }
    controls = {
        window: n5_battery(
            root / f"{name}.json",
            root / f"{name}.fire-timing.ndjson",
        )
        for window, name in control_names.items()
    }
    captures = []
    for window in ("ramp", "steady"):
        for repetition in (1, 2):
            name = f"{window}-r{repetition}"
            battery = n5_battery(
                root / f"{name}.json",
                root / f"{name}.fire-timing.ndjson",
            )
            offcpu = parse_offcpu(root / f"{name}.offcpu.txt")
            delta = (
                battery["whole_tok_per_s"]
                / controls[window]["whole_tok_per_s"]
                - 1.0
            )
            captures.append(
                {
                    "window": window,
                    "repetition": repetition,
                    "battery": battery,
                    "whole_delta_fraction": delta,
                    "G2_passed": abs(delta) <= 0.005,
                    "gate_status": (
                        "accepted" if abs(delta) <= 0.005 else "conditional"
                    ),
                    "offcpu": offcpu,
                    "raw": str(root / f"{name}.offcpu.txt"),
                }
            )
    medians = {}
    for window in ("ramp", "steady"):
        selected = [row for row in captures if row["window"] == window]
        for category in ("rpc_recv", "kv_mutex"):
            medians[f"{window}_{category}_fraction"] = statistics.median(
                row["offcpu"]["categories"]
                .get(category, {"captive_fraction": 0})["captive_fraction"]
                for row in selected
            )
        medians[f"{window}_combined_fraction"] = statistics.median(
            row["offcpu"]["rpc_plus_kv_captive_fraction"]
            for row in selected
        )
    ramp_fraction = medians["ramp_combined_fraction"]
    hcap = (
        "MAJOR"
        if ramp_fraction >= 0.15
        else ("MINOR" if ramp_fraction >= 0.05 else "REFUTED")
    )
    return {
        "controls": controls,
        "captures": captures,
        "median_fractions": medians,
        "H_CAP": hcap,
        "H_CAP_gate_status": (
            "accepted"
            if all(
                row["G2_passed"]
                for row in captures
                if row["window"] == "ramp"
            )
            else "conditional"
        ),
        "steady_rpc_at_least_2x_ramp": (
            medians["steady_rpc_recv_fraction"]
            >= 2 * medians["ramp_rpc_recv_fraction"]
        ),
    }


def refined_category(row: dict[str, str]) -> str:
    return classify(row["user_stack"], row["kernel_stack"])


def phase3(root: Path, control_root: Path, derived: Path) -> dict[str, Any]:
    control_names = {1: "ramp-control", 2: "steady-control"}
    runs = []
    for repetition in (1, 2):
        name = f"timeline-r{repetition}"
        battery = n5_battery(
            root / f"{name}.json",
            root / f"{name}.fire-timing.ndjson",
        )
        control_name = control_names[repetition]
        control = n5_battery(
            control_root / f"{control_name}.json",
            control_root / f"{control_name}.fire-timing.ndjson",
        )
        delta = (
            battery["whole_tok_per_s"] / control["whole_tok_per_s"] - 1.0
        )
        interval_rows = list(
            csv.DictReader((root / f"{name}.intervals.csv").open())
        )
        by_tid: dict[int, list[dict[str, Any]]] = defaultdict(list)
        for row in interval_rows:
            row["category"] = refined_category(row)
            by_tid[int(row["tid"])].append(row)
        for rows in by_tid.values():
            rows.sort(key=lambda row: float(row["start_ms"]))
        tids = sorted(by_tid)
        timeline = []
        for start_ms in range(0, 500, 5):
            center = start_ms + 2.5
            counts = Counter()
            for tid in tids:
                interval = next(
                    (
                        row
                        for row in by_tid[tid]
                        if float(row["start_ms"])
                        <= center
                        < float(row["end_ms"])
                    ),
                    None,
                )
                counts[
                    str(interval["category"]) if interval else "on_cpu"
                ] += 1
            timeline.append(
                {
                    "start_ms": start_ms,
                    "end_ms": start_ms + 5,
                    "on_cpu": counts["on_cpu"],
                    "idle_park": counts["idle_park"],
                    "rpc_recv": counts["rpc_recv"],
                    "kv_mutex": counts["kv_mutex"],
                    "other_block": counts["other_block"],
                    "settlement_count": 0,
                    "settlement_max_fire_count": 0,
                }
            )
        payload = json.loads((root / f"{name}.json").read_text())
        epoch_ns = int(
            payload["summary"]["config"]["client timing epoch monotonic ns"]
        )
        timing_rows = [
            json.loads(line)
            for line in (
                root / f"{name}.fire-timing.ndjson"
            ).read_text().splitlines()
            if line
        ]
        settlements = [
            {
                "t_ms": (
                    int(row["settled_monotonic_ns"]) - epoch_ns
                )
                / 1_000_000,
                "fire_count": int(row["fire_count"]),
            }
            for row in timing_rows
            if row.get("event") == "cuda_settled"
            and isinstance(row.get("settled_monotonic_ns"), int)
            and int(row["settled_monotonic_ns"]) >= epoch_ns
        ]
        for settlement in settlements:
            bucket = int(settlement["t_ms"] // 5)
            if 0 <= bucket < len(timeline):
                timeline[bucket]["settlement_count"] += 1
                timeline[bucket]["settlement_max_fire_count"] = max(
                    timeline[bucket]["settlement_max_fire_count"],
                    settlement["fire_count"],
                )
        output_csv = derived / f"{name}.timeline-overlay.csv"
        write_csv(output_csv, list(timeline[0]), timeline)
        first_full = battery["device_first_full_ms"]
        total_captive = sum(
            row["rpc_recv"] + row["kv_mutex"] for row in timeline
        )
        before_full = sum(
            row["rpc_recv"] + row["kv_mutex"]
            for row in timeline
            if (row["start_ms"] + row["end_ms"]) / 2 <= first_full
        )
        fraction = before_full / total_captive if total_captive else 0.0
        runs.append(
            {
                "repetition": repetition,
                "battery": battery,
                "control_battery": control,
                "whole_delta_fraction": delta,
                "G3_passed": abs(delta) <= 0.005,
                "gate_status": (
                    "accepted" if abs(delta) <= 0.005 else "conditional"
                ),
                "device_first_full_ms": first_full,
                "captive_worker_slots_5ms": total_captive,
                "captive_slots_before_first_full": before_full,
                "captive_before_first_full_fraction": fraction,
                "timeline_csv": str(output_csv),
                "raw_intervals_csv": str(root / f"{name}.intervals.csv"),
            }
        )
    median_fraction = statistics.median(
        row["captive_before_first_full_fraction"] for row in runs
    )
    verdict = (
        "RAMP_CONCENTRATED"
        if median_fraction >= 0.60
        else (
            "NOT_RAMP_CONCENTRATED"
            if median_fraction <= 0.30
            else "INDETERMINATE"
        )
    )
    return {
        "runs": runs,
        "median_captive_before_first_full_fraction": median_fraction,
        "coincidence_verdict": verdict,
        "gate_status": (
            "accepted"
            if all(row["G3_passed"] for row in runs)
            else "conditional"
        ),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--n11-offcpu", type=Path, required=True)
    parser.add_argument("--json-out", type=Path, required=True)
    args = parser.parse_args()
    derived = args.json_out.parent / "derived"
    derived.mkdir(parents=True, exist_ok=True)
    phase0 = json.loads((args.root / "phase0.json").read_text())
    p1 = phase1(args.n11_offcpu)
    p2 = phase2(args.root / "phase2-external")
    p3 = phase3(
        args.root / "phase3",
        args.root / "phase2-external",
        derived,
    )
    output = {
        "schema": 1,
        "status": "complete-under-G0-override",
        "provenance": {
            "predictions_commit": "4f0c1968",
            "G0_override_commit": "c69ba3a5",
            "timeline_sampler_commit": "e541b712",
            "engine_sha256": "8db6b8ebbf566369626374665c6b87f46eba770a0768b582c152ee3aeac31ae3",
            "guest3_sha256": "f5a7f4f6ee657eb7c7df2e26d3a2c4eae5a6c6a9feebd630684dee2fc4231732",
        },
        "phase_0": phase0,
        "phase_1": p1,
        "phase_2": p2,
        "phase_3": p3,
        "strict_verdicts": {
            "G0_anchor_ratified": False,
            "G0_continued_by_operator_override": True,
            "H_CAP": p2["H_CAP"],
            "H_CAP_status": p2["H_CAP_gate_status"],
            "ramp_concentrated": p3["coincidence_verdict"],
            "ramp_concentrated_status": p3["gate_status"],
            "phase_1_call_site_ranking": "UNRESOLVED: optimized stacks end at recv/Mutex::lock",
        },
    }
    args.json_out.write_text(json.dumps(output, indent=2) + "\n")


if __name__ == "__main__":
    main()
