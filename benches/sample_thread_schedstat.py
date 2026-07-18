#!/usr/bin/env python3
"""Run a benchmark and externally sample its per-thread Linux schedstat."""

from __future__ import annotations

import argparse
import csv
import json
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Any


MARKER = b"[pie-bench] measured-start"


def classify_thread(name: str, tid: int, main_worker_tids: set[int]) -> str:
    lowered = name.lower()
    if tid in main_worker_tids:
        return "tokio_workers"
    if any(
        token in lowered
        for token in (
            "cuda",
            "driver",
            "callback",
            "executor",
            "settlement",
            "pie-sched",
            "pie-prepare",
            "pie-kv-final",
            "tokio-rt-work",
        )
    ):
        return "driver_settlement"
    return "other"


def read_threads(pid: int) -> dict[int, tuple[str, int, int, int, str, str]]:
    task_root = Path(f"/proc/{pid}/task")
    rows: dict[int, tuple[str, int, int, int, str, str]] = {}
    try:
        tids = list(task_root.iterdir())
    except FileNotFoundError:
        return rows
    for tid_path in tids:
        try:
            tid = int(tid_path.name)
            name = (tid_path / "comm").read_text().strip()
            fields = (tid_path / "schedstat").read_text().split()
            status = (tid_path / "status").read_text()
            state_line = next(
                line for line in status.splitlines() if line.startswith("State:")
            )
            state = state_line.split()[1][0]
            wchan = (tid_path / "wchan").read_text().strip() or "0"
            rows[tid] = (
                name,
                int(fields[0]),
                int(fields[1]),
                int(fields[2]),
                state,
                wchan,
            )
        except (FileNotFoundError, ProcessLookupError, ValueError, IndexError):
            continue
    return rows


def sample_schedstat(
    pid: int,
    duration_ms: int,
    interval_ms: int,
    main_worker_tids: set[int],
    thread_csv: Path,
    group_csv: Path,
    summary_json: Path,
    stack_csv: Path | None,
) -> None:
    thread_csv.parent.mkdir(parents=True, exist_ok=True)
    started_ns = time.monotonic_ns()
    previous_ns = started_ns
    previous = read_threads(pid)
    thread_rows: list[dict[str, Any]] = []
    group_rows: list[dict[str, Any]] = []
    stack_rows: list[dict[str, Any]] = []
    samples = max(1, duration_ms // interval_ms)
    for sample in range(1, samples + 1):
        deadline_ns = started_ns + sample * interval_ms * 1_000_000
        remaining = (deadline_ns - time.monotonic_ns()) / 1_000_000_000
        if remaining > 0:
            time.sleep(remaining)
        current_ns = time.monotonic_ns()
        current = read_threads(pid)
        if stack_csv is not None:
            for tid in sorted(main_worker_tids):
                row = current.get(tid)
                if row is None or row[4] not in ("S", "D"):
                    continue
                try:
                    stack = Path(f"/proc/{pid}/task/{tid}/stack").read_text()
                    stack_error = ""
                except (FileNotFoundError, PermissionError, ProcessLookupError) as error:
                    stack = ""
                    stack_error = type(error).__name__
                stack_rows.append(
                    {
                        "sample": sample,
                        "elapsed_ms": (current_ns - started_ns) / 1_000_000,
                        "tid": tid,
                        "thread_name": row[0],
                        "state": row[4],
                        "wchan": row[5],
                        "kernel_stack": " | ".join(
                            line.strip() for line in stack.splitlines()
                        ),
                        "error": stack_error,
                    }
                )
        elapsed_ns = max(1, current_ns - previous_ns)
        grouped: dict[str, dict[str, float | int]] = {}
        for tid in sorted(current.keys() & previous.keys()):
            name, cpu_ns, wait_ns, slices, state, wchan = current[tid]
            _, previous_cpu_ns, previous_wait_ns, previous_slices, _, _ = previous[tid]
            cpu_delta = max(0, cpu_ns - previous_cpu_ns)
            wait_delta = max(0, wait_ns - previous_wait_ns)
            slices_delta = max(0, slices - previous_slices)
            group = classify_thread(name, tid, main_worker_tids)
            thread_rows.append(
                {
                    "sample": sample,
                    "start_ms": (previous_ns - started_ns) / 1_000_000,
                    "end_ms": (current_ns - started_ns) / 1_000_000,
                    "tid": tid,
                    "thread_name": name,
                    "group": group,
                    "cpu_ms": cpu_delta / 1_000_000,
                    "runqueue_wait_ms": wait_delta / 1_000_000,
                    "busy_percent": cpu_delta / elapsed_ns * 100,
                    "runqueue_wait_percent": wait_delta / elapsed_ns * 100,
                    "timeslices": slices_delta,
                    "state": state,
                    "wchan": wchan,
                }
            )
            bucket = grouped.setdefault(
                group,
                {
                    "threads": 0,
                    "cpu_ns": 0,
                    "wait_ns": 0,
                    "timeslices": 0,
                    "state_R": 0,
                    "state_S": 0,
                    "state_D": 0,
                    "state_other": 0,
                },
            )
            bucket["threads"] = int(bucket["threads"]) + 1
            bucket["cpu_ns"] = int(bucket["cpu_ns"]) + cpu_delta
            bucket["wait_ns"] = int(bucket["wait_ns"]) + wait_delta
            bucket["timeslices"] = int(bucket["timeslices"]) + slices_delta
            state_key = (
                f"state_{state}" if state in {"R", "S", "D"} else "state_other"
            )
            bucket[state_key] = int(bucket[state_key]) + 1
        for group in ("tokio_workers", "driver_settlement", "other"):
            bucket = grouped.get(
                group,
                {
                    "threads": 0,
                    "cpu_ns": 0,
                    "wait_ns": 0,
                    "timeslices": 0,
                    "state_R": 0,
                    "state_S": 0,
                    "state_D": 0,
                    "state_other": 0,
                },
            )
            threads = int(bucket["threads"])
            denominator = elapsed_ns * threads if threads else 1
            group_rows.append(
                {
                    "sample": sample,
                    "start_ms": (previous_ns - started_ns) / 1_000_000,
                    "end_ms": (current_ns - started_ns) / 1_000_000,
                    "group": group,
                    "threads": threads,
                    "cpu_ms": int(bucket["cpu_ns"]) / 1_000_000,
                    "runqueue_wait_ms": int(bucket["wait_ns"]) / 1_000_000,
                    "busy_cores": int(bucket["cpu_ns"]) / elapsed_ns,
                    "runqueue_wait_cores": int(bucket["wait_ns"]) / elapsed_ns,
                    "busy_percent": int(bucket["cpu_ns"]) / denominator * 100,
                    "runqueue_wait_percent": int(bucket["wait_ns"])
                    / denominator
                    * 100,
                    "timeslices": int(bucket["timeslices"]),
                    "state_R": int(bucket["state_R"]),
                    "state_S": int(bucket["state_S"]),
                    "state_D": int(bucket["state_D"]),
                    "state_other": int(bucket["state_other"]),
                }
            )
        previous = current
        previous_ns = current_ns

    def write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
        with path.open("w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(
                stream, fieldnames=list(rows[0]), lineterminator="\n"
            )
            writer.writeheader()
            writer.writerows(rows)

    write_csv(thread_csv, thread_rows)
    write_csv(group_csv, group_rows)
    if stack_csv is not None and stack_rows:
        write_csv(stack_csv, stack_rows)
    summary_json.write_text(
        json.dumps(
            {
                "schema": 1,
                "pid": pid,
                "duration_ms": duration_ms,
                "interval_ms": interval_ms,
                "thread_samples": len(thread_rows),
                "group_samples": len(group_rows),
                "main_worker_tids": sorted(main_worker_tids),
                "stack_samples": len(stack_rows),
            },
            indent=2,
        )
        + "\n"
    )


def wait_for_marker(log_path: Path, process: subprocess.Popen[bytes]) -> bool:
    offset = 0
    while process.poll() is None:
        try:
            with log_path.open("rb") as stream:
                stream.seek(offset)
                chunk = stream.read()
                offset += len(chunk)
        except FileNotFoundError:
            chunk = b""
        if MARKER in chunk:
            return True
        time.sleep(0.002)
    return False


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--log", type=Path, required=True)
    parser.add_argument("--thread-csv", type=Path, required=True)
    parser.add_argument("--group-csv", type=Path, required=True)
    parser.add_argument("--summary-json", type=Path, required=True)
    parser.add_argument("--stack-csv", type=Path)
    parser.add_argument("--duration-ms", type=int, default=300)
    parser.add_argument("--interval-ms", type=int, default=10)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command
    if command and command[0] == "--":
        command = command[1:]
    if not command:
        parser.error("a command is required after --")
    args.log.parent.mkdir(parents=True, exist_ok=True)
    with args.log.open("wb") as log:
        process = subprocess.Popen(
            command,
            stdout=log,
            stderr=subprocess.STDOUT,
            env=os.environ.copy(),
        )
        if not wait_for_marker(args.log, process):
            return_code = process.wait()
            raise SystemExit(
                f"benchmark exited with {return_code} before measured-start"
            )
        initial_threads = read_threads(process.pid)
        tokio_candidates = sorted(
            tid
            for tid, row in initial_threads.items()
            if row[0] == "tokio-rt-worker"
        )
        if len(tokio_candidates) < 16:
            process.terminate()
            process.wait()
            raise SystemExit(
                f"found {len(tokio_candidates)} tokio workers, expected at least 16"
            )
        # The configured multi-thread runtime is created first. Tokio's
        # blocking-pool threads are spawned lazily afterward and have larger TIDs.
        main_worker_tids = set(tokio_candidates[:16])
        sampler = threading.Thread(
            target=sample_schedstat,
            args=(
                process.pid,
                args.duration_ms,
                args.interval_ms,
                main_worker_tids,
                args.thread_csv,
                args.group_csv,
                args.summary_json,
                args.stack_csv,
            ),
        )
        sampler.start()
        return_code = process.wait()
        sampler.join()
    raise SystemExit(return_code)


if __name__ == "__main__":
    main()
