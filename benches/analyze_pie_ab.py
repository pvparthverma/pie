#!/usr/bin/env python3
"""Summarize paired Pie A/B runs collected with ledger timing."""

from __future__ import annotations

import argparse
import json
import re
import statistics
from pathlib import Path
from typing import Any

from analyze_gap_ledger import summarize_run, timing_records


FIRST_OUTPUT_RE = re.compile(r"FIRST REQUEST OUTPUT \(sha256\[:16\]=([0-9a-f]{16})\)")


def median(rows: list[dict[str, Any]], field: str) -> float:
    return statistics.median(float(row[field]) for row in rows)


def summarize_one(root: Path, arm: str, repetition: int, analysis_dir: Path) -> dict[str, Any]:
    result = root / f"{arm}-r{repetition}.json"
    log = root / f"{arm}-r{repetition}.log"
    timing = root / f"{arm}-r{repetition}.fire-timing.ndjson"
    payload = json.loads(result.read_text())
    run = {
        "engine": "pie",
        "repetition": repetition,
        "result": str(result),
        "summary": payload["summary"],
        "fire_timing": {"artifact": str(timing)},
    }
    run_summary, _traces = summarize_run(run, analysis_dir)
    n5 = run_summary["n5_steady"]
    epoch_ns = int(payload["summary"]["config"]["client timing epoch monotonic ns"])
    waves = [
        record
        for record in timing_records(timing)
        if record.get("event") == "scheduler_wave"
        and n5["start_s"]
        <= (int(record["dispatch_started_us"]) * 1_000 - epoch_ns) / 1_000_000_000.0
        < n5["end_s"]
    ]
    if not waves:
        raise RuntimeError(f"{result}: no steady waves")
    output_match = FIRST_OUTPUT_RE.search(log.read_text(errors="replace"))
    if output_match is None:
        raise RuntimeError(f"{log}: first-output SHA is missing")
    config = payload["summary"]["config"]
    return {
        "arm": arm,
        "repetition": repetition,
        "whole_tok_per_s": payload["summary"]["output_tok_per_s"],
        "steady_tok_per_s": n5["aggregate_tok_per_s"],
        "steady_waves": len(waves),
        "steady_mean_batch": statistics.fmean(float(row["batch_size"]) for row in waves),
        "steady_missing_per_wave": statistics.fmean(
            float(row["missing_pipelines"]) for row in waves
        ),
        "steady_deferred_per_wave": statistics.fmean(
            float(row["deferred_pipelines"]) for row in waves
        ),
        "steady_depth_capped_per_wave": statistics.fmean(
            float(row["depth_capped_pipelines"]) for row in waves
        ),
        "absolute_demotions": config["default.fire.quorum.straggler_demotions"],
        "first_request_sha256_prefix": output_match.group(1),
        "embedded_engine_sha256": config["embedded engine sha256"],
        "source_commit": config.get("source commit"),
        "ramp_end_s": next(
            row["end_s"] for row in run_summary["windows"] if row["name"] == "ramp"
        ),
        "drain_start_s": next(
            row["start_s"] for row in run_summary["windows"] if row["name"] == "drain"
        ),
        "wall_s": payload["summary"]["wall_s"],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", type=Path)
    parser.add_argument("--baseline", required=True)
    parser.add_argument("--candidate", required=True)
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--json-out", type=Path, required=True)
    args = parser.parse_args()

    analysis_dir = args.json_out.parent / "derived"
    analysis_dir.mkdir(parents=True, exist_ok=True)
    runs = [
        summarize_one(args.run_dir, arm, repetition, analysis_dir)
        for repetition in range(1, args.repetitions + 1)
        for arm in (args.baseline, args.candidate)
    ]
    by_arm = {
        arm: [row for row in runs if row["arm"] == arm]
        for arm in (args.baseline, args.candidate)
    }
    fields = (
        "whole_tok_per_s",
        "steady_tok_per_s",
        "steady_mean_batch",
        "steady_missing_per_wave",
        "steady_deferred_per_wave",
        "steady_depth_capped_per_wave",
        "absolute_demotions",
        "ramp_end_s",
        "drain_start_s",
        "wall_s",
    )
    arms = {
        arm: {
            **{field: median(rows, field) for field in fields},
            "first_request_sha256_prefixes": sorted(
                {row["first_request_sha256_prefix"] for row in rows}
            ),
            "embedded_engine_sha256es": sorted(
                {row["embedded_engine_sha256"] for row in rows}
            ),
        }
        for arm, rows in by_arm.items()
    }
    paired = {}
    for field in ("whole_tok_per_s", "steady_tok_per_s"):
        paired[field] = [
            (
                next(
                    row[field]
                    for row in by_arm[args.candidate]
                    if row["repetition"] == repetition
                )
                / next(
                    row[field]
                    for row in by_arm[args.baseline]
                    if row["repetition"] == repetition
                )
                - 1.0
            )
            for repetition in range(1, args.repetitions + 1)
        ]

    candidate = arms[args.candidate]
    output = {
        "schema": 1,
        "runs": runs,
        "arms": arms,
        "candidate_paired_gain_fraction": paired,
        "decision": {
            "whole_reproduces_factorial_within_3pct": 28_887
            <= candidate["whole_tok_per_s"]
            <= 30_674,
            "steady_reproduces_factorial_within_3pct": 39_378
            <= candidate["steady_tok_per_s"]
            <= 41_814,
            "c1_256_shape_matches": candidate["first_request_sha256_prefixes"]
            == ["66fdcecbbed100f1"],
            "missing_gate": candidate["steady_missing_per_wave"] <= 15.486486486486486,
            "deferred_gate": candidate["steady_deferred_per_wave"] <= 13.685714285714285,
            "demotion_gate": candidate["absolute_demotions"] <= 132,
        },
    }
    output["decision"]["promotion"] = all(output["decision"].values())
    args.json_out.write_text(json.dumps(output, indent=2) + "\n")


if __name__ == "__main__":
    main()
