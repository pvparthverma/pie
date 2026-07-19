#!/usr/bin/env python3
"""Audit N16 catastrophic waves against inferred KV page crossings."""

from __future__ import annotations

import csv
import hashlib
import json
import math
import re
import statistics
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
ARTIFACT_ROOT = ROOT / "profiling-artifacts" / "n16-phase-jitter"
FULL = ARTIFACT_ROOT / "arms" / "full"
DERIVED = ARTIFACT_ROOT / "derived"
RESULT_PATH = FULL / "U5-full.json"
TRACE_PATH = FULL / "U5-full.fire-timing.ndjson"
LOG_PATH = FULL / "U5-full.log"
ATTRIBUTION_PATH = DERIVED / "U5-full.n5-missing-stage-attribution.csv"
RESIDUAL_ANALYZER_PATH = ROOT / "benches" / "analyze_n16_residual.py"
REPORT_PATH = ARTIFACT_ROOT / "m0-1-page-boundary-analysis.json"
SUMMARY_PATH = DERIVED / "U5-full.n5-burst-page-boundaries.csv"
LANE_PATH = DERIVED / "U5-full.n5-burst-page-boundary-lanes.csv"
COHORT_PATH = DERIVED / "U5-full.n5-page-boundary-cohorts.csv"
PHASE_PATH = DERIVED / "U5-full.n5-page-phase-waves.csv"
BURST_THRESHOLD = 32


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_records(path: Path) -> list[dict[str, Any]]:
    with path.open(encoding="utf-8") as stream:
        return [json.loads(line) for line in stream if line.strip()]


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


def parse_page_size(path: Path) -> int:
    pattern = re.compile(r"\bpage_size=(\d+)\b")
    values = {
        int(match.group(1))
        for match in pattern.finditer(path.read_text(encoding="utf-8"))
    }
    if len(values) != 1:
        raise RuntimeError(f"expected one page size in {path}, found {sorted(values)}")
    return values.pop()


def mode(values: list[int]) -> tuple[int, int]:
    counts = Counter(values)
    count = max(counts.values())
    return min(value for value, n in counts.items() if n == count), count


def distribution(values: list[int]) -> dict[str, Any]:
    modal, modal_count = mode(values)
    return {
        "min": min(values),
        "max": max(values),
        "median": statistics.median(values),
        "mode": modal,
        "mode_count": modal_count,
        "counts": dict(sorted(Counter(values).items())),
    }


def hypergeometric_tail(
    population: int,
    marked: int,
    draws: int,
    observed: int,
) -> float:
    denominator = math.comb(population, draws)
    upper = min(marked, draws)
    return sum(
        math.comb(marked, hits) * math.comb(population - marked, draws - hits)
        for hits in range(observed, upper + 1)
        if draws - hits <= population - marked
    ) / denominator


def main() -> None:
    page_size = parse_page_size(LOG_PATH)
    result = json.loads(RESULT_PATH.read_text(encoding="utf-8"))
    summary = result["summary"]
    requests = result["requests"]
    prompt_by_process = {
        str(request["process_id"]): int(request["prompt_tokens"])
        for request in requests
    }
    if len(prompt_by_process) != 256:
        raise RuntimeError("expected 256 distinct measured process ids")

    epoch_us = int(summary["config"]["client timing epoch monotonic ns"]) / 1_000
    wall_s = float(summary["wall_s"])
    n5_start_us = epoch_us + wall_s * 0.30 * 1_000_000
    n5_end_us = epoch_us + wall_s * 0.70 * 1_000_000

    records = read_records(TRACE_PATH)
    all_waves = {
        int(record["wave_id"]): record
        for record in records
        if record.get("event") == "scheduler_wave"
    }
    waves = sorted(
        (
            wave
            for wave in all_waves.values()
            if n5_start_us <= float(wave["dispatch_started_us"]) < n5_end_us
        ),
        key=lambda wave: float(wave["dispatch_started_us"]),
    )
    wave_index_by_id = {
        int(wave["wave_id"]): index for index, wave in enumerate(waves)
    }
    if len(waves) != 74:
        raise RuntimeError(f"expected 74 N5 waves, found {len(waves)}")

    fires_by_process: dict[str, list[dict[str, Any]]] = defaultdict(list)
    fires_by_wave: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for record in records:
        process_id = record.get("process_id")
        if (
            record.get("event") == "scheduler_fire"
            and record.get("outcome") == "committed"
            and isinstance(process_id, str)
            and process_id in prompt_by_process
        ):
            fires_by_process[process_id].append(record)
            fires_by_wave[int(record["wave_id"])].append(record)

    expected_fires = int(summary["config"]["max_tokens"])
    ordinal_by_fire: dict[tuple[str, int], int] = {}
    for process_id, process_fires in fires_by_process.items():
        process_fires.sort(key=lambda fire: int(fire["logical_fire_id"]))
        if len(process_fires) != expected_fires:
            raise RuntimeError(
                f"{process_id}: expected {expected_fires} committed fires, "
                f"found {len(process_fires)}"
            )
        for ordinal, fire in enumerate(process_fires, 1):
            ordinal_by_fire[(process_id, int(fire["logical_fire_id"]))] = ordinal
    if set(fires_by_process) != set(prompt_by_process):
        raise RuntimeError("measured result processes and trace processes differ")

    demotions = sorted(
        (
            record
            for record in records
            if record.get("event") == "straggler_demotion"
            and isinstance(record.get("missing"), list)
        ),
        key=lambda record: float(record["at_us"]),
    )

    attribution_rows = list(
        csv.DictReader(ATTRIBUTION_PATH.open(encoding="utf-8"))
    )
    if len(attribution_rows) != len(waves):
        raise RuntimeError("existing attribution CSV does not cover every N5 wave")
    attribution_by_id = {
        int(row["wave_id"]): row for row in attribution_rows
    }

    all_processes = set(prompt_by_process)
    lane_rows_by_wave: dict[int, list[dict[str, Any]]] = {}
    previous_dispatch_us = float("-inf")
    for wave_index, wave in enumerate(waves):
        wave_id = int(wave["wave_id"])
        dispatch_us = float(wave["dispatch_started_us"])
        participant_fires = fires_by_wave[wave_id]
        participants = {
            str(fire["process_id"]): fire for fire in participant_fires
        }
        if len(participants) != len(participant_fires):
            raise RuntimeError(f"wave {wave_id}: process appears more than once")
        if len(participants) != int(wave["batch_size"]):
            raise RuntimeError(f"wave {wave_id}: batch/fire detail mismatch")
        if int(wave["active_pipelines"]) != len(all_processes):
            raise RuntimeError(f"wave {wave_id}: active fleet is not 256")

        decisions = [
            record
            for record in demotions
            if previous_dispatch_us
            < float(record["at_us"])
            <= dispatch_us
        ]
        missing_count = int(wave["missing_pipelines"])
        missing_detail = (
            {
                str(item["pid"]): item
                for item in decisions[-1]["missing"]
            }
            if missing_count
            else {}
        )
        if len(missing_detail) != missing_count:
            raise RuntimeError(f"wave {wave_id}: missing identity mismatch")
        missing_processes = set(missing_detail)
        absent_processes = all_processes - set(participants)
        deferred_processes = absent_processes - missing_processes
        if missing_processes - absent_processes:
            raise RuntimeError(f"wave {wave_id}: participant named missing")
        if len(deferred_processes) != int(wave["deferred_pipelines"]):
            raise RuntimeError(f"wave {wave_id}: deferred identity mismatch")

        wave_lane_rows = []
        for process_id in sorted(all_processes):
            if process_id in participants:
                status = "participant"
                target = participants[process_id]
            else:
                status = (
                    "missing"
                    if process_id in missing_processes
                    else "deferred"
                )
                future = [
                    fire
                    for fire in fires_by_process[process_id]
                    if float(
                        all_waves[int(fire["wave_id"])]["dispatch_started_us"]
                    )
                    > dispatch_us
                ]
                if not future:
                    raise RuntimeError(
                        f"wave {wave_id}: no future fire for {process_id}"
                    )
                target = min(
                    future,
                    key=lambda fire: float(
                        all_waves[int(fire["wave_id"])]["dispatch_started_us"]
                    ),
                )

            logical_fire_id = int(target["logical_fire_id"])
            ordinal = ordinal_by_fire[(process_id, logical_fire_id)]
            if ordinal == 1:
                pre_kv_tokens = 0
                post_kv_tokens = prompt_by_process[process_id]
            else:
                pre_kv_tokens = prompt_by_process[process_id] + ordinal - 2
                post_kv_tokens = pre_kv_tokens + 1
            target_wave_id = int(target["wave_id"])
            target_wave = all_waves[target_wave_id]
            wave_lane_rows.append(
                {
                    "burst_wave_index": wave_index,
                    "burst_wave_id": wave_id,
                    "burst_dispatch_started_us": int(dispatch_us),
                    "status_at_burst": status,
                    "process_id": process_id,
                    "prompt_tokens": prompt_by_process[process_id],
                    "sample_fire_ordinal": ordinal,
                    "pre_fire_kv_tokens": pre_kv_tokens,
                    "post_fire_kv_tokens": post_kv_tokens,
                    "pre_mod_page_size": pre_kv_tokens % page_size,
                    "post_mod_page_size": post_kv_tokens % page_size,
                    "starts_new_page": pre_kv_tokens % page_size == 0,
                    "completes_page": post_kv_tokens % page_size == 0,
                    "target_logical_fire_id": logical_fire_id,
                    "target_wave_id": target_wave_id,
                    "target_wave_index": wave_index_by_id.get(target_wave_id),
                    "target_dispatch_started_us": int(
                        target_wave["dispatch_started_us"]
                    ),
                    "named_missing_wave_ready": (
                        int(missing_detail[process_id]["wave_ready"])
                        if status == "missing"
                        else None
                    ),
                }
            )
        lane_rows_by_wave[wave_id] = wave_lane_rows

        attribution = attribution_by_id[wave_id]
        checks = {
            "wave_index": wave_index,
            "batch_size": int(wave["batch_size"]),
            "missing": missing_count,
            "deferred": len(deferred_processes),
        }
        for field, expected in checks.items():
            if int(attribution[field]) != expected:
                raise RuntimeError(
                    f"wave {wave_id}: attribution {field} does not match trace"
                )
        previous_dispatch_us = dispatch_us

    burst_waves = [
        wave for wave in waves if int(wave["missing_pipelines"]) >= BURST_THRESHOLD
    ]
    burst_ids = [int(wave["wave_id"]) for wave in burst_waves]
    attribution_burst_ids = [
        int(row["wave_id"])
        for row in attribution_rows
        if int(row["missing"]) >= BURST_THRESHOLD
    ]
    if burst_ids != attribution_burst_ids or len(burst_ids) != 11:
        raise RuntimeError("the existing attribution and trace do not identify 11 bursts")
    if sum(int(wave["missing_pipelines"]) for wave in burst_waves) != 1_619:
        raise RuntimeError("burst missing-lane total changed")

    crossing_by_boundary: dict[int, Counter[int]] = defaultdict(Counter)
    for wave in waves:
        wave_id = int(wave["wave_id"])
        wave_index = wave_index_by_id[wave_id]
        for lane in lane_rows_by_wave[wave_id]:
            if lane["status_at_burst"] == "participant" and lane["starts_new_page"]:
                crossing_by_boundary[int(lane["pre_fire_kv_tokens"])][wave_index] += 1

    if set(crossing_by_boundary) != {80, 96, 112, 128}:
        raise RuntimeError(
            f"unexpected N5 page boundaries: {sorted(crossing_by_boundary)}"
        )
    cohort_rows = []
    cohort_summaries: dict[int, dict[str, Any]] = {}
    burst_index_set = {
        wave_index_by_id[int(wave["wave_id"])] for wave in burst_waves
    }
    for boundary_tokens, counts in sorted(crossing_by_boundary.items()):
        if sum(counts.values()) != len(all_processes):
            raise RuntimeError(
                f"boundary {boundary_tokens}: expected 256 crossings"
            )
        span_start = min(counts)
        span_end = max(counts)
        peak_count = max(counts.values())
        peak_index = min(
            index for index, count in counts.items() if count == peak_count
        )
        cohort_burst_indexes = sorted(
            index
            for index in burst_index_set
            if span_start <= index <= span_end
        )
        onset_index = cohort_burst_indexes[0]
        preceding_four = range(max(0, onset_index - 4), onset_index)
        preceding_crossings = sum(counts[index] for index in preceding_four)
        crossings_before_onset = sum(
            count for index, count in counts.items() if index < onset_index
        )
        crossings_in_burst_waves = sum(
            counts[index] for index in cohort_burst_indexes
        )
        cohort_summaries[boundary_tokens] = {
            "pre_fire_kv_tokens": boundary_tokens,
            "crossing_fires": sum(counts.values()),
            "span_start_wave_index": span_start,
            "span_start_wave_id": int(waves[span_start]["wave_id"]),
            "span_end_wave_index": span_end,
            "span_end_wave_id": int(waves[span_end]["wave_id"]),
            "span_wave_count": span_end - span_start + 1,
            "peak_wave_index": peak_index,
            "peak_wave_id": int(waves[peak_index]["wave_id"]),
            "peak_crossing_fires": peak_count,
            "burst_wave_indexes": cohort_burst_indexes,
            "burst_wave_ids": [
                int(waves[index]["wave_id"])
                for index in cohort_burst_indexes
            ],
            "burst_onset_wave_index": onset_index,
            "burst_onset_wave_id": int(waves[onset_index]["wave_id"]),
            "onset_lag_from_peak_waves": onset_index - peak_index,
            "onset_lag_from_peak_us": int(
                float(waves[onset_index]["dispatch_started_us"])
                - float(waves[peak_index]["dispatch_started_us"])
            ),
            "crossings_in_four_complete_waves_before_onset": preceding_crossings,
            "crossings_before_burst_onset": crossings_before_onset,
            "crossings_before_burst_onset_fraction": crossings_before_onset
            / len(all_processes),
            "crossings_in_burst_waves": crossings_in_burst_waves,
            "crossings_after_burst_waves": len(all_processes)
            - crossings_before_onset
            - crossings_in_burst_waves,
        }
        for wave_index, crossing_fires in sorted(counts.items()):
            wave = waves[wave_index]
            cohort_rows.append(
                {
                    "pre_fire_kv_tokens": boundary_tokens,
                    "wave_index": wave_index,
                    "wave_id": int(wave["wave_id"]),
                    "dispatch_started_us": int(wave["dispatch_started_us"]),
                    "batch_size": int(wave["batch_size"]),
                    "missing": int(wave["missing_pipelines"]),
                    "deferred": int(wave["deferred_pipelines"]),
                    "crossing_fires": crossing_fires,
                    "crossing_fraction_of_batch": crossing_fires
                    / int(wave["batch_size"]),
                    "is_catastrophic_burst": int(wave["missing_pipelines"])
                    >= BURST_THRESHOLD,
                }
            )

    burst_summary_rows = []
    burst_lane_rows = []
    phase_rows = []
    for wave in waves:
        wave_id = int(wave["wave_id"])
        lanes = lane_rows_by_wave[wave_id]
        pre_distribution = distribution(
            [int(lane["pre_fire_kv_tokens"]) for lane in lanes]
        )
        participant_lanes = [
            lane for lane in lanes if lane["status_at_burst"] == "participant"
        ]
        phase_rows.append(
            {
                "wave_index": wave_index_by_id[wave_id],
                "wave_id": wave_id,
                "dispatch_started_us": int(wave["dispatch_started_us"]),
                "batch_size": int(wave["batch_size"]),
                "missing": int(wave["missing_pipelines"]),
                "deferred": int(wave["deferred_pipelines"]),
                "pre_kv_min": pre_distribution["min"],
                "pre_kv_max": pre_distribution["max"],
                "pre_kv_median": pre_distribution["median"],
                "pre_kv_mode": pre_distribution["mode"],
                "pre_kv_mode_count": pre_distribution["mode_count"],
                "pre_kv_mode_mod_page_size": int(pre_distribution["mode"])
                % page_size,
                "participant_crossings": sum(
                    bool(lane["starts_new_page"]) for lane in participant_lanes
                ),
                "target_crossings_all_256": sum(
                    bool(lane["starts_new_page"]) for lane in lanes
                ),
                "is_catastrophic_burst": int(wave["missing_pipelines"])
                >= BURST_THRESHOLD,
            }
        )

    previous_was_burst = False
    for wave in waves:
        wave_id = int(wave["wave_id"])
        is_burst = int(wave["missing_pipelines"]) >= BURST_THRESHOLD
        if not is_burst:
            previous_was_burst = False
            continue

        lanes = lane_rows_by_wave[wave_id]
        burst_lane_rows.extend(lanes)
        pre_values = [int(lane["pre_fire_kv_tokens"]) for lane in lanes]
        ordinal_values = [int(lane["sample_fire_ordinal"]) for lane in lanes]
        pre_distribution = distribution(pre_values)
        ordinal_distribution = distribution(ordinal_values)
        participant_lanes = [
            lane for lane in lanes if lane["status_at_burst"] == "participant"
        ]
        missing_lanes = [
            lane for lane in lanes if lane["status_at_burst"] == "missing"
        ]
        deferred_lanes = [
            lane for lane in lanes if lane["status_at_burst"] == "deferred"
        ]
        participant_crossings = sum(
            bool(lane["starts_new_page"]) for lane in participant_lanes
        )
        target_crossings = sum(
            bool(lane["starts_new_page"]) for lane in lanes
        )
        target_completions = sum(
            bool(lane["completes_page"]) for lane in lanes
        )
        cohort_boundary = (int(pre_distribution["mode"]) // page_size) * page_size
        cohort = cohort_summaries[cohort_boundary]
        wave_index = wave_index_by_id[wave_id]
        burst_summary_rows.append(
            {
                "wave_index": wave_index,
                "wave_id": wave_id,
                "dispatch_started_us": int(wave["dispatch_started_us"]),
                "batch_size": int(wave["batch_size"]),
                "missing": int(wave["missing_pipelines"]),
                "deferred": int(wave["deferred_pipelines"]),
                "pre_kv_min": pre_distribution["min"],
                "pre_kv_max": pre_distribution["max"],
                "pre_kv_median": pre_distribution["median"],
                "pre_kv_mode": pre_distribution["mode"],
                "pre_kv_mode_count": pre_distribution["mode_count"],
                "pre_kv_mode_mod_page_size": int(pre_distribution["mode"])
                % page_size,
                "sample_ordinal_min": ordinal_distribution["min"],
                "sample_ordinal_max": ordinal_distribution["max"],
                "sample_ordinal_mode": ordinal_distribution["mode"],
                "participant_crossings": participant_crossings,
                "participant_crossing_fraction_of_batch": participant_crossings
                / len(participant_lanes),
                "target_crossings_all_256": target_crossings,
                "target_crossings_missing": sum(
                    bool(lane["starts_new_page"]) for lane in missing_lanes
                ),
                "target_crossings_deferred": sum(
                    bool(lane["starts_new_page"]) for lane in deferred_lanes
                ),
                "target_page_completions_all_256": target_completions,
                "same_wave_class": (
                    "fleet_boundary"
                    if participant_crossings == len(all_processes)
                    else (
                        "mixed_boundary"
                        if participant_crossings
                        else "non_boundary"
                    )
                ),
                "cohort_boundary_pre_kv_tokens": cohort_boundary,
                "inside_boundary_cohort_span": cohort[
                    "span_start_wave_index"
                ]
                <= wave_index
                <= cohort["span_end_wave_index"],
                "burst_episode_onset": not previous_was_burst,
            }
        )
        previous_was_burst = True

    crossing_indexes = set()
    for cohort in cohort_summaries.values():
        crossing_indexes.update(
            range(
                int(cohort["span_start_wave_index"]),
                int(cohort["span_end_wave_index"]) + 1,
            )
        )
    bursts_inside = len(burst_index_set & crossing_indexes)
    bursts_outside = len(burst_index_set - crossing_indexes)
    nonbursts_inside = len(crossing_indexes) - bursts_inside
    nonbursts_outside = len(waves) - len(crossing_indexes) - bursts_outside
    exact_crossing_fires_in_bursts = sum(
        int(row["participant_crossings"]) for row in burst_summary_rows
    )
    burst_waves_with_crossing = sum(
        int(row["participant_crossings"]) > 0 for row in burst_summary_rows
    )
    fleet_boundary_bursts = sum(
        row["same_wave_class"] == "fleet_boundary"
        for row in burst_summary_rows
    )
    max_crossings_in_one_wave = max(
        sum(counts[index] for counts in crossing_by_boundary.values())
        for index in range(len(waves))
    )

    write_csv(SUMMARY_PATH, burst_summary_rows)
    write_csv(LANE_PATH, burst_lane_rows)
    write_csv(COHORT_PATH, cohort_rows)
    write_csv(PHASE_PATH, phase_rows)

    burst_modal_phases = {
        int(row["pre_kv_mode_mod_page_size"])
        for row in phase_rows
        if row["is_catastrophic_burst"]
    }
    if burst_modal_phases != {3}:
        raise RuntimeError(
            f"expected the reported bursts at modal phase 3, found {burst_modal_phases}"
        )
    phase_three_rows = [
        row for row in phase_rows if int(row["pre_kv_mode_mod_page_size"]) == 3
    ]
    phase_zero_rows = [
        row for row in phase_rows if int(row["pre_kv_mode_mod_page_size"]) == 0
    ]

    input_paths = [
        RESULT_PATH,
        TRACE_PATH,
        LOG_PATH,
        ATTRIBUTION_PATH,
        RESIDUAL_ANALYZER_PATH,
    ]
    report = {
        "schema": 1,
        "date": "2026-07-19",
        "scope": "M0.1 only; analysis of existing N16 artifacts; no benchmark",
        "inputs": [
            {
                "path": str(path.relative_to(ROOT)),
                "sha256": sha256(path),
                "role": {
                    RESULT_PATH: "N5 clock, measured process ids, prompt-token counts, workload config",
                    TRACE_PATH: "scheduler waves, committed fire identities/order, missing identities",
                    LOG_PATH: "runtime-selected KV page_size",
                    ATTRIBUTION_PATH: "previously reported 74-wave/11-burst N5 classification",
                    RESIDUAL_ANALYZER_PATH: "reference mapping for absent lanes to their next eventual committed fire",
                }[path],
            }
            for path in input_paths
        ],
        "mapping_logic": {
            "n5_window": (
                "[client_monotonic_epoch + 0.30*wall, "
                "client_monotonic_epoch + 0.70*wall), matching the N16 analyzers"
            ),
            "burst": f"scheduler_wave.missing_pipelines >= {BURST_THRESHOLD}",
            "measured_lanes": (
                "the 256 process_ids in U5-full.json; the two warmup processes "
                "in the trace are excluded"
            ),
            "fire_ordinal": (
                "1-based rank of each measured process's committed scheduler_fire "
                "by logical_fire_id; all 256 processes have exactly 128"
            ),
            "token_count": (
                "fire 1 is prompt prefill; for N5 decode fire ordinal k>=2, "
                "pre_fire_kv_tokens = prompt_tokens + k - 2 and "
                "post_fire_kv_tokens = pre_fire_kv_tokens + 1"
            ),
            "absent_lane_target": (
                "for named-missing/deferred lanes, use the first eventual committed "
                "fire whose scheduler-wave dispatch follows the burst dispatch, "
                "matching analyze_n16_residual.py"
            ),
            "page_crossing": (
                "a one-token decode starts a new mapped page iff "
                "pre_fire_kv_tokens % page_size == 0; page completion is reported "
                "separately as post_fire_kv_tokens % page_size == 0"
            ),
            "code_interpretation": [
                "tests/inferlets/text-completion-bench/src/lib.rs:234-273",
                "runtime/engine/src/pipeline/fire/kv.rs:315-387",
                "runtime/engine/src/store/kv.rs:682-714",
            ],
        },
        "validated_facts": {
            "page_size": page_size,
            "page_size_evidence": (
                "U5-full.log memory-planner line: page_size=16 (auto)"
            ),
            "n5_start_us": n5_start_us,
            "n5_end_us": n5_end_us,
            "n5_wave_count": len(waves),
            "measured_lanes": len(all_processes),
            "committed_fires_per_lane": expected_fires,
            "prompt_token_distribution": dict(
                sorted(Counter(prompt_by_process.values()).items())
            ),
            "burst_threshold": BURST_THRESHOLD,
            "burst_wave_count": len(burst_waves),
            "burst_missing_lanes": sum(
                int(wave["missing_pipelines"]) for wave in burst_waves
            ),
            "all_n5_missing_lanes": sum(
                int(wave["missing_pipelines"]) for wave in waves
            ),
            "engine_sha256": summary["config"]["embedded engine sha256"],
        },
        "burst_waves": burst_summary_rows,
        "page_boundary_cohorts": list(cohort_summaries.values()),
        "classification": {
            "strict_same_wave": {
                "burst_waves_with_any_actual_crossing_fire": burst_waves_with_crossing,
                "burst_waves_without_actual_crossing_fire": len(burst_waves)
                - burst_waves_with_crossing,
                "burst_waves_with_all_256_lanes_crossing": fleet_boundary_bursts,
                "actual_crossing_fires_dispatched_in_burst_waves": exact_crossing_fires_in_bursts,
                "all_actual_crossing_fires_in_n5": sum(
                    sum(counts.values())
                    for counts in crossing_by_boundary.values()
                ),
                "max_actual_crossing_fires_in_any_one_n5_wave": max_crossings_in_one_wave,
                "verdict": (
                    "REFUTED for literal same-wave lockstep: no burst wave has "
                    "all 256 lanes crossing, and only 34/1024 inferred crossing "
                    "fires dispatch in burst waves."
                ),
            },
            "lagged_boundary_episode": {
                "boundary_token_counts": sorted(crossing_by_boundary),
                "crossing_fires_per_boundary": {
                    boundary: sum(counts.values())
                    for boundary, counts in sorted(crossing_by_boundary.items())
                },
                "burst_episode_count": sum(
                    bool(row["burst_episode_onset"])
                    for row in burst_summary_rows
                ),
                "burst_waves_inside_crossing_cohort_spans": bursts_inside,
                "burst_waves_outside_crossing_cohort_spans": bursts_outside,
                "contingency": {
                    "inside_span_burst": bursts_inside,
                    "inside_span_nonburst": nonbursts_inside,
                    "outside_span_burst": bursts_outside,
                    "outside_span_nonburst": nonbursts_outside,
                },
                "descriptive_one_sided_hypergeometric_p": hypergeometric_tail(
                    len(waves),
                    len(crossing_indexes),
                    len(burst_waves),
                    bursts_inside,
                ),
                "verdict": (
                    "SUPPORTED descriptively: all 11 bursts belong to four "
                    "periodic page-boundary cohorts (80/96/112/128 pre-fire KV "
                    "tokens), and each burst-episode onset follows its cohort "
                    "peak by 3-4 scheduler waves."
                ),
            },
            "modal_modulo_phase": {
                "literal_boundary_phase": 0,
                "literal_boundary_phase_waves": len(phase_zero_rows),
                "literal_boundary_phase_bursts": sum(
                    bool(row["is_catastrophic_burst"])
                    for row in phase_zero_rows
                ),
                "observed_burst_phase": 3,
                "observed_phase_waves": len(phase_three_rows),
                "observed_phase_bursts": sum(
                    bool(row["is_catastrophic_burst"])
                    for row in phase_three_rows
                ),
                "observed_phase_nonbursts": sum(
                    not bool(row["is_catastrophic_burst"])
                    for row in phase_three_rows
                ),
                "other_phase_waves": len(phase_rows) - len(phase_three_rows),
                "other_phase_bursts": sum(
                    bool(row["is_catastrophic_burst"])
                    for row in phase_rows
                    if int(row["pre_kv_mode_mod_page_size"]) != 3
                ),
                "phase_three_wave_ids": [
                    int(row["wave_id"]) for row in phase_three_rows
                ],
                "verdict": (
                    "All 11 bursts have modal reconstructed pre-fire KV count "
                    "3 mod 16 (83/99/115/131), not 0 mod 16. The fleet stalls "
                    "at that lagged phase across multi-wave burst tails."
                ),
            },
            "overall": (
                "Strong lagged page-phase alignment, but not the plan's literal "
                "~256 crossings in one scheduler wave. This is consistent with "
                "a boundary-triggered settle backlog; it is not direct proof "
                "that collect_backings caused the bursts."
            ),
        },
        "limitations": [
            (
                "One U5 full-fire trace only. The trace was a deliberately unsound "
                "diagnostic arm and its whole throughput was perturbed by -3.40%."
            ),
            (
                "The trace has no collect_backings call/start/end event. GC eligibility "
                "is inferred from one-token cursor geometry and the mapping_changed "
                "commit branch, so GC call count, duration, and overlap are not observed."
            ),
            (
                "Absent-lane token counts are their next eventual committed fires. "
                "That preserves the prior N16 mapping but makes late cascade waves "
                "a reconstruction rather than an at-dispatch cursor sample."
            ),
            (
                "Prompt lengths are 34/35/36 and lanes are already phase-spread. "
                "The 256 crossings at each token boundary are distributed over "
                "9-16 scheduler waves; the largest single-wave count is 99."
            ),
            (
                "Crossing-cohort spans use the observed first/last crossing fire. "
                "The span statistic and modal phase 3 are descriptive and post "
                "hoc, not preregistered causal tests; burst-tail waves are also "
                "autocorrelated rather than independent samples."
            ),
            (
                "M0.1 establishes timing/phase compatibility only. N19's commit "
                "ablation remains the intervention evidence for deleting hot-path GC."
            ),
        ],
        "outputs": [
            str(SUMMARY_PATH.relative_to(ROOT)),
            str(LANE_PATH.relative_to(ROOT)),
            str(COHORT_PATH.relative_to(ROOT)),
            str(PHASE_PATH.relative_to(ROOT)),
        ],
    }
    REPORT_PATH.write_text(
        json.dumps(report, indent=2, sort_keys=False) + "\n",
        encoding="utf-8",
    )
    print(f"wrote {REPORT_PATH.relative_to(ROOT)}")
    print(f"wrote {SUMMARY_PATH.relative_to(ROOT)}")
    print(f"wrote {LANE_PATH.relative_to(ROOT)}")
    print(f"wrote {COHORT_PATH.relative_to(ROOT)}")
    print(f"wrote {PHASE_PATH.relative_to(ROOT)}")
    print(
        "verdict: lagged boundary-episode alignment supported; "
        "literal same-wave 256-lane crossing refuted"
    )


if __name__ == "__main__":
    main()
