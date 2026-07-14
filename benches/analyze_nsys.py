#!/usr/bin/env python3
"""Summarize model-graph duration and inter-graph GPU bubbles from Nsight."""

from __future__ import annotations

import argparse
import json
import sqlite3
import statistics
import subprocess
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any, Iterable


DEVICE_ACTIVITY_TABLES = (
    "CUPTI_ACTIVITY_KIND_KERNEL",
    "CUPTI_ACTIVITY_KIND_MEMCPY",
    "CUPTI_ACTIVITY_KIND_MEMSET",
)


def distribution(values: list[float]) -> dict[str, float]:
    ordered = sorted(values)
    median = statistics.median(ordered)

    def percentile(q: float) -> float:
        index = (len(ordered) - 1) * q
        lower = int(index)
        upper = min(lower + 1, len(ordered) - 1)
        fraction = index - lower
        return ordered[lower] + (ordered[upper] - ordered[lower]) * fraction

    return {
        "count": len(ordered),
        "median": median,
        "p95": percentile(0.95),
        "p99": percentile(0.99),
        "min": ordered[0],
        "max": ordered[-1],
        "mean": statistics.fmean(ordered),
    }


def table_exists(connection: sqlite3.Connection, table: str) -> bool:
    return (
        connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (table,),
        ).fetchone()
        is not None
    )


def merge_intervals(
    intervals: Iterable[tuple[int, int]],
) -> list[tuple[int, int]]:
    merged: list[list[int]] = []
    for start, end in sorted(intervals):
        if end <= start:
            continue
        if not merged or start >= merged[-1][1]:
            merged.append([start, end])
        else:
            merged[-1][1] = max(merged[-1][1], end)
    return [(start, end) for start, end in merged]


def covered_ns(intervals: list[tuple[int, int]], start: int, end: int) -> int:
    total = 0
    for interval_start, interval_end in intervals:
        if interval_end <= start:
            continue
        if interval_start >= end:
            break
        total += max(0, min(end, interval_end) - max(start, interval_start))
    return total


def resolve_sqlite(report: Path, temporary_dir: Path) -> Path:
    if report.suffix == ".sqlite":
        return report
    output = temporary_dir / f"{report.stem}.sqlite"
    subprocess.run(
        [
            "nsys",
            "export",
            "--type=sqlite",
            "--force-overwrite=true",
            "--quiet=true",
            f"--output={output}",
            str(report),
        ],
        check=True,
    )
    return output


def name_value(
    connection: sqlite3.Connection,
    identifier: int | None,
) -> str:
    if identifier is None:
        return "<unknown>"
    row = connection.execute(
        "SELECT value FROM StringIds WHERE id=?",
        (identifier,),
    ).fetchone()
    return str(row[0]) if row is not None else f"<string:{identifier}>"


def top_runtime_apis(
    connection: sqlite3.Connection,
    start: int,
    end: int,
    limit: int,
    global_pid: int,
) -> list[dict[str, Any]]:
    if not table_exists(connection, "CUPTI_ACTIVITY_KIND_RUNTIME"):
        return []
    rows = connection.execute(
        """
        SELECT nameId, COUNT(*),
               SUM(MIN(end, ?) - MAX(start, ?)) AS clipped_total,
               MAX(MIN(end, ?) - MAX(start, ?))
        FROM CUPTI_ACTIVITY_KIND_RUNTIME
        WHERE start < ? AND end > ?
          AND (globalTid & -16777216) = ?
        GROUP BY nameId
        ORDER BY clipped_total DESC
        LIMIT ?
        """,
        (end, start, end, start, end, start, global_pid, limit),
    ).fetchall()
    return [
        {
            "name": name_value(connection, name_id),
            "count": count,
            "total_us": total_ns / 1_000.0,
            "max_us": max_ns / 1_000.0,
        }
        for name_id, count, total_ns, max_ns in rows
    ]


def top_kernels(
    connection: sqlite3.Connection,
    start: int,
    end: int,
    limit: int,
    global_pid: int,
    device_id: int,
    context_id: int,
) -> list[dict[str, Any]]:
    if not table_exists(connection, "CUPTI_ACTIVITY_KIND_KERNEL"):
        return []
    rows = connection.execute(
        """
        SELECT shortName, COUNT(*),
               SUM(MIN(end, ?) - MAX(start, ?)) AS clipped_total,
               MAX(MIN(end, ?) - MAX(start, ?))
        FROM CUPTI_ACTIVITY_KIND_KERNEL
        WHERE start < ? AND end > ?
          AND globalPid = ? AND deviceId = ? AND contextId = ?
        GROUP BY shortName
        ORDER BY clipped_total DESC
        LIMIT ?
        """,
        (
            end,
            start,
            end,
            start,
            end,
            start,
            global_pid,
            device_id,
            context_id,
            limit,
        ),
    ).fetchall()
    return [
        {
            "name": name_value(connection, name_id),
            "count": count,
            "total_us": total_ns / 1_000.0,
            "max_us": max_ns / 1_000.0,
        }
        for name_id, count, total_ns, max_ns in rows
    ]


def analyze(
    sqlite_path: Path,
    *,
    graph_id: int | None,
    skip_first: int,
    skip_last: int,
    top: int,
    benchmark: Path | None,
) -> dict[str, Any]:
    connection = sqlite3.connect(sqlite_path)
    try:
        if not table_exists(connection, "CUPTI_ACTIVITY_KIND_GRAPH_TRACE"):
            raise RuntimeError(f"{sqlite_path} has no CUDA graph trace table")
        graph_rows = connection.execute(
            """
            SELECT start, end, globalPid, deviceId, contextId,
                   streamId, graphId, graphExecId
            FROM CUPTI_ACTIVITY_KIND_GRAPH_TRACE
            ORDER BY start
            """
        ).fetchall()
        if not graph_rows:
            raise RuntimeError(f"{sqlite_path} contains no CUDA graph executions")

        groups: dict[tuple[int, int, int, int, int, int], list[tuple]] = {}
        for row in graph_rows:
            key = (row[2], row[3], row[4], row[5], row[6], row[7])
            groups.setdefault(key, []).append(row)
        candidates = [
            (key, rows)
            for key, rows in groups.items()
            if graph_id is None or key[4] == graph_id
        ]
        if not candidates:
            raise RuntimeError(f"graph id {graph_id} is absent from {sqlite_path}")
        candidates.sort(
            key=lambda candidate: (
                len(candidate[1]),
                sum(row[1] - row[0] for row in candidate[1]),
            ),
            reverse=True,
        )
        if graph_id is None and len(candidates) > 1:
            top_count = len(candidates[0][1])
            runner_up_count = len(candidates[1][1])
            if runner_up_count * 2 >= top_count:
                raise RuntimeError(
                    f"ambiguous model graph in {sqlite_path}: top candidate "
                    f"counts are {top_count} and {runner_up_count}; pass --graph-id"
                )
        selected_key, selected = candidates[0]
        (
            selected_global_pid,
            selected_device_id,
            selected_context_id,
            selected_stream_id,
            selected_graph_id,
            selected_graph_exec_id,
        ) = selected_key
        if skip_first:
            selected = selected[skip_first:]
        if skip_last:
            selected = selected[:-skip_last]
        if len(selected) < 2:
            raise RuntimeError(
                f"graph {selected_graph_id} has fewer than two selected executions"
            )

        range_start = min(row[0] for row in selected)
        range_end = max(row[1] for row in selected)
        device_intervals = [
            (max(start, range_start), min(end, range_end))
            for (
                start,
                end,
                global_pid,
                device_id,
                context_id,
                _stream,
                _graph,
                _exec,
            ) in graph_rows
            if global_pid == selected_global_pid
            and device_id == selected_device_id
            and context_id == selected_context_id
            and start < range_end
            and end > range_start
        ]
        activity_counts = {
            "CUPTI_ACTIVITY_KIND_GRAPH_TRACE": len(device_intervals),
        }
        for table in DEVICE_ACTIVITY_TABLES:
            if not table_exists(connection, table):
                continue
            rows = connection.execute(
                f"""
                SELECT start, end FROM "{table}"
                WHERE start < ? AND end > ?
                  AND globalPid = ? AND deviceId = ? AND contextId = ?
                """,
                (
                    range_end,
                    range_start,
                    selected_global_pid,
                    selected_device_id,
                    selected_context_id,
                ),
            ).fetchall()
            activity_counts[table] = len(rows)
            device_intervals.extend(
                (max(start, range_start), min(end, range_end))
                for start, end in rows
            )
        merged = merge_intervals(device_intervals)

        graph_duration_us = [(end - start) / 1_000.0 for start, end, *_ in selected]
        cycle_us = [
            (following[0] - current[0]) / 1_000.0
            for current, following in zip(selected, selected[1:])
        ]
        gaps_us = []
        busy_in_gap_us = []
        idle_in_gap_us = []
        for current, following in zip(selected, selected[1:]):
            gap_start = current[1]
            gap_end = following[0]
            gap_ns = max(0, gap_end - gap_start)
            busy_ns = min(gap_ns, covered_ns(merged, gap_start, gap_end))
            gaps_us.append(gap_ns / 1_000.0)
            busy_in_gap_us.append(busy_ns / 1_000.0)
            idle_in_gap_us.append((gap_ns - busy_ns) / 1_000.0)

        occupied_ns = covered_ns(merged, range_start, range_end)
        graph_summaries = []
        for candidate, rows in candidates:
            durations = [
                (row[1] - row[0]) / 1_000.0
                for row in rows
            ]
            graph_summaries.append(
                {
                    "global_pid": candidate[0],
                    "device_id": candidate[1],
                    "context_id": candidate[2],
                    "stream_id": candidate[3],
                    "graph_id": candidate[4],
                    "graph_exec_id": candidate[5],
                    "count": len(rows),
                    "duration_us": distribution(durations),
                }
            )

        result = {
            "schema": 1,
            "sqlite": str(sqlite_path),
            "selected_graph_id": selected_graph_id,
            "selected_scope": {
                "global_pid": selected_global_pid,
                "device_id": selected_device_id,
                "context_id": selected_context_id,
                "stream_id": selected_stream_id,
                "graph_exec_id": selected_graph_exec_id,
            },
            "skipped_first": skip_first,
            "skipped_last": skip_last,
            "graph_candidates": graph_summaries,
            "model_graph_us": distribution(graph_duration_us),
            "model_cycle_us": distribution(cycle_us),
            "inter_graph_gap_us": distribution(gaps_us),
            "inter_graph_device_work_us": distribution(busy_in_gap_us),
            "inter_graph_device_idle_us": distribution(idle_in_gap_us),
            "capture_window_us": (range_end - range_start) / 1_000.0,
            "capture_device_occupied_fraction": (
                occupied_ns / (range_end - range_start)
                if range_end > range_start
                else 0.0
            ),
            "device_activity_counts": activity_counts,
            "top_runtime_apis": top_runtime_apis(
                connection,
                range_start,
                range_end,
                top,
                selected_global_pid,
            ),
            "top_kernels": top_kernels(
                connection,
                range_start,
                range_end,
                top,
                selected_global_pid,
                selected_device_id,
                selected_context_id,
            ),
        }
        if benchmark is not None:
            payload = json.loads(benchmark.read_text())
            summary = payload["summary"]
            wall_us = float(summary["wall_s"]) * 1_000_000.0
            result["benchmark"] = {
                "path": str(benchmark),
                "engine": summary["engine"],
                "wall_us": wall_us,
                "output_tok_per_s": summary["output_tok_per_s"],
                "outside_selected_graph_window_us": max(
                    0.0, wall_us - result["capture_window_us"]
                ),
            }
        return result
    finally:
        connection.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reports", nargs="+", type=Path)
    parser.add_argument("--graph-id", type=int)
    parser.add_argument("--skip-first", type=int, default=0)
    parser.add_argument("--skip-last", type=int, default=0)
    parser.add_argument("--top", type=int, default=20)
    parser.add_argument(
        "--bench-json",
        nargs="*",
        type=Path,
        help="Optional benchmark JSONs, one per report, used to account for "
        "wall time outside the selected repeated graph window.",
    )
    parser.add_argument("--json-out", type=Path)
    args = parser.parse_args()
    if args.skip_first < 0 or args.skip_last < 0:
        parser.error("skip counts must be non-negative")
    if args.top < 1:
        parser.error("--top must be positive")
    if args.bench_json is not None and len(args.bench_json) != len(args.reports):
        parser.error("--bench-json must provide one path per report")

    with tempfile.TemporaryDirectory(prefix="pie-nsys-") as temporary:
        temporary_dir = Path(temporary)
        benchmarks = args.bench_json or [None] * len(args.reports)
        results = [
            analyze(
                resolve_sqlite(report.resolve(), temporary_dir),
                graph_id=args.graph_id,
                skip_first=args.skip_first,
                skip_last=args.skip_last,
                top=args.top,
                benchmark=benchmark.resolve() if benchmark is not None else None,
            )
            for report, benchmark in zip(args.reports, benchmarks)
        ]
    payload: dict[str, Any] = {"reports": results}
    if len(results) == 2:
        left = results[0]["model_graph_us"]["median"]
        right = results[1]["model_graph_us"]["median"]
        payload["comparison"] = {
            "first_over_second_model_graph": left / right if right else None,
            "first_minus_second_model_graph_us": left - right,
            "first_over_second_model_cycle": (
                results[0]["model_cycle_us"]["median"]
                / results[1]["model_cycle_us"]["median"]
                if results[1]["model_cycle_us"]["median"]
                else None
            ),
            "first_over_second_mean_model_cycle": (
                results[0]["model_cycle_us"]["mean"]
                / results[1]["model_cycle_us"]["mean"]
                if results[1]["model_cycle_us"]["mean"]
                else None
            ),
            "first_minus_second_mean_model_cycle_us": (
                results[0]["model_cycle_us"]["mean"]
                - results[1]["model_cycle_us"]["mean"]
            ),
            **(
                {
                    "first_minus_second_outside_graph_window_us": (
                        results[0]["benchmark"]["outside_selected_graph_window_us"]
                        - results[1]["benchmark"]["outside_selected_graph_window_us"]
                    )
                }
                if "benchmark" in results[0] and "benchmark" in results[1]
                else {}
            ),
        }
    encoded = json.dumps(payload, indent=2, allow_nan=False) + "\n"
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(encoded)
    print(encoded, end="")


if __name__ == "__main__":
    main()
