#!/usr/bin/env python3
"""Build conserved client-occupancy and Pie ramp-state ledgers."""

from __future__ import annotations

import argparse
import csv
import json
import math
import statistics
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable


N5_STEADY_START = 0.30
N5_STEADY_END = 0.70


def median(values: Iterable[float]) -> float:
    selected = list(values)
    if not selected:
        raise ValueError("cannot take median of an empty sequence")
    return statistics.median(selected)


@dataclass(frozen=True)
class RequestTrace:
    process_id: str
    send_s: float
    arrivals_s: tuple[float, ...]
    return_s: float
    guest_first_token_from_main_us: int | None

    @property
    def active_start_s(self) -> float:
        return self.arrivals_s[0]

    @property
    def active_end_s(self) -> float:
        return self.arrivals_s[-1]


@dataclass(frozen=True)
class Window:
    name: str
    start_s: float
    end_s: float

    @property
    def duration_s(self) -> float:
        return self.end_s - self.start_s


def read_request_traces(run: dict[str, Any]) -> list[RequestTrace]:
    payload = json.loads(Path(run["result"]).read_text())
    wall_s = float(payload["summary"]["wall_s"])
    traces = []
    for index, request in enumerate(payload["requests"]):
        arrivals = request.get("token_arrival_s")
        send_s = request.get("client_send_s")
        return_s = request.get("client_return_s")
        process_id = request.get("process_id")
        output_tokens = int(request["output_tokens"])
        if (
            not isinstance(arrivals, list)
            or not isinstance(send_s, (int, float))
            or not isinstance(return_s, (int, float))
            or not isinstance(process_id, str)
        ):
            raise RuntimeError(
                f"{run['result']}: request {index} lacks client timing"
            )
        if len(arrivals) != output_tokens:
            raise RuntimeError(
                f"{run['result']}: request {index} has {len(arrivals)} "
                f"arrivals for {output_tokens} tokens"
            )
        if not arrivals:
            raise RuntimeError(f"{run['result']}: request {index} has no arrivals")
        values = [float(value) for value in arrivals]
        if any(not math.isfinite(value) for value in values):
            raise RuntimeError(
                f"{run['result']}: request {index} has non-finite arrivals"
            )
        if values != sorted(values):
            raise RuntimeError(
                f"{run['result']}: request {index} arrivals are not monotonic"
            )
        if float(send_s) > values[0] or values[-1] > float(return_s):
            raise RuntimeError(
                f"{run['result']}: request {index} timing order is impossible"
            )
        if float(return_s) > wall_s + 0.050:
            raise RuntimeError(
                f"{run['result']}: request {index} returns after the run wall"
            )
        traces.append(
            RequestTrace(
                process_id=process_id,
                send_s=float(send_s),
                arrivals_s=tuple(values),
                return_s=float(return_s),
                guest_first_token_from_main_us=(
                    int(request["guest_first_token_from_main_us"])
                    if isinstance(
                        request.get("guest_first_token_from_main_us"), int
                    )
                    else None
                ),
            )
        )
    expected = int(payload["summary"]["requests"])
    if len(traces) != expected:
        raise RuntimeError(
            f"{run['result']}: found {len(traces)} traces, expected {expected}"
        )
    return traces


def occupancy_rows(
    traces: list[RequestTrace], wall_s: float
) -> list[dict[str, int | float]]:
    changes: dict[float, list[int]] = defaultdict(lambda: [0, 0])
    for trace in traces:
        changes[trace.active_start_s][0] += 1
        changes[trace.active_end_s][1] += 1
    rows: list[dict[str, int | float]] = [
        {"t_s": 0.0, "occupancy": 0, "starts": 0, "departures": 0}
    ]
    occupancy = 0
    for at_s, (starts, departures) in sorted(changes.items()):
        occupancy += starts
        occupancy -= departures
        rows.append(
            {
                "t_s": at_s,
                "occupancy": occupancy,
                "starts": starts,
                "departures": departures,
            }
        )
    if rows[-1]["t_s"] < wall_s:
        rows.append(
            {"t_s": wall_s, "occupancy": 0, "starts": 0, "departures": 0}
        )
    if occupancy != 0:
        raise RuntimeError(f"occupancy ends at {occupancy}, expected zero")
    return rows


def derive_windows(
    rows: list[dict[str, int | float]],
    wall_s: float,
    full_width: int,
) -> tuple[list[Window], Window]:
    peak = max(int(row["occupancy"]) for row in rows)
    if peak != full_width:
        raise RuntimeError(
            f"occupancy peak is {peak}, expected sustained full width {full_width}"
        )
    ramp_end = next(
        float(row["t_s"])
        for row in rows
        if int(row["occupancy"]) == full_width
    )
    departures = [
        float(row["t_s"])
        for row in rows
        if float(row["t_s"]) >= ramp_end
        and int(row["departures"]) > 0
        and int(row["occupancy"]) < full_width
    ]
    if not departures:
        raise RuntimeError("no drain onset after sustained full width")
    drain_start = departures[0]
    if not 0.0 <= ramp_end <= drain_start <= wall_s:
        raise RuntimeError(
            f"impossible windows: ramp={ramp_end}, drain={drain_start}, wall={wall_s}"
        )
    windows = [
        Window("ramp", 0.0, ramp_end),
        Window("steady", ramp_end, drain_start),
        Window("drain", drain_start, wall_s),
    ]
    n5 = Window(
        "n5_steady",
        wall_s * N5_STEADY_START,
        wall_s * N5_STEADY_END,
    )
    return windows, n5


def intersection_s(start: float, end: float, window: Window) -> float:
    return max(0.0, min(end, window.end_s) - max(start, window.start_s))


def active_lane_seconds(
    traces: list[RequestTrace], window: Window
) -> float:
    return sum(
        intersection_s(trace.active_start_s, trace.active_end_s, window)
        for trace in traces
    )


def token_count(
    traces: list[RequestTrace], window: Window, *, include_end: bool = False
) -> int:
    if include_end:
        return sum(
            window.start_s <= arrival <= window.end_s
            for trace in traces
            for arrival in trace.arrivals_s
        )
    return sum(
        window.start_s <= arrival < window.end_s
        for trace in traces
        for arrival in trace.arrivals_s
    )


def occupancy_at(traces: list[RequestTrace], at_s: float) -> int:
    return sum(
        trace.active_start_s <= at_s < trace.active_end_s
        for trace in traces
    )


def write_csv(path: Path, fieldnames: list[str], rows: Iterable[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(
            stream,
            fieldnames=fieldnames,
            lineterminator="\n",
        )
        writer.writeheader()
        writer.writerows(rows)


def summarize_run(
    run: dict[str, Any], output_dir: Path
) -> tuple[dict[str, Any], list[RequestTrace]]:
    traces = read_request_traces(run)
    wall_s = float(run["summary"]["wall_s"])
    rows = occupancy_rows(traces, wall_s)
    windows, n5 = derive_windows(rows, wall_s, len(traces))
    stem = Path(run["result"]).stem
    occupancy_path = output_dir / f"{stem}.occupancy.csv"
    write_csv(
        occupancy_path,
        ["t_s", "occupancy", "starts", "departures"],
        rows,
    )
    n5_lane_s = active_lane_seconds(traces, n5)
    n5_tokens = token_count(traces, n5)
    if n5_lane_s <= 0:
        raise RuntimeError(f"{run['result']}: empty N5 steady occupancy")
    per_lane_rate = n5_tokens / n5_lane_s
    window_rows = []
    for index, window in enumerate(windows):
        lane_s = active_lane_seconds(traces, window)
        tokens = token_count(
            traces,
            window,
            include_end=index == len(windows) - 1,
        )
        ideal_lane_s = len(traces) * window.duration_s
        window_rows.append(
            {
                "name": window.name,
                "start_s": window.start_s,
                "end_s": window.end_s,
                "duration_s": window.duration_s,
                "lane_seconds": lane_s,
                "ideal_lane_seconds": ideal_lane_s,
                "occupancy_deficit_lane_seconds": ideal_lane_s - lane_s,
                "tokens": tokens,
                "steady_rate_expected_tokens": lane_s * per_lane_rate,
                "rate_residual_tokens": lane_s * per_lane_rate - tokens,
            }
        )
    if sum(int(row["tokens"]) for row in window_rows) != int(
        run["summary"]["output_tokens"]
    ):
        raise RuntimeError(f"{run['result']}: token windows do not conserve")
    return (
        {
            "engine": run["engine"],
            "repetition": run["repetition"],
            "result": run["result"],
            "occupancy_csv": str(occupancy_path),
            "wall_s": wall_s,
            "width": len(traces),
            "summary_output_tok_per_s": run["summary"]["output_tok_per_s"],
            "n5_steady": {
                "start_s": n5.start_s,
                "end_s": n5.end_s,
                "lane_seconds": n5_lane_s,
                "tokens": n5_tokens,
                "per_lane_tok_per_s": per_lane_rate,
                "aggregate_tok_per_s": per_lane_rate * len(traces),
            },
            "windows": window_rows,
        },
        traces,
    )


def timing_records(path: Path) -> list[dict[str, Any]]:
    return [
        json.loads(line)
        for line in path.read_text().splitlines()
        if line.strip()
    ]


def one_record(
    by_event: dict[str, list[dict[str, Any]]],
    event: str,
    process_id: str,
) -> dict[str, Any]:
    selected = [
        record
        for record in by_event.get(event, [])
        if str(record.get("process_id")) == process_id
        and record.get("within_measured_window") is True
    ]
    if len(selected) != 1:
        raise RuntimeError(
            f"{process_id}: expected one measured {event}, found {len(selected)}"
        )
    return selected[0]


def optional_record(
    by_event: dict[str, list[dict[str, Any]]],
    event: str,
    process_id: str,
) -> dict[str, Any] | None:
    selected = [
        record
        for record in by_event.get(event, [])
        if str(record.get("process_id")) == process_id
        and record.get("within_measured_window") is True
    ]
    if len(selected) > 1:
        raise RuntimeError(
            f"{process_id}: expected at most one measured {event}, "
            f"found {len(selected)}"
        )
    return selected[0] if selected else None


def first_fire_record(
    records: list[dict[str, Any]], process_id: str
) -> dict[str, Any]:
    selected = [
        record
        for record in records
        if record.get("event") == "scheduler_fire"
        and str(record.get("process_id")) == process_id
        and record.get("outcome") == "committed"
    ]
    if not selected:
        raise RuntimeError(f"{process_id}: no committed scheduler fire")
    return min(selected, key=lambda record: int(record["submitted_us"]))


def analyze_pie_states(
    run: dict[str, Any],
    traces: list[RequestTrace],
    run_summary: dict[str, Any],
    output_dir: Path,
) -> dict[str, Any]:
    fire_timing = run.get("fire_timing")
    if not isinstance(fire_timing, dict):
        raise RuntimeError(f"{run['result']}: missing fire timing")
    records = timing_records(Path(fire_timing["artifact"]))
    by_event: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in records:
        by_event[str(record.get("event"))].append(record)
    launches = [
        record
        for record in by_event["process_launch"]
        if record.get("within_measured_window") is True
    ]
    if len(launches) != len(traces):
        raise RuntimeError(
            f"{run['result']}: {len(launches)} measured launches for "
            f"{len(traces)} client traces"
        )
    epoch_offsets_us = [
        int(record["launched_unix_us"]) - int(record["launched_us"])
        for record in launches
    ]
    engine_epoch_unix_us = median(epoch_offsets_us)
    client_epoch_unix_us = (
        float(run["summary"]["config"]["client timing epoch unix s"])
        * 1_000_000.0
    )

    def client_s(engine_us: int | float) -> float:
        return (
            float(engine_us) + engine_epoch_unix_us - client_epoch_unix_us
        ) / 1_000_000.0

    waves = {
        int(record["wave_id"]): record
        for record in by_event["scheduler_wave"]
    }
    trace_by_process = {trace.process_id: trace for trace in traces}
    if len(trace_by_process) != len(traces):
        raise RuntimeError(f"{run['result']}: duplicate client process ids")
    ramp_row = next(
        row for row in run_summary["windows"] if row["name"] == "ramp"
    )
    ramp = Window("ramp", float(ramp_row["start_s"]), float(ramp_row["end_s"]))
    state_lane_seconds: Counter[str] = Counter()
    timeline_rows = []
    state_names: list[str] | None = None
    for process_id, trace in trace_by_process.items():
        launch = one_record(by_event, "process_launch", process_id)
        spawned = optional_record(by_event, "process_spawned", process_id)
        instantiated = one_record(by_event, "process_instantiated", process_id)
        guest = one_record(by_event, "guest_main_entered", process_id)
        admitted = one_record(by_event, "process_admitted", process_id)
        fire = first_fire_record(records, process_id)
        wave = waves.get(int(fire["wave_id"]))
        if wave is None:
            raise RuntimeError(
                f"{process_id}: first fire wave {fire['wave_id']} is missing"
            )
        required_fire_fields = (
            "prepare_started_us",
            "prepared_us",
            "ready_us",
        )
        missing = [field for field in required_fire_fields if fire.get(field) is None]
        if missing:
            raise RuntimeError(
                f"{process_id}: first fire lacks {', '.join(missing)}"
            )
        points = [
            ("campaign_start", 0.0),
            ("client_send", trace.send_s),
        ]
        if spawned is not None:
            points.append(("process_received", client_s(spawned["spawned_us"])))
        points.extend(
            [
                ("process_task_started", client_s(launch["launched_us"])),
                ("prewarm_admitted", client_s(launch["prewarm_admitted_us"])),
                (
                    "instantiated",
                    client_s(instantiated["instantiate_finished_us"]),
                ),
                ("guest_main", client_s(guest["entered_us"])),
                ("execution_admitted", client_s(admitted["admitted_us"])),
                ("first_fire_submitted", client_s(fire["submitted_us"])),
                ("first_prep_started", client_s(fire["prepare_started_us"])),
                ("first_prep_complete", client_s(fire["prepared_us"])),
                ("first_ready", client_s(fire["ready_us"])),
                ("first_wave_dispatch", client_s(wave["dispatch_started_us"])),
                ("first_native_complete", client_s(fire["native_complete_us"])),
            ]
        )
        if trace.guest_first_token_from_main_us is not None:
            points.append(
                (
                    "guest_first_token",
                    client_s(guest["entered_us"])
                    + trace.guest_first_token_from_main_us / 1_000_000.0,
                )
            )
        points.append(("client_first_token", trace.active_start_s))
        for (left_name, left), (right_name, right) in zip(points, points[1:]):
            if right < left:
                raise RuntimeError(
                    f"{process_id}: impossible state order "
                    f"{left_name}={left:.6f} > {right_name}={right:.6f}"
                )
        states = [
            (f"{left[0]}_to_{right[0]}", left[1], right[1])
            for left, right in zip(points, points[1:])
        ]
        names = [name for name, _start, _end in states]
        if state_names is None:
            state_names = names
        elif names != state_names:
            raise RuntimeError(f"{process_id}: lane state schema changed")
        for name, start_s, end_s in states:
            state_lane_seconds[name] += intersection_s(start_s, end_s, ramp)
        timeline_rows.append(
            {
                "process_id": process_id,
                "within_measured_window": True,
                **{name: value for name, value in points},
            }
        )

    all_process_ids = sorted(
        {
            str(record["process_id"])
            for record in by_event["process_instantiated"]
            if isinstance(record.get("process_id"), str)
        }
    )
    for process_id in all_process_ids:
        if process_id in trace_by_process:
            continue
        timeline_rows.append(
            {
                "process_id": process_id,
                "within_measured_window": False,
            }
        )
    if len(all_process_ids) != len(traces) + 2:
        raise RuntimeError(
            f"{run['result']}: full timeline has {len(all_process_ids)} "
            f"processes, expected {len(traces) + 2}"
        )
    timeline_path = output_dir / (
        f"{Path(run['result']).stem}.lane-timelines.csv"
    )
    point_fields = [
        "campaign_start",
        "client_send",
        "process_received",
        "process_task_started",
        "prewarm_admitted",
        "instantiated",
        "guest_main",
        "execution_admitted",
        "first_fire_submitted",
        "first_prep_started",
        "first_prep_complete",
        "first_ready",
        "first_wave_dispatch",
        "first_native_complete",
        "guest_first_token",
        "client_first_token",
    ]
    write_csv(
        timeline_path,
        ["process_id", "within_measured_window", *point_fields],
        timeline_rows,
    )
    layer1_deficit = float(ramp_row["occupancy_deficit_lane_seconds"])
    layer2_total = sum(state_lane_seconds.values())
    residual = layer1_deficit - layer2_total
    residual_fraction = (
        abs(residual) / layer1_deficit if layer1_deficit else 0.0
    )
    if residual_fraction > 0.03:
        raise RuntimeError(
            f"{run['result']}: Layer 2 ramp residual is "
            f"{residual_fraction:.2%}, above 3%"
        )

    demotions = Counter()
    for record in by_event["straggler_demotion"]:
        at_us = record.get("at_us")
        if not isinstance(at_us, int):
            raise RuntimeError("straggler_demotion lacks at_us")
        at_s = client_s(at_us)
        window_name = next(
            (
                row["name"]
                for row in run_summary["windows"]
                if float(row["start_s"]) <= at_s <= float(row["end_s"])
            ),
            "outside",
        )
        demotions[f"{window_name}_events"] += 1
        demotions[f"{window_name}_pipelines"] += sum(
            detail.get("demoted") is True
            for detail in record.get("missing", [])
        )
    measured_spawns = [
        int(record["spawned_us"])
        for record in by_event["process_spawned"]
        if record.get("within_measured_window") is True
    ]
    first_received_us = (
        min(measured_spawns)
        if measured_spawns
        else min(int(record["launched_us"]) for record in launches)
    )
    measured_process_ids = set(trace_by_process)
    measured_wave_ids = {
        int(record["wave_id"])
        for record in by_event["scheduler_fire"]
        if str(record.get("process_id")) in measured_process_ids
    }
    last_settled_us = max(
        int(record["settled_us"])
        for record in by_event["scheduler_wave"]
        if int(record["wave_id"]) in measured_wave_ids
    )
    engine_span_s = (last_settled_us - first_received_us) / 1_000_000.0
    client_minus_engine_s = float(run_summary["wall_s"]) - engine_span_s
    return {
        "timeline_csv": str(timeline_path),
        "processes": len(all_process_ids),
        "measured_processes": len(traces),
        "engine_epoch_unix_us": engine_epoch_unix_us,
        "state_lane_seconds_ramp": dict(state_lane_seconds),
        "layer1_ramp_deficit_lane_seconds": layer1_deficit,
        "layer2_ramp_total_lane_seconds": layer2_total,
        "residual_lane_seconds": residual,
        "residual_fraction": residual_fraction,
        "straggler_demotions": dict(demotions),
        "engine_span_s": engine_span_s,
        "client_wall_minus_engine_span_s": client_minus_engine_s,
        "client_wall_minus_engine_fraction": (
            client_minus_engine_s / float(run_summary["wall_s"])
        ),
    }


def aggregate_engine(
    engine: str,
    summaries: list[dict[str, Any]],
    traces_by_run: list[list[RequestTrace]],
    output_dir: Path,
) -> dict[str, Any]:
    selected = [
        (summary, traces)
        for summary, traces in zip(summaries, traces_by_run)
        if summary["engine"] == engine
    ]
    if not selected:
        raise RuntimeError(f"no {engine} runs")
    walls = [float(summary["wall_s"]) for summary, _traces in selected]
    grid_end = max(walls)
    step_s = 0.001
    grid_rows = []
    tick = 0
    while tick * step_s <= grid_end + 1e-12:
        at_s = tick * step_s
        values = [occupancy_at(traces, at_s) for _summary, traces in selected]
        grid_rows.append(
            {
                "t_s": at_s,
                "occupancy_median": median(values),
                "occupancy_min": min(values),
                "occupancy_max": max(values),
            }
        )
        tick += 1
    curve_path = output_dir / f"O_{engine}.csv"
    write_csv(
        curve_path,
        ["t_s", "occupancy_median", "occupancy_min", "occupancy_max"],
        grid_rows,
    )
    window_names = ("ramp", "steady", "drain")
    windows = {}
    for name in window_names:
        rows = [
            next(row for row in summary["windows"] if row["name"] == name)
            for summary, _traces in selected
        ]
        windows[name] = {
            key: median(float(row[key]) for row in rows)
            for key in (
                "start_s",
                "end_s",
                "duration_s",
                "lane_seconds",
                "ideal_lane_seconds",
                "occupancy_deficit_lane_seconds",
                "tokens",
                "steady_rate_expected_tokens",
                "rate_residual_tokens",
            )
        }
    return {
        "curve_csv": str(curve_path),
        "runs": len(selected),
        "wall_s": median(walls),
        "summary_output_tok_per_s": median(
            float(summary["summary_output_tok_per_s"])
            for summary, _traces in selected
        ),
        "n5_steady_aggregate_tok_per_s": median(
            float(summary["n5_steady"]["aggregate_tok_per_s"])
            for summary, _traces in selected
        ),
        "n5_steady_per_lane_tok_per_s": median(
            float(summary["n5_steady"]["per_lane_tok_per_s"])
            for summary, _traces in selected
        ),
        "windows": windows,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("comparison", type=Path)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--json-out", type=Path)
    parser.add_argument(
        "--expected-runs",
        type=int,
        default=3,
        help="Expected run count per engine (3 for headline, 1 for a sub-stamp pair).",
    )
    args = parser.parse_args()
    comparison = json.loads(args.comparison.read_text())
    runs = [
        run
        for run in comparison["runs"]
        if run["engine"] in {"pie", "vllm"}
    ]
    counts = Counter(run["engine"] for run in runs)
    expected_counts = Counter(
        {"pie": args.expected_runs, "vllm": args.expected_runs}
    )
    if counts != expected_counts:
        raise RuntimeError(
            f"analysis requires n={args.expected_runs} per engine, got {counts}"
        )
    args.output_dir.mkdir(parents=True, exist_ok=True)
    summaries = []
    traces_by_run = []
    pie_states = []
    for run in runs:
        summary, traces = summarize_run(run, args.output_dir)
        summaries.append(summary)
        traces_by_run.append(traces)
        if run["engine"] == "pie":
            pie_states.append(
                analyze_pie_states(
                    run,
                    traces,
                    summary,
                    args.output_dir,
                )
            )
    engines = {
        engine: aggregate_engine(
            engine,
            summaries,
            traces_by_run,
            args.output_dir,
        )
        for engine in ("pie", "vllm")
    }
    vllm_lane_rate = engines["vllm"]["n5_steady_per_lane_tok_per_s"]
    outer_frame = {}
    for name in ("ramp", "steady", "drain"):
        pie = engines["pie"]["windows"][name]
        vllm = engines["vllm"]["windows"][name]
        direct_gap = vllm["lane_seconds"] - pie["lane_seconds"]
        deficit_gap = (
            pie["occupancy_deficit_lane_seconds"]
            - vllm["occupancy_deficit_lane_seconds"]
        )
        outer_frame[name] = {
            "pie_lane_seconds": pie["lane_seconds"],
            "vllm_lane_seconds": vllm["lane_seconds"],
            "integral_O_vllm_minus_O_pie_lane_seconds": direct_gap,
            "pie_minus_vllm_deficit_lane_seconds": deficit_gap,
            "deficit_gap_tokens_at_vllm_steady_lane_rate": (
                deficit_gap * vllm_lane_rate
            ),
        }
    payload = {
        "schema": 1,
        "comparison": str(args.comparison.resolve()),
        "window_definition": {
            "ramp": "client epoch to first sustained full width",
            "steady": "first sustained full width to first final departure",
            "drain": "first final departure to client wall",
            "n5_steady": [N5_STEADY_START, N5_STEADY_END],
        },
        "runs": summaries,
        "engines": engines,
        "outer_frame": outer_frame,
        "pie_lane_states": pie_states,
    }
    output = args.json_out or args.output_dir / "gap-ledger.json"
    output.write_text(json.dumps(payload, indent=2, allow_nan=False) + "\n")
    print(output)


if __name__ == "__main__":
    main()
