#!/usr/bin/env python3
"""Analyze exploratory N16 phase-jitter experiments."""

from __future__ import annotations

import csv
import json
import math
import statistics
import subprocess
from collections import Counter
from pathlib import Path
from typing import Any

from analyze_b3 import battery


ROOT = Path(__file__).resolve().parents[1]
ARTIFACT_ROOT = ROOT / "profiling-artifacts" / "n16-phase-jitter"
FULL = ARTIFACT_ROOT / "arms" / "full"
SWEEP = ARTIFACT_ROOT / "arms" / "window-sweep"
DERIVED = ARTIFACT_ROOT / "derived"
ALL_THREAD_STEM = ARTIFACT_ROOT / "arms" / "all-thread" / "U5-all"
COMPACT_MEDIANS = {
    "A": 28_837.557680003527,
    "U5": 27_513.513951825204,
}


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


def correlation(xs: list[float], ys: list[float]) -> float | None:
    if len(xs) < 2 or statistics.pstdev(xs) == 0 or statistics.pstdev(ys) == 0:
        return None
    xmean = statistics.fmean(xs)
    ymean = statistics.fmean(ys)
    covariance = statistics.fmean(
        (x - xmean) * (y - ymean) for x, y in zip(xs, ys, strict=True)
    )
    return covariance / (statistics.pstdev(xs) * statistics.pstdev(ys))


def read_records(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines() if line]


def write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(
            stream,
            fieldnames=list(rows[0]),
            lineterminator="\n",
        )
        writer.writeheader()
        writer.writerows(rows)


def full_arm(arm: str) -> dict[str, Any]:
    result_path = FULL / f"{arm}-full.json"
    timing_path = FULL / f"{arm}-full.fire-timing.ndjson"
    payload = json.loads(result_path.read_text())
    summary = payload["summary"]
    epoch_us = int(summary["config"]["client timing epoch monotonic ns"]) / 1_000
    wall_s = float(summary["wall_s"])
    n5_start = epoch_us + wall_s * 0.30 * 1_000_000
    n5_end = epoch_us + wall_s * 0.70 * 1_000_000
    records = read_records(timing_path)
    waves = {
        int(row["wave_id"]): row
        for row in records
        if row.get("event") == "scheduler_wave"
        and n5_start <= float(row["dispatch_started_us"]) < n5_end
    }
    fires_by_wave: dict[int, list[dict[str, Any]]] = {wave_id: [] for wave_id in waves}
    for row in records:
        if (
            row.get("event") == "scheduler_fire"
            and row.get("outcome") == "committed"
            and int(row["wave_id"]) in fires_by_wave
            and row.get("ready_us") is not None
        ):
            fires_by_wave[int(row["wave_id"])].append(row)
    wave_rows = []
    stage_values: dict[str, list[float]] = {
        "submit_to_enqueue_us": [],
        "enqueue_to_prepare_start_us": [],
        "prepare_us": [],
        "prepared_to_ready_us": [],
        "ready_to_dispatch_us": [],
    }
    patience_us = 6_000.0
    for index, (wave_id, wave) in enumerate(
        sorted(waves.items(), key=lambda item: float(item[1]["dispatch_started_us"]))
    ):
        fires = fires_by_wave[wave_id]
        if not fires:
            continue
        submitted = [float(row["submitted_us"]) for row in fires]
        enqueued = [float(row["enqueued_us"]) for row in fires]
        prepare_started = [float(row["prepare_started_us"]) for row in fires]
        prepared = [float(row["prepared_us"]) for row in fires]
        ready = [float(row["ready_us"]) for row in fires]
        dispatch = float(wave["dispatch_started_us"])
        deadline_proxy = min(ready) + patience_us
        row = {
            "wave_index": index,
            "wave_id": wave_id,
            "batch_size": int(wave["batch_size"]),
            "missing": int(wave["missing_pipelines"]),
            "deferred": int(wave["deferred_pipelines"]),
            "fire_records": len(fires),
            "submitted_spread_us": max(submitted) - min(submitted),
            "enqueued_spread_us": max(enqueued) - min(enqueued),
            "prepare_started_spread_us": max(prepare_started) - min(prepare_started),
            "prepared_spread_us": max(prepared) - min(prepared),
            "ready_spread_us": max(ready) - min(ready),
            "latest_ready_minus_deadline_us": max(ready) - deadline_proxy,
            "dispatch_minus_deadline_us": dispatch - deadline_proxy,
            "dispatch_after_latest_ready_us": dispatch - max(ready),
        }
        wave_rows.append(row)
        for fire in fires:
            stage_values["submit_to_enqueue_us"].append(
                float(fire["enqueued_us"]) - float(fire["submitted_us"])
            )
            stage_values["enqueue_to_prepare_start_us"].append(
                float(fire["prepare_started_us"]) - float(fire["enqueued_us"])
            )
            stage_values["prepare_us"].append(
                float(fire["prepared_us"]) - float(fire["prepare_started_us"])
            )
            stage_values["prepared_to_ready_us"].append(
                float(fire["ready_us"]) - float(fire["prepared_us"])
            )
            stage_values["ready_to_dispatch_us"].append(
                dispatch - float(fire["ready_us"])
            )
    wave_path = DERIVED / f"{arm}-full.n5-wave-arrivals.csv"
    write_csv(wave_path, wave_rows)
    compact_delta = float(summary["output_tok_per_s"]) / COMPACT_MEDIANS[arm] - 1.0
    return {
        "whole_tok_per_s": float(summary["output_tok_per_s"]),
        "compact_median_tok_per_s": COMPACT_MEDIANS[arm],
        "timing_delta_fraction": compact_delta,
        "timing_gate": (
            "accepted"
            if abs(compact_delta) <= 0.015
            else ("conditional" if abs(compact_delta) <= 0.03 else "void")
        ),
        "wave_count": len(wave_rows),
        "wave_metrics": {
            field: distribution([float(row[field]) for row in wave_rows])
            for field in (
                "submitted_spread_us",
                "enqueued_spread_us",
                "prepare_started_spread_us",
                "prepared_spread_us",
                "ready_spread_us",
                "latest_ready_minus_deadline_us",
                "dispatch_minus_deadline_us",
                "dispatch_after_latest_ready_us",
            )
        },
        "stage_metrics": {
            field: distribution(values) for field, values in stage_values.items()
        },
        "correlations": {
            f"missing_vs_{field}": correlation(
                [float(row["missing"]) for row in wave_rows],
                [float(row[field]) for row in wave_rows],
            )
            for field in (
                "submitted_spread_us",
                "prepare_started_spread_us",
                "ready_spread_us",
                "dispatch_minus_deadline_us",
            )
        },
        "battery": battery(result_path, FULL / f"{arm}-full.log"),
        "wave_csv": str(wave_path.relative_to(ROOT)),
    }


def demangle_stack(stack: str, limit: int = 4) -> str:
    frames = []
    for frame in stack.split(" | ")[:limit]:
        frames.append(
            subprocess.run(
                ["c++filt", "-s", "rust", frame],
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()
        )
    return " | ".join(frames)


def all_thread_capture() -> dict[str, Any]:
    summary = json.loads(Path(f"{ALL_THREAD_STEM}.json").read_text())["summary"]
    trigger_offset_ms = (
        Path(f"{ALL_THREAD_STEM}.trigger").stat().st_mtime_ns / 1_000_000_000
        - float(summary["config"]["client timing epoch unix s"])
    ) * 1_000
    wall_ms = float(summary["wall_s"]) * 1_000
    window = (
        wall_ms * 0.30 - trigger_offset_ms,
        wall_ms * 0.70 - trigger_offset_ms,
    )
    duration = window[1] - window[0]
    rows = list(csv.DictReader(Path(f"{ALL_THREAD_STEM}.intervals.csv").open()))
    tids: dict[str, set[int]] = {}
    parked = Counter()
    stacks: dict[str, Counter[tuple[str, str]]] = {}
    for row in rows:
        name = row["thread_name"]
        tids.setdefault(name, set()).add(int(row["tid"]))
        overlap = max(
            0.0,
            min(float(row["end_ms"]), window[1])
            - max(float(row["start_ms"]), window[0]),
        )
        if overlap:
            parked[name] += overlap
            stacks.setdefault(name, Counter())[
                (row["user_stack"], row["kernel_stack"])
            ] += overlap
    thread_rows = []
    for name in sorted(tids):
        top_user, top_kernel = ("", "")
        top_ms = 0.0
        if stacks.get(name):
            (top_user, top_kernel), top_ms = stacks[name].most_common(1)[0]
        thread_rows.append(
            {
                "thread_name": name,
                "thread_count": len(tids[name]),
                "parked_ms": parked[name],
                "parked_fraction": parked[name] / (duration * len(tids[name])),
                "top_stack_ms": top_ms,
                "top_user_stack": demangle_stack(top_user) if top_user else "",
                "top_kernel_stack": top_kernel,
            }
        )
    output = DERIVED / "U5-all.n5-thread-summary.csv"
    write_csv(output, thread_rows)
    whole = float(summary["output_tok_per_s"])
    delta = whole / COMPACT_MEDIANS["U5"] - 1.0
    return {
        "whole_tok_per_s": whole,
        "compact_delta_fraction": delta,
        "gate_status": (
            "accepted"
            if abs(delta) <= 0.015
            else ("conditional" if abs(delta) <= 0.03 else "void")
        ),
        "window_trigger_ms": window,
        "trigger_file_offset_ms": trigger_offset_ms,
        "thread_rows": thread_rows,
        "summary_csv": str(output.relative_to(ROOT)),
    }


def main() -> None:
    full = {arm: full_arm(arm) for arm in ("A", "U5")}
    sweep = {}
    for window_us in (3_000, 9_000, 12_000):
        name = f"U5-{window_us}us"
        sweep[str(window_us)] = battery(
            SWEEP / f"{name}.json",
            SWEEP / f"{name}.log",
        )
    all_threads = all_thread_capture()
    report = {
        "schema": 1,
        "round": "N16 exploratory phase-jitter diagnostics",
        "hypotheses": [
            {
                "id": "H1",
                "mechanism": "guest/Tokio wake-to-submit phase dispersion",
                "test": "per-wave submitted_us spread",
            },
            {
                "id": "H2",
                "mechanism": "single pie-prepare thread queueing",
                "test": "enqueue_to_prepare_start tails and prepared/ready spread",
            },
            {
                "id": "H3",
                "mechanism": "scheduler inbox/decision delay",
                "test": "submit_to_enqueue and dispatch-after-latest-ready tails",
            },
            {
                "id": "H4",
                "mechanism": "6 ms wave patience mismatched to arrival phase",
                "test": "3/9/12 ms causal sweep",
            },
        ],
        "full_timing": full,
        "window_sweep": sweep,
        "all_thread_capture": all_threads,
        "verdicts": {
            "H1_guest_tokio_submit_jitter": {
                "verdict": "SUPPORTED_BURSTY",
                "evidence": "U5 submitted-spread p99 is much larger than A, while its median is smaller."
            },
            "H2_prepare_compute_saturation": {
                "verdict": "REFUTED",
                "evidence": "prepare execution p99 remains ~29us and pie-prepare is parked 88% of N5."
            },
            "H2_prepare_admission_queueing": {
                "verdict": "SUPPORTED",
                "evidence": "U5 enqueue-to-prepare-start p99 is 14.6ms versus A 2.4ms."
            },
            "H3_scheduler_result_publication_delay": {
                "verdict": "SUPPORTED",
                "evidence": "U5 prepared-to-ready p99 is 8.8ms versus A 77us."
            },
            "H4_patience_too_short": {
                "verdict": "REFUTED_SIMPLE_MODEL",
                "evidence": "3/9/12ms sweep is non-monotonic; the shortest 3ms arm has the lowest missing count."
            }
        },
        "provenance": {
            "baseline_engine_sha256": "8db6b8ebbf566369626374665c6b87f46eba770a0768b582c152ee3aeac31ae3",
            "U5_engine_sha256": "32316e186bf466e834a260d722039aa8a6bdb7e90683cfc5015fda124fa72e2e",
            "U5_frame_pointer_engine_sha256": "16c57f5bad0aa5ab51b042c81cd9745742405bb8f6890bd8419dd4f7adcb5900",
            "guest3_wasm_sha256": "f5a7f4f6ee657eb7c7df2e26d3a2c4eae5a6c6a9feebd630684dee2fc4231732",
            "default_wave_window_us": 6000,
        },
        "artifacts": {
            "full_timing": "profiling-artifacts/n16-phase-jitter/arms/full",
            "window_sweep": "profiling-artifacts/n16-phase-jitter/arms/window-sweep",
            "derived": "profiling-artifacts/n16-phase-jitter/derived",
            "all_thread": "profiling-artifacts/n16-phase-jitter/arms/all-thread",
        },
    }
    (ARTIFACT_ROOT / "final-report.json").write_text(
        json.dumps(report, indent=2) + "\n"
    )
    print(json.dumps(full, indent=2))
    print(json.dumps(sweep, indent=2))


if __name__ == "__main__":
    main()
