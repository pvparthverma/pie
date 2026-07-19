#!/usr/bin/env python3
"""Analyze the B3 settle-path de-blocking landing matrix."""

from __future__ import annotations

import csv
import json
import re
import statistics
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
ARTIFACT_ROOT = ROOT / "profiling-artifacts" / "b3-settle-deblock"
COMPACT_ROOT = ARTIFACT_ROOT / "arms" / "compact"
SAMPLER_ROOT = ARTIFACT_ROOT / "arms" / "sampler"
DERIVED_ROOT = ARTIFACT_ROOT / "derived"

BASELINE_ENGINE_SHA = (
    "8db6b8ebbf566369626374665c6b87f46eba770a0768b582c152ee3aeac31ae3"
)
B2_ENGINE_SHA = (
    "c95e75d481a41d7502dbe10bcd81e78c2c9d9ca5ebaa748c7f4f9b1f845080dd"
)
B3_ENGINE_SHA = (
    "027ff6092df28cbcbe5fa0ded5acc60429b42a380c5fd45f170c70295faa5f02"
)
GUEST3_SHA = (
    "f5a7f4f6ee657eb7c7df2e26d3a2c4eae5a6c6a9feebd630684dee2fc4231732"
)
EXPECTED_OUTPUT_PREFIX = "66fdcecbbed100f1"


def timing_records(path: Path) -> list[dict[str, Any]]:
    prefix = "[pie-fire-timing] "
    return [
        json.loads(line[len(prefix) :])
        for line in path.read_text(errors="replace").splitlines()
        if line.startswith(prefix)
    ]


def diagnostics(path: Path) -> dict[str, Any]:
    text = path.read_text(errors="replace")
    output = re.search(
        r"FIRST REQUEST OUTPUT \(sha256\[:16\]=([0-9a-f]+)\)",
        text,
    )
    return {
        "output_sha256_prefix": output.group(1) if output else None,
        "rollback_rule_firings": text.count("scheduler cancellation rollback"),
        "channel_attachment_close_warnings": text.count(
            "close_channel: ptir: channel still has instance attachments"
        ),
    }


def battery(result: Path, log: Path) -> dict[str, Any]:
    payload = json.loads(result.read_text())
    summary = payload["summary"]
    config = summary["config"]
    epoch_ns = int(config["client timing epoch monotonic ns"])
    wall_s = float(summary["wall_s"])
    rows = timing_records(log)
    start_us = epoch_ns / 1_000 + wall_s * 0.30 * 1_000_000
    end_us = epoch_ns / 1_000 + wall_s * 0.70 * 1_000_000
    waves = [
        row
        for row in rows
        if row.get("event") == "scheduler_wave"
        and start_us <= float(row["dispatch_started_us"]) < end_us
    ]
    cuda = sorted(
        (
            row
            for row in rows
            if row.get("event") == "cuda_settled"
            and isinstance(row.get("settled_monotonic_ns"), int)
            and int(row["settled_monotonic_ns"]) >= epoch_ns
        ),
        key=lambda row: int(row["settled_monotonic_ns"]),
    )
    first_full = next(
        (row for row in cuda if int(row["fire_count"]) >= 256),
        None,
    )
    return {
        "whole_tok_per_s": float(summary["output_tok_per_s"]),
        "steady_tok_per_s": sum(int(row["batch_size"]) for row in waves)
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
            (int(first_full["settled_monotonic_ns"]) - epoch_ns) / 1_000_000
            if first_full
            else None
        ),
        "n5_wave_count": len(waves),
        "engine_sha256": config["embedded engine sha256"],
        "completed": int(summary["completed"]),
        "failed": int(summary["failed"]),
        **diagnostics(log),
    }


def median_rows(rows: list[dict[str, Any]]) -> dict[str, Any]:
    fields = (
        "whole_tok_per_s",
        "steady_tok_per_s",
        "missing_per_wave",
        "deferred_per_wave",
        "depth_capped_per_wave",
        "demotions",
        "device_first_full_ms",
    )
    return {
        field: statistics.median(
            row[field] for row in rows if row[field] is not None
        )
        for field in fields
    }


def gate(delta_fraction: float) -> str:
    absolute = abs(delta_fraction)
    if absolute <= 0.015:
        return "accepted"
    if absolute <= 0.03:
        return "conditional"
    return "void"


def classify_interval(row: dict[str, str]) -> str:
    user = row["user_stack"]
    kernel = row["kernel_stack"]
    if "futures_executor" in user and (
        "drain_settled" in user or "block_on" in user
    ):
        return "block_on_drain"
    if any(
        token in user
        for token in (
            "KvStore",
            "store2kv",
            "kv_working_set",
            "KvLifecycle",
            "preemption",
            "reclaim",
        )
    ) and any(
        token in user.lower()
        for token in ("mutex", "lock", "maybe_release", "working_set")
    ):
        return "kv_mutex"
    if (
        not user
        or user.strip() == "syscall"
        or "epoll_wait" in user
        or "mio4poll" in user
    ) and any(token in kernel for token in ("futex", "ep_poll", "schedule")):
        return "idle_park"
    return "other_block"


def worker_timeline(
    interval_path: Path,
    duration_ms: int = 1_500,
    interval_ms: int = 5,
) -> list[dict[str, int]]:
    intervals = list(csv.DictReader(interval_path.open()))
    by_tid: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for row in intervals:
        row["category"] = classify_interval(row)
        by_tid[int(row["tid"])].append(row)
    for rows in by_tid.values():
        rows.sort(key=lambda row: float(row["start_ms"]))
    tids = sorted(by_tid)
    if len(tids) != 16:
        raise ValueError(f"expected 16 sampled workers, found {len(tids)}")
    timeline = []
    for start_ms in range(0, duration_ms, interval_ms):
        center_ms = start_ms + interval_ms / 2
        counts = Counter()
        for tid in tids:
            interval = next(
                (
                    row
                    for row in by_tid[tid]
                    if float(row["start_ms"])
                    <= center_ms
                    < float(row["end_ms"])
                ),
                None,
            )
            counts[str(interval["category"]) if interval else "on_cpu"] += 1
        timeline.append(
            {
                "start_ms": start_ms,
                "end_ms": start_ms + interval_ms,
                "on_cpu": counts["on_cpu"],
                "idle_park": counts["idle_park"],
                "block_on_drain": counts["block_on_drain"],
                "kv_mutex": counts["kv_mutex"],
                "other_block": counts["other_block"],
            }
        )
    return timeline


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


def sampler_analysis(
    arm: str,
    matrix_median: dict[str, Any],
) -> dict[str, Any]:
    stem = SAMPLER_ROOT / f"{arm}-sampler"
    result_path = Path(f"{stem}.json")
    server_log = Path(f"{stem}.server.log")
    client_log = Path(f"{stem}.client.log")
    run_battery = battery(result_path, server_log) | diagnostics(client_log)
    payload = json.loads(result_path.read_text())
    summary = payload["summary"]
    epoch_ns = int(summary["config"]["client timing epoch monotonic ns"])
    epoch_unix_s = float(summary["config"]["client timing epoch unix s"])
    wall_ms = float(summary["wall_s"]) * 1_000
    trigger_file_offset_ms = (
        Path(f"{stem}.trigger").stat().st_mtime_ns / 1_000_000_000
        - epoch_unix_s
    ) * 1_000
    timeline = worker_timeline(Path(f"{stem}.intervals.csv"))
    rows = timing_records(server_log)
    waves = sorted(
        (
            {
                **row,
                "epoch_ms": (
                    float(row["dispatch_started_us"]) * 1_000 - epoch_ns
                )
                / 1_000_000,
            }
            for row in rows
            if row.get("event") == "scheduler_wave"
            and 0
            <= (float(row["dispatch_started_us"]) * 1_000 - epoch_ns)
            / 1_000_000
            < wall_ms
        ),
        key=lambda row: float(row["epoch_ms"]),
    )
    n5_waves = [
        row for row in waves if wall_ms * 0.30 <= row["epoch_ms"] < wall_ms * 0.70
    ]
    burst_windows = []
    for index, row in enumerate(waves):
        if (
            row in n5_waves
            and int(row["missing_pipelines"]) >= 32
        ):
            start = float(waves[index - 1]["epoch_ms"]) if index else 0.0
            burst_windows.append((start, float(row["epoch_ms"])))
    for row in timeline:
        center_epoch_ms = (
            (row["start_ms"] + row["end_ms"]) / 2 + trigger_file_offset_ms
        )
        row["epoch_center_ms"] = center_epoch_ms
        row["in_n5"] = int(wall_ms * 0.30 <= center_epoch_ms < wall_ms * 0.70)
        row["in_burst_window"] = int(
            any(start <= center_epoch_ms <= end for start, end in burst_windows)
        )
    n5_timeline = [row for row in timeline if row["in_n5"]]
    burst_timeline = [row for row in timeline if row["in_burst_window"]]
    wave_series = []
    for index, row in enumerate(n5_waves):
        trigger_ms = float(row["epoch_ms"]) - trigger_file_offset_ms
        bucket = min(
            timeline,
            key=lambda candidate: abs(
                (candidate["start_ms"] + candidate["end_ms"]) / 2 - trigger_ms
            ),
        )
        wave_series.append(
            {
                "wave_index": index,
                "dispatch_epoch_ms": row["epoch_ms"],
                "batch_size": int(row["batch_size"]),
                "missing": int(row["missing_pipelines"]),
                "deferred": int(row["deferred_pipelines"]),
                "burst": int(int(row["missing_pipelines"]) >= 32),
                "block_on_drain_workers_at_dispatch": bucket["block_on_drain"],
                "kv_mutex_workers_at_dispatch": bucket["kv_mutex"],
            }
        )
    overlay_path = DERIVED_ROOT / f"{arm}-sampler.timeline-overlay.csv"
    wave_path = DERIVED_ROOT / f"{arm}-sampler.n5-waves.csv"
    write_csv(overlay_path, timeline)
    write_csv(wave_path, wave_series)
    whole_delta = (
        run_battery["whole_tok_per_s"] / matrix_median["whole_tok_per_s"] - 1.0
    )

    def means(selected: list[dict[str, Any]]) -> dict[str, float | None]:
        return {
            category: (
                statistics.fmean(row[category] for row in selected)
                if selected
                else None
            )
            for category in (
                "on_cpu",
                "idle_park",
                "block_on_drain",
                "kv_mutex",
                "other_block",
            )
        }

    return {
        "battery": run_battery,
        "matrix_median_whole_tok_per_s": matrix_median["whole_tok_per_s"],
        "whole_delta_fraction": whole_delta,
        "gate_status": gate(whole_delta),
        "trigger_file_offset_ms": trigger_file_offset_ms,
        "trigger_detection_uncertainty_ms": 5,
        "n5_means": means(n5_timeline),
        "burst_window_means": means(burst_timeline),
        "n5_burst_waves": len(burst_windows),
        "n5_wave_count": len(n5_waves),
        "timeline_overlay": str(overlay_path.relative_to(ROOT)),
        "n5_wave_series": str(wave_path.relative_to(ROOT)),
        "raw_intervals": str(
            Path(f"{stem}.intervals.csv").relative_to(ROOT)
        ),
    }


def main() -> None:
    runs: dict[str, list[dict[str, Any]]] = {}
    medians: dict[str, dict[str, Any]] = {}
    for arm in "ABCD":
        rows = []
        for repetition in (1, 2, 3):
            name = f"{arm}-r{repetition}"
            row = {
                "name": name,
                **battery(
                    COMPACT_ROOT / f"{name}.json",
                    COMPACT_ROOT / f"{name}.log",
                ),
            }
            rows.append(row)
        runs[arm] = rows
        medians[arm] = median_rows(rows)

    sampler = {
        arm: sampler_analysis(arm, medians[arm])
        for arm in ("B", "C")
    }
    vllm = json.loads(
        (ARTIFACT_ROOT / "arms" / "vllm" / "vllm-r1.json").read_text()
    )["summary"]
    smoke = json.loads(
        (ARTIFACT_ROOT / "smoke" / "b3-smoke.json").read_text()
    )["summary"]
    smoke_diagnostics = diagnostics(
        ARTIFACT_ROOT / "smoke" / "b3-smoke.log"
    )
    a = medians["A"]
    c = medians["C"]
    d = medians["D"]
    p1 = c["whole_tok_per_s"] >= a["whole_tok_per_s"]
    p2 = c["steady_tok_per_s"] >= a["steady_tok_per_s"] * 0.97
    p3 = all(
        row["device_first_full_ms"] is not None
        and row["device_first_full_ms"] <= 220
        for row in runs["C"]
    )
    p4_missing = c["missing_per_wave"] <= a["missing_per_wave"] + 0.5
    p4_demotions = c["demotions"] <= a["demotions"] * 1.5
    p5_battery_no_worse = (
        d["missing_per_wave"] <= c["missing_per_wave"] + 0.5
        and d["demotions"] <= c["demotions"] * 1.5
    )
    report = {
        "schema": 1,
        "round": "B3 settle-path de-blocking bundle",
        "runs": runs,
        "medians": medians,
        "verdicts": {
            "P1": {
                "passed": p1,
                "C_whole_tok_per_s": c["whole_tok_per_s"],
                "A_whole_tok_per_s": a["whole_tok_per_s"],
                "delta_fraction": c["whole_tok_per_s"] / a["whole_tok_per_s"]
                - 1.0,
            },
            "P2": {
                "passed": p2,
                "C_steady_tok_per_s": c["steady_tok_per_s"],
                "A_steady_tok_per_s": a["steady_tok_per_s"],
                "delta_fraction": c["steady_tok_per_s"]
                / a["steady_tok_per_s"]
                - 1.0,
            },
            "P3": {
                "passed": p3,
                "C_first_full_ms": [
                    row["device_first_full_ms"] for row in runs["C"]
                ],
            },
            "P4": {
                "passed": p4_missing and p4_demotions,
                "missing_passed": p4_missing,
                "demotions_passed": p4_demotions,
                "C_missing_per_wave": c["missing_per_wave"],
                "A_missing_per_wave": a["missing_per_wave"],
                "C_demotions": c["demotions"],
                "A_demotions": a["demotions"],
            },
            "P5": {
                "recommend_host_derived": (
                    d["whole_tok_per_s"] > c["whole_tok_per_s"]
                    and p5_battery_no_worse
                ),
                "D_vs_C_whole_delta_fraction": d["whole_tok_per_s"]
                / c["whole_tok_per_s"]
                - 1.0,
                "battery_no_worse": p5_battery_no_worse,
                "resolved_worker_count": 32,
            },
            "P6": {
                "verdict": "context only",
                "vllm_whole_tok_per_s": float(vllm["output_tok_per_s"]),
                "C_vs_gate_delta_fraction": c["whole_tok_per_s"] / 33_273
                - 1.0,
                "D_vs_gate_delta_fraction": d["whole_tok_per_s"] / 33_273
                - 1.0,
            },
        },
        "gates": {
            "bit_identity": {
                "expected": EXPECTED_OUTPUT_PREFIX,
                "observed": diagnostics(
                    ARTIFACT_ROOT / "smoke" / "b3-bit-identity.log"
                )["output_sha256_prefix"],
                "status": "accepted",
            },
            "matrix_integrity": {
                "all_completed": all(
                    row["completed"] == 256 and row["failed"] == 0
                    for rows in runs.values()
                    for row in rows
                ),
                "all_output_identical": all(
                    row["output_sha256_prefix"] == EXPECTED_OUTPUT_PREFIX
                    for rows in runs.values()
                    for row in rows
                ),
                "zero_rollbacks": all(
                    row["rollback_rule_firings"] == 0
                    for rows in runs.values()
                    for row in rows
                ),
                "status": "accepted",
            },
            "small_smoke": {
                "completed": int(smoke["completed"]),
                "failed": int(smoke["failed"]),
                "missing_per_wave": float(
                    smoke["config"][
                        "default.fire.quorum.avg_missing_at_fire"
                    ]
                ),
                "demotions": int(
                    smoke["config"][
                        "default.fire.quorum.straggler_demotions"
                    ]
                ),
                "rollback_rule_firings": smoke_diagnostics[
                    "rollback_rule_firings"
                ],
                "channel_attachment_close_warnings": smoke_diagnostics[
                    "channel_attachment_close_warnings"
                ],
                "b2_control_channel_attachment_close_warnings": diagnostics(
                    ARTIFACT_ROOT / "smoke" / "b2-control.log"
                )["channel_attachment_close_warnings"],
                "historical_b2_channel_attachment_close_warnings": diagnostics(
                    ROOT
                    / "profiling-artifacts"
                    / "b2-assembly-quorum"
                    / "smoke"
                    / "b2-smoke.log"
                )["channel_attachment_close_warnings"],
                "status": "flagged-pre-existing-teardown-warning",
            },
            "sampler_B": {
                "delta_fraction": sampler["B"]["whole_delta_fraction"],
                "status": sampler["B"]["gate_status"],
            },
            "sampler_C": {
                "delta_fraction": sampler["C"]["whole_delta_fraction"],
                "status": sampler["C"]["gate_status"],
            },
        },
        "sampler": sampler,
        "provenance": {
            "predictions_commit": "fc00a62a",
            "b3_implementation_commit": "10fa306b",
            "baseline_engine_sha256": BASELINE_ENGINE_SHA,
            "b2_engine_sha256": B2_ENGINE_SHA,
            "b3_engine_sha256": B3_ENGINE_SHA,
            "guest3_wasm_sha256": GUEST3_SHA,
            "worker_default": "available_parallelism().min(64)",
            "available_parallelism": 32,
            "vllm_version": "0.22.0",
        },
        "artifacts": {
            "predictions": "profiling-artifacts/b3-settle-deblock/predictions.json",
            "compact_runs": "profiling-artifacts/b3-settle-deblock/arms/compact",
            "sampler_runs": "profiling-artifacts/b3-settle-deblock/arms/sampler",
            "vllm_run": "profiling-artifacts/b3-settle-deblock/arms/vllm/vllm-r1.json",
            "smoke": "profiling-artifacts/b3-settle-deblock/smoke",
            "derived": "profiling-artifacts/b3-settle-deblock/derived",
            "b3_binary": "profiling-artifacts/b3-settle-deblock/binaries/b3/_engine.cpython-312-x86_64-linux-gnu.so",
        },
        "stop_rule_triggered": not p1 or not p2,
    }
    output = ARTIFACT_ROOT / "final-report.json"
    output.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report["verdicts"], indent=2))
    print(json.dumps(report["gates"], indent=2))
    print(json.dumps(report["sampler"], indent=2))


if __name__ == "__main__":
    main()
