#!/usr/bin/env python3
"""Analyze N14 KV mutex holder forensics."""

from __future__ import annotations

import csv
import json
import math
import re
import statistics
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from analyze_n12 import n5_battery


ROOT = Path(__file__).resolve().parents[1]
ARTIFACT_ROOT = ROOT / "profiling-artifacts" / "n14-kv-holder"
G1 = ARTIFACT_ROOT / "gates" / "g1"
G2 = ARTIFACT_ROOT / "gates" / "g2"
TRACE = ARTIFACT_ROOT / "arms" / "trace"
DERIVED = ARTIFACT_ROOT / "derived"

RUNS = (
    "baseline-original",
    "baseline-instrumented-off",
    "b2-original",
    "b2-instrumented-off",
)

CALL_SITES = [
    ("runtime/engine/src/inferlet/host/forward.rs:355", "host-other"),
    *[
        (f"runtime/engine/src/inferlet/host/kv_working_set.rs:{line}", "host-working-set")
        for line in (31, 48, 65, 89, 111, 137)
    ],
    ("runtime/engine/src/inferlet/process/preemption.rs:161", "preemption-suspend|preemption-restore"),
    ("runtime/engine/src/inferlet/process/preemption.rs:196", "preemption-suspend|preemption-restore"),
    ("runtime/engine/src/inferlet/process/preemption.rs:481", "preemption-suspend"),
    ("runtime/engine/src/inferlet/process/preemption.rs:540", "preemption-suspend"),
    ("runtime/engine/src/inferlet/process/preemption.rs:564", "preemption-restore"),
    ("runtime/engine/src/inferlet/process/preemption.rs:618", "preemption-restore"),
    ("runtime/engine/src/pipeline/fire.rs:114", "reclaim"),
    *[
        (f"runtime/engine/src/pipeline/fire.rs:{line}", "host-other")
        for line in (
            671,
            784,
            952,
            998,
            1037,
            1230,
            1568,
            1758,
            1772,
            1817,
            1844,
            1903,
            1944,
            2008,
        )
    ],
    *[
        (f"runtime/engine/src/pipeline/offload.rs:{line}", "host-other")
        for line in (1190, 1317, 1347, 1352, 1372, 1412, 1422, 1435, 1452, 1469)
    ],
    ("runtime/engine/src/server/handler.rs:48", "other"),
    ("runtime/engine/src/store/kv/working_set.rs:84", "host-working-set"),
    *[
        (f"runtime/engine/src/store/reclaim.rs:{line}", "reclaim")
        for line in (1953, 1960, 1967, 1979, 1986)
    ],
    ("runtime/engine/src/store/registry.rs:264", "scheduler"),
    ("runtime/engine/src/store.rs:96", "other"),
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
        "close_failures": len(
            re.findall(
                r"scheduler close_(?:instance|channel) (?:failed|skipped)",
                text,
            )
        ),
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
    }


def battery(root: Path, name: str) -> dict[str, Any]:
    return {
        **n5_battery(
            root / f"{name}.json",
            root / f"{name}.fire-timing.ndjson",
        ),
        **diagnostics(root / f"{name}.log"),
    }


def trace_data(name: str) -> dict[str, Any]:
    payload = json.loads((TRACE / f"{name}.json").read_text())
    summary = payload["summary"]
    epoch_us = (
        int(summary["config"]["client timing epoch monotonic ns"]) / 1_000
    )
    wall_s = float(summary["wall_s"])
    start_us = epoch_us + wall_s * 0.30 * 1_000_000
    end_us = epoch_us + wall_s * 0.70 * 1_000_000
    records = []
    with (TRACE / f"{name}.kv-lock.csv").open() as stream:
        for row in csv.DictReader(stream):
            acquire_us = float(row["t_acquire_us"])
            if start_us <= acquire_us < end_us:
                records.append(
                    {
                        "acquire_us": acquire_us,
                        "wait_us": float(row["wait_ns"]) / 1_000,
                        "hold_us": float(row["hold_ns"]) / 1_000,
                        "tag": row["tag"],
                    }
                )
    timing = [
        json.loads(line)
        for line in (TRACE / f"{name}.fire-timing.ndjson").read_text().splitlines()
        if line
    ]
    waves = sorted(
        [
            row
            for row in timing
            if row.get("event") == "scheduler_wave"
            and start_us <= float(row["dispatch_started_us"]) < end_us
        ],
        key=lambda row: float(row["dispatch_started_us"]),
    )
    return {
        "payload": payload,
        "battery": battery(TRACE, name),
        "start_us": start_us,
        "end_us": end_us,
        "duration_s": (end_us - start_us) / 1_000_000,
        "records": records,
        "waves": waves,
    }


def waiter_count(hold: dict[str, Any], records: list[dict[str, Any]]) -> int:
    hold_start = hold["acquire_us"]
    hold_end = hold_start + hold["hold_us"]
    return sum(
        1
        for waiter in records
        if waiter is not hold
        and waiter["wait_us"] > 0
        and waiter["acquire_us"] - waiter["wait_us"] < hold_end
        and waiter["acquire_us"] > hold_start
    )


def analyze_trace_run(name: str) -> dict[str, Any]:
    data = trace_data(name)
    records = data["records"]
    long_holds = [record for record in records if record["hold_us"] >= 2_000]
    per_tag = {}
    for tag in sorted({record["tag"] for record in records}):
        values = [
            record["hold_us"] for record in records if record["tag"] == tag
        ]
        per_tag[tag] = {
            "count": len(values),
            "count_per_second": len(values) / data["duration_s"],
            "hold_us": distribution(values),
        }
    waiters = [waiter_count(hold, records) for hold in long_holds]
    previous_dispatch = data["start_us"]
    burst_rows = []
    overlap_tags = Counter()
    for index, wave in enumerate(data["waves"]):
        dispatch = float(wave["dispatch_started_us"])
        formation_start = previous_dispatch
        formation_end = dispatch
        overlapping = [
            hold
            for hold in long_holds
            if hold["acquire_us"] < formation_end
            and hold["acquire_us"] + hold["hold_us"] > formation_start
        ]
        occupied_us = sum(
            max(
                0.0,
                min(record["acquire_us"] + record["hold_us"], formation_end)
                - max(record["acquire_us"], formation_start),
            )
            for record in records
        )
        is_burst = int(wave["missing_pipelines"]) >= 32
        if is_burst:
            overlap_tags.update(hold["tag"] for hold in overlapping)
        burst_rows.append(
            {
                "wave_index": index,
                "dispatch_started_us": dispatch,
                "formation_start_us": formation_start,
                "formation_end_us": formation_end,
                "batch_size": wave["batch_size"],
                "missing_pipelines": wave["missing_pipelines"],
                "deferred_pipelines": wave["deferred_pipelines"],
                "is_burst": int(is_burst),
                "long_hold_overlap_count": len(overlapping),
                "thresholded_utilization": (
                    occupied_us / (formation_end - formation_start)
                    if formation_end > formation_start
                    else 0.0
                ),
            }
        )
        previous_dispatch = dispatch
    path = DERIVED / f"{name}.n5-wave-holder-correlation.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(
            stream,
            fieldnames=list(burst_rows[0]),
            lineterminator="\n",
        )
        writer.writeheader()
        writer.writerows(burst_rows)
    bursts = [row for row in burst_rows if row["is_burst"]]
    bucket_utilization = []
    bucket_start = data["start_us"]
    while bucket_start < data["end_us"]:
        bucket_end = min(bucket_start + 50_000, data["end_us"])
        occupied_us = sum(
            max(
                0.0,
                min(record["acquire_us"] + record["hold_us"], bucket_end)
                - max(record["acquire_us"], bucket_start),
            )
            for record in records
        )
        bucket_utilization.append(occupied_us / (bucket_end - bucket_start))
        bucket_start = bucket_end
    metadata = json.loads(
        (TRACE / f"{name}.kv-lock.csv.meta.json").read_text()
    )
    return {
        "name": name,
        "battery": data["battery"],
        "gate_status": "conditional",
        "records_in_n5": len(records),
        "ring_dropped": metadata["dropped"],
        "per_tag": per_tag,
        "all_recorded_hold_us": distribution(
            [record["hold_us"] for record in records]
        ),
        "long_holds": {
            "count": len(long_holds),
            "count_per_second": len(long_holds) / data["duration_s"],
            "duration_us": (
                distribution([hold["hold_us"] for hold in long_holds])
                if long_holds
                else None
            ),
            "waiters": distribution(waiters) if waiters else None,
        },
        "bursts": {
            "count": len(bursts),
            "overlap_count": sum(
                row["long_hold_overlap_count"] > 0 for row in bursts
            ),
            "overlap_fraction": (
                sum(row["long_hold_overlap_count"] > 0 for row in bursts)
                / len(bursts)
                if bursts
                else None
            ),
            "utilization": (
                distribution(
                    [row["thresholded_utilization"] for row in bursts]
                )
                if bursts
                else None
            ),
            "dominant_overlap_tag": (
                overlap_tags.most_common(1)[0][0] if overlap_tags else None
            ),
        },
        "utilization_50ms": distribution(bucket_utilization),
        "wave_csv": str(path.relative_to(ROOT)),
    }


def aggregate_arm(
    arm: str,
    run_results: list[dict[str, Any]],
) -> dict[str, Any]:
    names = [f"{arm}-r1", f"{arm}-r2"]
    data = [trace_data(name) for name in names]
    records = [record for item in data for record in item["records"]]
    duration_s = sum(item["duration_s"] for item in data)
    long_holds = [record for record in records if record["hold_us"] >= 2_000]
    waiters = [
        waiter_count(hold, item["records"])
        for item in data
        for hold in item["records"]
        if hold["hold_us"] >= 2_000
    ]
    per_tag = {}
    for tag in sorted({record["tag"] for record in records}):
        values = [
            record["hold_us"] for record in records if record["tag"] == tag
        ]
        per_tag[tag] = {
            "count": len(values),
            "count_per_second": len(values) / duration_s,
            "hold_us": distribution(values),
        }
    burst_count = sum(run["bursts"]["count"] for run in run_results)
    overlap_count = sum(
        run["bursts"]["overlap_count"] for run in run_results
    )
    burst_utilization = []
    for run in run_results:
        path = ROOT / run["wave_csv"]
        with path.open() as stream:
            burst_utilization.extend(
                float(row["thresholded_utilization"])
                for row in csv.DictReader(stream)
                if int(row["is_burst"])
            )
    return {
        "records_in_n5": len(records),
        "duration_s": duration_s,
        "per_tag": per_tag,
        "all_recorded_hold_us": distribution(
            [record["hold_us"] for record in records]
        ),
        "long_holds": {
            "count": len(long_holds),
            "count_per_second": len(long_holds) / duration_s,
            "duration_us": distribution(
                [hold["hold_us"] for hold in long_holds]
            ),
            "waiters": distribution(waiters),
        },
        "bursts": {
            "count": burst_count,
            "overlap_count": overlap_count,
            "overlap_fraction": overlap_count / burst_count,
            "utilization": distribution(burst_utilization),
            "fraction_utilization_at_least_70pct": sum(
                value >= 0.70 for value in burst_utilization
            )
            / len(burst_utilization),
        },
    }


def main() -> None:
    g1_runs = {
        name: {
            **battery(G1, name),
        }
        for name in RUNS
    }
    g1_arms = {}
    for arm in ("baseline", "b2"):
        original = g1_runs[f"{arm}-original"]["whole_tok_per_s"]
        instrumented = g1_runs[f"{arm}-instrumented-off"][
            "whole_tok_per_s"
        ]
        delta = instrumented / original - 1.0
        g1_arms[arm] = {
            "original_whole_tok_per_s": original,
            "instrumented_off_whole_tok_per_s": instrumented,
            "delta_fraction": delta,
            "passed": abs(delta) <= 0.005,
        }
    g2_runs = {
        arm: battery(G2, f"{arm}-trace-on")
        for arm in ("baseline", "b2")
    }
    g2_arms = {}
    for arm in ("baseline", "b2"):
        trace_off = g1_runs[f"{arm}-instrumented-off"][
            "whole_tok_per_s"
        ]
        trace_on = g2_runs[arm]["whole_tok_per_s"]
        delta = trace_on / trace_off - 1.0
        g2_arms[arm] = {
            "trace_off_whole_tok_per_s": trace_off,
            "trace_on_whole_tok_per_s": trace_on,
            "delta_fraction": delta,
            "passed": abs(delta) <= 0.005,
        }
    trace_runs = {
        arm: [
            analyze_trace_run(f"{arm}-r1"),
            analyze_trace_run(f"{arm}-r2"),
        ]
        for arm in ("baseline", "b2")
    }
    aggregate = {
        arm: aggregate_arm(arm, trace_runs[arm])
        for arm in ("baseline", "b2")
    }
    b2_bursts = aggregate["b2"]["bursts"]
    convoy_confirmed = (
        b2_bursts["overlap_fraction"] >= 0.60
        and aggregate["b2"]["long_holds"]["count_per_second"]
        > aggregate["baseline"]["long_holds"]["count_per_second"]
    )
    saturation_confirmed = (
        b2_bursts["utilization"]["p50"] >= 0.70
        and aggregate["b2"]["all_recorded_hold_us"]["p99"] < 1_000
    )
    mechanism = (
        "MIXED"
        if convoy_confirmed and saturation_confirmed
        else (
            "CONVOY"
            if convoy_confirmed
            else ("SATURATION" if saturation_confirmed else "NEITHER")
        )
    )
    report = {
        "schema": 1,
        "round": "N14 KV mutex holder forensics",
        "status": "complete-under-G1-override-low50-failed",
        "provenance": {
            "predictions_commit": "d554545d",
            "instrumentation_commit": "0297385f",
            "G1_override_commit": "9621213b",
            "baseline_instrumented_commit": "09b00c12",
            "baseline_code_commit": "de54822a",
            "b2_code_commit": "5a65430e",
            "baseline_original_engine_sha256": "8db6b8ebbf566369626374665c6b87f46eba770a0768b582c152ee3aeac31ae3",
            "baseline_instrumented_engine_sha256": "485aad91d374498092c105d6e869f96cf42d931ea72657c3b328a9f99714692f",
            "b2_original_engine_sha256": "c95e75d481a41d7502dbe10bcd81e78c2c9d9ca5ebaa748c7f4f9b1f845080dd",
            "b2_instrumented_engine_sha256": "23f17b1c0e81bd4e478108c0e01e644034a25797ef864090c7414fb2807f2146",
            "guest3_wasm_sha256": "f5a7f4f6ee657eb7c7df2e26d3a2c4eae5a6c6a9feebd630684dee2fc4231732",
        },
        "G1": {
            "threshold_fraction": 0.005,
            "runs": g1_runs,
            "arms": g1_arms,
            "passed": all(arm["passed"] for arm in g1_arms.values()),
            "verdict": "FAIL",
            "override": "operator-accepted before trace-on arms",
        },
        "G2": {
            "threshold_fraction": 0.005,
            "runs": g2_runs,
            "arms": g2_arms,
            "passed": all(arm["passed"] for arm in g2_arms.values()),
            "verdict": "FAIL",
            "gate_status": "conditional",
        },
        "measurement": {
            "status": "complete",
            "gate_status": "conditional",
            "runs": trace_runs,
            "aggregate": aggregate,
        },
        "low_threshold_diagnostic": {
            "status": "FAILED",
            "baseline": "segmentation fault before result/trace dump",
            "b2": "not run after baseline diagnostic failure",
            "requested_window_s": 5,
            "threshold_us": 50,
        },
        "mechanism_verdict": mechanism,
        "rules": {
            "convoy_confirmed": convoy_confirmed,
            "saturation_confirmed": saturation_confirmed,
            "b2_burst_long_hold_overlap_fraction": b2_bursts[
                "overlap_fraction"
            ],
            "b2_burst_utilization_p50": b2_bursts["utilization"]["p50"],
            "b2_recorded_hold_p99_us": aggregate["b2"][
                "all_recorded_hold_us"
            ]["p99"],
        },
        "decomposition": {
            "baseline_long_hold_rate_per_second": aggregate["baseline"][
                "long_holds"
            ]["count_per_second"],
            "b2_long_hold_rate_per_second": aggregate["b2"]["long_holds"][
                "count_per_second"
            ],
            "baseline_long_hold_duration_us": aggregate["baseline"][
                "long_holds"
            ]["duration_us"],
            "b2_long_hold_duration_us": aggregate["b2"]["long_holds"][
                "duration_us"
            ],
            "baseline_waiters_per_long_hold": aggregate["baseline"][
                "long_holds"
            ]["waiters"],
            "b2_waiters_per_long_hold": aggregate["b2"]["long_holds"][
                "waiters"
            ],
        },
        "call_site_mapping": [
            {"site": site, "tag": tag} for site, tag in CALL_SITES
        ],
        "production_lock_sites": len(CALL_SITES),
        "instrumentation": {
            "ring_capacity": 1_048_576,
            "default_threshold_us": 250,
            "trace_off": "cached enable check plus original plain Mutex::lock path",
            "dump": "runtime shutdown after measured wall",
        },
        "limitations": [
            "G1 failed for both code bases and was explicitly overridden.",
            "G2 failed for both code bases; all holder magnitudes are conditional.",
            "The 50us/5s baseline diagnostic segfaulted before dump, so total-rate x mean-hold saturation estimation is unavailable.",
            "The 250us threshold undercounts short uncontended holds.",
        ],
        "artifacts": {
            "predictions": "profiling-artifacts/n14-kv-holder/predictions.json",
            "G1_override": "profiling-artifacts/n14-kv-holder/g1-override.json",
            "G1": "profiling-artifacts/n14-kv-holder/gates/g1",
            "G2": "profiling-artifacts/n14-kv-holder/gates/g2",
            "trace": "profiling-artifacts/n14-kv-holder/arms/trace",
            "derived": "profiling-artifacts/n14-kv-holder/derived",
            "low50_failure": "profiling-artifacts/n14-kv-holder/arms/low50/baseline-low50.log",
            "binaries": "profiling-artifacts/n14-kv-holder/binaries",
        },
    }
    (ARTIFACT_ROOT / "final-report.json").write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n"
    )


if __name__ == "__main__":
    main()
