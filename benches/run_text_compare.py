#!/usr/bin/env python3
"""Repeated, order-balanced Pie/vLLM text-throughput comparison."""

from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
import math
import os
import shutil
import statistics
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from common import BENCH_PROMPT, BENCH_SYSTEM, resolve_local_model

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
FIRE_TIMING_PREFIX = "[pie-fire-timing] "
MEASURED_START = "[pie-bench] measured-start"
MEASURED_END = "[pie-bench] measured-end"

PRESETS: dict[str, dict[str, Any]] = {
    "c64-o128": {
        "mode": "tput",
        "model": "Qwen/Qwen3-0.6B",
        "num_requests": 256,
        "concurrency": 64,
        "max_tokens": 128,
        "max_model_len": 2048,
        "warmup": 2,
        "temperature": 0.0,
        "top_p": 1.0,
        "ignore_eos": True,
        "unique_prompts": True,
        "prefix_caching": False,
        "repetitions": 6,
    },
}


def gpu_snapshot() -> dict[str, Any]:
    fields = [
        "name",
        "uuid",
        "driver_version",
        "pstate",
        "temperature.gpu",
        "power.draw",
        "power.limit",
        "clocks.sm",
        "clocks.mem",
    ]
    command = [
        "nvidia-smi",
        f"--query-gpu={','.join(fields)}",
        "--format=csv,noheader,nounits",
    ]
    try:
        output = subprocess.check_output(command, text=True).strip().splitlines()
        return {
            "fields": fields,
            "gpus": [
                dict(zip(fields, (part.strip() for part in line.split(","))))
                for line in output
            ],
        }
    except (OSError, subprocess.CalledProcessError) as error:
        return {"error": str(error)}


def distribution(values: list[float]) -> dict[str, float]:
    median = statistics.median(values)
    return {
        "median": median,
        "mad": statistics.median(abs(value - median) for value in values),
        "min": min(values),
        "max": max(values),
        "mean": statistics.fmean(values),
        "stdev": statistics.stdev(values) if len(values) > 1 else 0.0,
    }


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def resolve_executable(value: str) -> str:
    candidate = Path(value).expanduser()
    if candidate.parent != Path(".") or candidate.is_absolute():
        absolute = candidate.absolute()
        if absolute.is_file() and os.access(absolute, os.X_OK):
            return str(absolute)
    found = shutil.which(value)
    if found is None:
        raise ValueError(f"interpreter is not executable: {value}")
    return str(Path(found).absolute())


def extract_fire_timing(
    log: Path,
    artifact: Path,
    expected_processes: int,
) -> dict[str, Any]:
    captured: list[tuple[dict[str, Any], bool]] = []
    measured = False
    saw_start = False
    saw_end = False
    for line_number, line in enumerate(log.read_text(errors="replace").splitlines(), 1):
        if MEASURED_START in line:
            measured = True
            saw_start = True
            continue
        if MEASURED_END in line:
            measured = False
            saw_end = True
            continue
        marker = line.find(FIRE_TIMING_PREFIX)
        if marker < 0:
            continue
        encoded = line[marker + len(FIRE_TIMING_PREFIX) :]
        try:
            record = json.loads(encoded)
        except json.JSONDecodeError as error:
            raise RuntimeError(
                f"invalid fire timing record at {log}:{line_number}: {error}"
            ) from error
        if not isinstance(record, dict):
            raise RuntimeError(
                f"fire timing record at {log}:{line_number} is not an object"
            )
        captured.append((record, measured))
    if not saw_start or not saw_end:
        raise RuntimeError(f"measured-window markers are missing from {log}")
    measured_process_ids = {
        str(record["process_id"])
        for record, within_markers in captured
        if within_markers
        and record.get("event") == "process_instantiated"
        and isinstance(record.get("process_id"), str)
    }
    measured_wave_ids = {
        int(record["wave_id"])
        for record, within_markers in captured
        if isinstance(record.get("wave_id"), int)
        and (
            (
                record.get("event") == "scheduler_fire"
                and record.get("process_id") in measured_process_ids
            )
            or (
                record.get("event") == "scheduler_wave"
                and within_markers
            )
        )
    }
    records = [
        record
        for record, _within_markers in captured
        if (
            record.get("process_id") in measured_process_ids
            or record.get("wave_id") in measured_wave_ids
        )
    ]
    if not records or not measured_process_ids:
        raise RuntimeError(f"no measured fire timing records found in {log}")
    if len(measured_process_ids) != expected_processes:
        raise RuntimeError(
            f"measured fire timing process count is {len(measured_process_ids)}, "
            f"expected {expected_processes}"
        )

    artifact.write_text(
        "".join(
            json.dumps(
                {**record, "within_measured_window": within_markers},
                separators=(",", ":"),
            )
            + "\n"
            for record, within_markers in captured
        )
    )
    events = Counter(str(record.get("event")) for record in records)
    compact_ledger = any(
        record.get("event") == "scheduler_wave"
        and isinstance(record.get("token_instance_ids"), list)
        for record in records
    )
    required = [
        "process_instantiated",
        "forward_pass_bound",
        "scheduler_wave",
        "scheduler_fire",
        "cuda_settled",
    ]
    if not compact_ledger:
        required.append("cuda_submit")
    missing_events = [event for event in required if events[event] == 0]
    if missing_events:
        raise RuntimeError(
            f"fire timing log is missing required events: {', '.join(missing_events)}"
        )

    stage_fields = {
        "batch_build_us",
        "driver_submit_us",
        "native_inflight_us",
        "retire_settle_us",
        "wire_compose_us",
        "begin_us",
        "descriptor_resolve_us",
        "geometry_compose_us",
        "wire_finalize_us",
        "plan_us",
        "h2d_prepare_us",
        "forward_enqueue_us",
        "settlement_enqueue_us",
        "host_total_us",
        "finish_to_settle_us",
        "instantiate_us",
        "bind_us",
        "program_compile_us",
        "bind_validate_us",
        "channel_register_us",
        "program_register_us",
        "driver_bind_us",
        "bind_finalize_us",
    }
    stage_values: dict[str, list[float]] = {}
    fire_fields = {
        "submit_to_enqueue_us",
        "prepare_us",
        "ready_to_dispatch_us",
    }
    for record in records:
        for field in stage_fields:
            value = record.get(field)
            if isinstance(value, (int, float)):
                stage_values.setdefault(field, []).append(float(value))
        if record.get("event") == "scheduler_fire":
            for field in fire_fields:
                value = record.get(field)
                if isinstance(value, (int, float)):
                    stage_values.setdefault(field, []).append(float(value))

    wave_events = ["scheduler_wave", "cuda_settled"]
    if events["cuda_submit"]:
        wave_events.append("cuda_submit")
    wave_records: dict[str, dict[int, dict[str, Any]]] = {}
    for event in wave_events:
        selected = [
            record
            for record in records
            if record.get("event") == event
            and isinstance(record.get("wave_id"), int)
        ]
        by_id = {int(record["wave_id"]): record for record in selected}
        if len(by_id) != len(selected):
            raise RuntimeError(f"{event} contains duplicate physical wave ids")
        wave_records[event] = by_id
    scheduler_waves = set(wave_records["scheduler_wave"])
    cuda_scheduler_waves = {
        wave_id
        for wave_id, record in wave_records["scheduler_wave"].items()
        if record.get("cuda_submitted", True)
    }
    correlation = {}
    for event in wave_events[1:]:
        event_waves = set(wave_records[event])
        missing = cuda_scheduler_waves - event_waves
        extra = event_waves - cuda_scheduler_waves
        correlation[event] = {
            "missing": len(missing),
            "extra": len(extra),
        }
        if missing or extra:
            raise RuntimeError(
                f"{event} does not correlate with scheduler waves: "
                f"missing={len(missing)}, extra={len(extra)}"
            )

    fires_by_wave: dict[int, list[dict[str, Any]]] = {}
    for record in records:
        wave_id = record.get("wave_id")
        if record.get("event") == "scheduler_fire" and isinstance(wave_id, int):
            fires_by_wave.setdefault(wave_id, []).append(record)

    def membership_hash(logical_fire_ids: list[int]) -> int:
        value = 14_695_981_039_346_656_037
        for logical_fire_id in logical_fire_ids:
            value = ((value ^ logical_fire_id) * 1_099_511_628_211) & ((1 << 64) - 1)
        return value

    full_fire_detail = all(
        len(fires_by_wave.get(wave_id, []))
        == int(scheduler_wave.get("fire_count", -1))
        for wave_id, scheduler_wave in wave_records["scheduler_wave"].items()
    )
    for wave_id, scheduler_wave in wave_records["scheduler_wave"].items():
        fires = fires_by_wave.get(wave_id, [])
        expected_count = scheduler_wave.get("fire_count")
        expected_hash = scheduler_wave.get("membership_hash")
        actual_ids = [
            int(fire["logical_fire_id"])
            for fire in fires
            if isinstance(fire.get("logical_fire_id"), int)
        ]
        invalid_detail = (
            len(actual_ids) != len(fires)
            or not isinstance(expected_count, int)
            or len(fires) > expected_count
        )
        invalid_full_membership = (
            full_fire_detail
            and (
                expected_count != len(fires)
                or expected_hash != membership_hash(actual_ids)
            )
        )
        if invalid_detail or invalid_full_membership:
            raise RuntimeError(
                f"scheduler fire membership does not match wave {wave_id}"
            )
        for event in wave_events[1:]:
            if not scheduler_wave.get("cuda_submitted", True):
                continue
            cuda_wave = wave_records[event][wave_id]
            if (
                cuda_wave.get("fire_count") != expected_count
                or cuda_wave.get("membership_hash") != expected_hash
            ):
                raise RuntimeError(
                    f"{event} membership does not match scheduler wave {wave_id}"
                )
    correlation["membership"] = {
        "waves": len(scheduler_waves),
        "fires": sum(len(fires) for fires in fires_by_wave.values()),
        "full_fire_detail": full_fire_detail,
        "mismatches": 0,
    }

    instantiated: dict[str, dict[str, Any]] = {}
    instance_process: dict[int, str] = {}
    bindings: dict[int, dict[str, Any]] = {}
    for record in records:
        event = record.get("event")
        if event == "process_instantiated":
            process_id = record.get("process_id")
            if isinstance(process_id, str):
                instantiated[process_id] = record
        elif event == "forward_pass_bound":
            process_id = record.get("process_id")
            instance_id = record.get("instance_id")
            if isinstance(process_id, str) and isinstance(instance_id, int):
                instance_process[instance_id] = process_id
                bindings[instance_id] = record

    first_fires: dict[str, dict[str, int]] = {}
    for record in records:
        if (
            record.get("event") != "scheduler_fire"
            or record.get("outcome") != "committed"
            or not isinstance(record.get("sampled_rows"), int)
            or record["sampled_rows"] <= 0
        ):
            continue
        complete_us = record.get("native_complete_us")
        instance_id = record.get("instance_id")
        submitted_us = record.get("submitted_us")
        if not all(
            isinstance(value, int)
            for value in (complete_us, instance_id, submitted_us)
        ):
            continue
        process_id = instance_process.get(instance_id)
        if process_id is None:
            continue
        candidate = {
            "instance_id": instance_id,
            "submitted_us": submitted_us,
            "complete_us": complete_us,
        }
        current = first_fires.get(process_id)
        if current is None or candidate["complete_us"] < current["complete_us"]:
            first_fires[process_id] = candidate

    ttft_values: dict[str, list[float]] = {}
    ttft_rows = []
    for process_id, first_fire in first_fires.items():
        spawn = instantiated.get(process_id)
        binding = bindings.get(first_fire["instance_id"])
        if spawn is None or binding is None:
            continue
        timestamps = {
            "instantiate_started_us": spawn.get("instantiate_started_us"),
            "instantiate_finished_us": spawn.get("instantiate_finished_us"),
            "bind_started_us": binding.get("bind_started_us"),
            "bind_finished_us": binding.get("bind_finished_us"),
            "submitted_us": first_fire["submitted_us"],
            "complete_us": first_fire["complete_us"],
        }
        if not all(isinstance(value, int) for value in timestamps.values()):
            continue
        row = {
            "process_id": process_id,
            "instance_id": first_fire["instance_id"],
            "instantiate_us": (
                timestamps["instantiate_finished_us"]
                - timestamps["instantiate_started_us"]
            ),
            "guest_to_bind_us": (
                timestamps["bind_started_us"]
                - timestamps["instantiate_finished_us"]
            ),
            "bind_us": (
                timestamps["bind_finished_us"]
                - timestamps["bind_started_us"]
            ),
            "bind_to_submit_us": (
                timestamps["submitted_us"]
                - timestamps["bind_finished_us"]
            ),
            "first_fire_us": (
                timestamps["complete_us"]
                - timestamps["submitted_us"]
            ),
            "ttft_us": (
                timestamps["complete_us"]
                - timestamps["instantiate_started_us"]
            ),
        }
        ttft_rows.append(row)
        for field, value in row.items():
            if field.endswith("_us"):
                ttft_values.setdefault(field, []).append(float(value))
    if len(ttft_rows) != expected_processes:
        raise RuntimeError(
            f"TTFT attribution covers {len(ttft_rows)} processes, "
            f"expected {expected_processes}"
        )

    attempts_by_instance: dict[int, list[dict[str, int]]] = {}
    for record in records:
        if (
            record.get("event") != "scheduler_fire"
            or record.get("outcome") != "committed"
            or record.get("process_id") not in measured_process_ids
        ):
            continue
        complete_us = record.get("native_complete_us")
        instance_id = record.get("instance_id")
        logical_fire_id = record.get("logical_fire_id")
        submitted_us = record.get("submitted_us")
        if not all(
            isinstance(value, int)
            for value in (
                complete_us,
                instance_id,
                logical_fire_id,
                submitted_us,
            )
        ):
            continue
        attempts_by_instance.setdefault(instance_id, []).append(
            {
                "logical_fire_id": logical_fire_id,
                "submitted_us": submitted_us,
                "complete_us": complete_us,
            }
        )
    runahead_leads = []
    eligible_pairs = 0
    overlapped_pairs = 0
    for attempts in attempts_by_instance.values():
        attempts.sort(key=lambda attempt: (
            attempt["submitted_us"], attempt["logical_fire_id"]
        ))
        for current, following in zip(attempts, attempts[1:]):
            if current["logical_fire_id"] == following["logical_fire_id"]:
                continue
            eligible_pairs += 1
            lead = current["complete_us"] - following["submitted_us"]
            runahead_leads.append(float(lead))
            if lead > 0:
                overlapped_pairs += 1

    return {
        "artifact": str(artifact),
        "records": len(records),
        "all_records": len(captured),
        "event_counts": dict(sorted(events.items())),
        "all_event_counts": dict(
            sorted(
                Counter(
                    str(record.get("event"))
                    for record, _within_markers in captured
                ).items()
            )
        ),
        "stage_us": {
            field: distribution(values)
            for field, values in sorted(stage_values.items())
        },
        "correlation": correlation,
        "ttft": {
            "processes": len(ttft_rows),
            "missing_processes": max(0, len(instantiated) - len(ttft_rows)),
            "stage_us": {
                field: distribution(values)
                for field, values in sorted(ttft_values.items())
            },
        },
        "runahead": {
            "eligible_pairs": eligible_pairs,
            "overlapped_pairs": overlapped_pairs,
            "overlap_rate": (
                overlapped_pairs / eligible_pairs if eligible_pairs else None
            ),
            "lead_us": distribution(runahead_leads) if runahead_leads else None,
        },
    }


def run_engine(
    engine: str,
    mode: str,
    python: str,
    output: Path,
    log: Path,
    arguments: list[str],
    expected_requests: int,
    expected_output_tokens: int,
    prefix_caching: bool,
    collect_fire_timing: bool,
    collect_client_timing: bool,
) -> dict[str, Any]:
    script = "pie_bench.py" if engine == "pie" else "vllm_bench.py"
    command = [
        python,
        str(HERE / script),
        mode,
        "--json-out",
        str(output),
        *arguments,
    ]
    environment = os.environ.copy()
    environment_overrides: dict[str, str] = {}
    if engine == "pie":
        environment.pop("PIE_FIRE_TIMING", None)
        if prefix_caching:
            environment.pop("PIE_KV_CACHE_ROOTS_MAX", None)
        else:
            environment_overrides["PIE_KV_CACHE_ROOTS_MAX"] = "0"
        if collect_fire_timing and not collect_client_timing:
            environment_overrides["PIE_FIRE_TIMING"] = "1"
        if collect_client_timing:
            environment_overrides["PIE_LEDGER_TIMING"] = "1"
        environment.update(environment_overrides)
    before = gpu_snapshot()
    started = datetime.now(timezone.utc).isoformat()
    begin = time.monotonic()
    print(f"$ {' '.join(command)}", flush=True)
    output.parent.mkdir(parents=True, exist_ok=True)
    with log.open("w", encoding="utf-8") as stream:
        result = subprocess.run(
            command,
            cwd=ROOT,
            stdout=stream,
            stderr=subprocess.STDOUT,
            env=environment,
            check=False,
        )
    elapsed = time.monotonic() - begin
    after = gpu_snapshot()
    if result.returncode != 0:
        raise RuntimeError(
            f"{engine} benchmark exited {result.returncode}; inspect {log}"
        )
    payload = json.loads(output.read_text())
    summary = payload["summary"]
    if (
        summary["requests"] != expected_requests
        or summary["completed"] != expected_requests
        or summary["failed"] != 0
    ):
        raise RuntimeError(f"{engine} benchmark did not complete every request")
    requests = payload.get("requests", [])
    if len(requests) != expected_requests:
        raise RuntimeError(f"{engine} benchmark returned the wrong request count")
    if any(
        not request.get("ok")
        or request.get("output_tokens") != expected_output_tokens
        for request in requests
    ):
        raise RuntimeError(
            f"{engine} benchmark did not produce the requested tokens per request"
        )
    if summary["output_tokens"] != expected_requests * expected_output_tokens:
        raise RuntimeError(f"{engine} benchmark output-token total is inconsistent")
    run = {
        "engine": engine,
        "command": command,
        "environment_overrides": environment_overrides,
        "started_at": started,
        "orchestration_s": elapsed,
        "gpu_before": before,
        "gpu_after": after,
        "result": str(output),
        "log": str(log),
        "summary": summary,
        "prompt_tokens_per_request": [
            request.get("prompt_tokens") for request in requests
        ],
    }
    if engine == "pie" and collect_fire_timing:
        timing_artifact = output.with_suffix(".fire-timing.ndjson")
        run["fire_timing"] = extract_fire_timing(
            log,
            timing_artifact,
            expected_requests,
        )
    return run


def common_arguments(args: argparse.Namespace) -> list[str]:
    requests = (
        ["--requests", str(args.requests)]
        if args.mode == "latency"
        else [
            "--num-requests",
            str(args.num_requests),
            "--concurrency",
            str(args.concurrency),
        ]
    )
    return [
        *requests,
        "--model",
        args.model,
        "--prompt",
        args.prompt,
        "--system",
        args.system,
        "--max-tokens",
        str(args.max_tokens),
        "--max-model-len",
        str(args.max_model_len),
        "--warmup",
        str(args.warmup),
        "--temperature",
        str(args.temperature),
        "--top-p",
        str(args.top_p),
        "--gpu-mem-util",
        str(args.gpu_mem_util),
        "--cpu-affinity",
        args.cpu_affinity,
        "--ignore-eos" if args.ignore_eos else "--no-ignore-eos",
        "--unique-prompts" if args.unique_prompts else "--no-unique-prompts",
    ]


def print_summary(aggregate: dict[str, Any]) -> None:
    latency = aggregate["configuration"]["mode"] == "latency"
    print("\n" + "=" * 78)
    metric = "latency_p50_ms" if latency else "output_tok_per_s"
    label = "median p50 ms" if latency else "median tok/s"
    print(f"{'engine':<12}{label:>16}{'MAD':>14}{'min':>14}{'max':>14}")
    print("-" * 78)
    for engine, stats in aggregate["engines"].items():
        values = stats[metric]
        print(
            f"{engine:<12}{values['median']:>16.2f}"
            f"{values['mad']:>14.2f}{values['min']:>14.2f}"
            f"{values['max']:>14.2f}"
        )
    if "pie_over_vllm" in aggregate:
        ratio = aggregate["pie_over_vllm"]
        print("-" * 78)
        ratio_label = "Pie speedup" if latency else "Pie/vLLM"
        print(
            f"{ratio_label:<12}{ratio['median'] * 100:>15.2f}%"
            f"{ratio['mad'] * 100:>13.2f}%"
            f"{ratio['min'] * 100:>13.2f}%"
            f"{ratio['max'] * 100:>13.2f}%"
        )
    print("=" * 78)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Repeated, alternating Pie/vLLM text throughput comparison"
    )
    parser.add_argument("--mode", choices=["tput", "latency"], default="tput")
    parser.add_argument("--preset", choices=sorted(PRESETS))
    parser.add_argument("--model", default="Qwen/Qwen3-0.6B")
    parser.add_argument("--inferlet-dir", default=os.environ.get("PIE_BENCH_INFERLET_DIR"))
    parser.add_argument("--prompt", default=BENCH_PROMPT)
    parser.add_argument("--system", default=BENCH_SYSTEM)
    parser.add_argument("--requests", type=int, default=16)
    parser.add_argument("--num-requests", type=int, default=256)
    parser.add_argument("--concurrency", type=int, default=64)
    parser.add_argument("--max-tokens", type=int, default=256)
    parser.add_argument("--max-model-len", type=int, default=2048)
    parser.add_argument("--warmup", type=int, default=2)
    parser.add_argument("--temperature", type=float, default=0.0)
    parser.add_argument("--top-p", type=float, default=1.0)
    parser.add_argument(
        "--ignore-eos", action=argparse.BooleanOptionalAction, default=True
    )
    parser.add_argument(
        "--unique-prompts", action=argparse.BooleanOptionalAction, default=True
    )
    parser.add_argument(
        "--prefix-caching", action=argparse.BooleanOptionalAction, default=False
    )
    parser.add_argument("--gpu-mem-util", type=float, default=0.9)
    parser.add_argument("--cpu-affinity", default="auto")
    parser.add_argument(
        "--vllm-max-num-batched-tokens",
        type=int,
        default=8192,
        help="Explicitly pin vLLM's prefill budget so batch and streaming "
        "clients resolve the same engine configuration.",
    )
    parser.add_argument("--repetitions", type=int, default=6)
    parser.add_argument("--cooldown", type=float, default=2.0)
    parser.add_argument("--out-dir", default="out/text-compare")
    parser.add_argument("--run-name")
    parser.add_argument("--pie-python", default=os.environ.get("PIE_PYTHON", sys.executable))
    parser.add_argument(
        "--vllm-python",
        default=os.environ.get("VLLM_PYTHON", "/root/.venv/vllm/bin/python"),
    )
    parser.add_argument(
        "--collect-fire-timing",
        action=argparse.BooleanOptionalAction,
        default=False,
        help="Enable correlated scheduler/CUDA timing for Pie and attach a "
        "measured-window summary. This adds instrumentation overhead.",
    )
    parser.add_argument(
        "--collect-client-timing",
        action=argparse.BooleanOptionalAction,
        default=False,
        help="Collect absolute per-token client-arrival stamps for occupancy "
        "reconstruction. This switches vLLM to its streaming client.",
    )
    parser.add_argument(
        "--engines", choices=["both", "pie", "vllm"], default="both"
    )
    parser.add_argument(
        "--max-prompt-token-delta-per-request", type=float, default=1.0
    )
    args = parser.parse_args()
    if args.preset:
        for field, value in PRESETS[args.preset].items():
            setattr(args, field, value)
    requested_model = args.model
    try:
        args.model = resolve_local_model(args.model)
    except FileNotFoundError as error:
        parser.error(str(error))
    args.requested_model = requested_model
    numeric_ranges = {
        "--repetitions": (args.repetitions, 1),
        "--requests": (args.requests, 1),
        "--num-requests": (args.num_requests, 1),
        "--concurrency": (args.concurrency, 0),
        "--max-tokens": (args.max_tokens, 1),
        "--max-model-len": (args.max_model_len, 1),
        "--vllm-max-num-batched-tokens": (
            args.vllm_max_num_batched_tokens,
            1,
        ),
        "--warmup": (args.warmup, 0),
    }
    for name, (value, minimum) in numeric_ranges.items():
        if value < minimum:
            parser.error(f"{name} must be at least {minimum}")
    for name, value in (
        ("--cooldown", args.cooldown),
        ("--temperature", args.temperature),
        ("--top-p", args.top_p),
        ("--gpu-mem-util", args.gpu_mem_util),
        (
            "--max-prompt-token-delta-per-request",
            args.max_prompt_token_delta_per_request,
        ),
    ):
        if not math.isfinite(value):
            parser.error(f"{name} must be finite")
    if args.cooldown < 0:
        parser.error("--cooldown must be non-negative")
    if not 0.0 <= args.temperature:
        parser.error("--temperature must be non-negative")
    if not 0.0 < args.top_p <= 1.0:
        parser.error("--top-p must be in (0, 1]")
    if not 0.0 < args.gpu_mem_util <= 1.0:
        parser.error("--gpu-mem-util must be in (0, 1]")
    if args.max_prompt_token_delta_per_request < 0:
        parser.error("--max-prompt-token-delta-per-request must be non-negative")

    engines = ["pie", "vllm"] if args.engines == "both" else [args.engines]
    if "pie" in engines and not args.inferlet_dir:
        parser.error("--inferlet-dir is required when Pie is selected")
    run_name = args.run_name or datetime.now(timezone.utc).strftime(
        "%Y%m%dT%H%M%SZ"
    )
    output_dir = (Path(args.out_dir).resolve() / run_name)
    if output_dir.exists():
        parser.error(f"run directory already exists: {output_dir}")
    output_dir.mkdir(parents=True, exist_ok=True)
    common = common_arguments(args)
    prefix_flag = "--prefix-caching" if args.prefix_caching else "--no-prefix-caching"
    engine_args = {
        "vllm": [
            *common,
            *(["--report-arrivals"] if args.collect_client_timing else []),
            prefix_flag,
            "--max-num-batched-tokens",
            str(args.vllm_max_num_batched_tokens),
        ]
    }
    if "pie" in engines:
        engine_args["pie"] = [
            *common,
            "--driver",
            "cuda_native",
            "--inferlet-dir",
            str(Path(args.inferlet_dir).resolve()),
            *(["--report-wall-clock"] if args.collect_client_timing else []),
        ]
    try:
        configured_pythons = {
            "pie": args.pie_python,
            "vllm": args.vllm_python,
        }
        pythons = {
            engine: resolve_executable(configured_pythons[engine])
            for engine in engines
        }
    except ValueError as error:
        parser.error(str(error))
    for engine in engines:
        if not Path(pythons[engine]).is_file():
            parser.error(f"{engine} interpreter does not exist: {pythons[engine]}")

    runs: list[dict[str, Any]] = []
    expected_requests = args.requests if args.mode == "latency" else args.num_requests
    for repetition in range(args.repetitions):
        order = engines
        if len(engines) == 2:
            order = ["vllm", "pie"] if repetition % 2 == 0 else ["pie", "vllm"]
        for position, engine in enumerate(order):
            stem = f"{repetition + 1:02d}-{position + 1}-{engine}"
            run = run_engine(
                engine,
                args.mode,
                pythons[engine],
                output_dir / f"{stem}.json",
                output_dir / f"{stem}.log",
                engine_args[engine],
                expected_requests,
                args.max_tokens,
                args.prefix_caching,
                args.collect_fire_timing,
                args.collect_client_timing,
            )
            run["repetition"] = repetition + 1
            run["position"] = position + 1
            runs.append(run)
            if args.cooldown > 0:
                time.sleep(args.cooldown)

    aggregate: dict[str, Any] = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "git_commit": subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
        ).strip(),
        "environment": {
            "cuda_visible_devices": os.environ.get("CUDA_VISIBLE_DEVICES"),
            "gpu": gpu_snapshot(),
        },
        "configuration": vars(args),
        "provenance": {
            "runner_sha256": sha256(Path(__file__).resolve()),
            "git_status": subprocess.check_output(
                ["git", "status", "--short"], cwd=ROOT, text=True
            ).splitlines(),
            "interpreters": {
                engine: {
                    "path": pythons[engine],
                    "version": subprocess.check_output(
                        [pythons[engine], "--version"],
                        text=True,
                        stderr=subprocess.STDOUT,
                    ).strip(),
                }
                for engine in engines
            },
            **(
                {
                    "inferlet_wasm_sha256": sha256(
                        Path(args.inferlet_dir).resolve()
                        / "target/wasm32-wasip2/release/text_completion_bench.wasm"
                    ),
                    "inferlet_manifest_sha256": sha256(
                        Path(args.inferlet_dir).resolve() / "Pie.toml"
                    ),
                }
                if "pie" in engines
                else {}
            ),
        },
        "runs": runs,
        "engines": {},
    }
    by_engine = {
        engine: [run for run in runs if run["engine"] == engine]
        for engine in engines
    }
    for engine, selected in by_engine.items():
        aggregate["engines"][engine] = {
            "output_tok_per_s": distribution(
                [run["summary"]["output_tok_per_s"] for run in selected]
            ),
            "wall_s": distribution(
                [run["summary"]["wall_s"] for run in selected]
            ),
        }
        latencies = [
            run["summary"]["latency_p50_ms"]
            for run in selected
            if run["summary"]["latency_p50_ms"] is not None
        ]
        if latencies:
            aggregate["engines"][engine]["latency_p50_ms"] = distribution(latencies)
    if len(engines) == 2:
        ratios = []
        for repetition in range(1, args.repetitions + 1):
            pie = next(
                run for run in runs
                if run["repetition"] == repetition and run["engine"] == "pie"
            )
            vllm = next(
                run for run in runs
                if run["repetition"] == repetition and run["engine"] == "vllm"
            )
            if pie["summary"]["output_tokens"] != vllm["summary"]["output_tokens"]:
                raise RuntimeError(
                    f"repetition {repetition} produced unequal output-token totals"
                )
            if (
                pie["prompt_tokens_per_request"]
                != vllm["prompt_tokens_per_request"]
            ):
                raise RuntimeError(
                    f"repetition {repetition} produced different aligned "
                    "per-request prompt token counts"
                )
            prompt_delta = abs(
                pie["summary"]["prompt_tokens"]
                - vllm["summary"]["prompt_tokens"]
            )
            if prompt_delta > (
                args.max_prompt_token_delta_per_request * expected_requests
            ):
                raise RuntimeError(
                    f"repetition {repetition} prompt-token delta {prompt_delta} "
                    "exceeds the configured limit"
                )
            if args.mode == "latency":
                ratios.append(
                    vllm["summary"]["latency_p50_ms"]
                    / pie["summary"]["latency_p50_ms"]
                )
            else:
                ratios.append(
                    pie["summary"]["output_tok_per_s"]
                    / vllm["summary"]["output_tok_per_s"]
                )
        aggregate["pie_over_vllm"] = distribution(ratios)

    comparison = output_dir / "comparison.json"
    temporary = output_dir / ".comparison.json.tmp"
    temporary.write_text(
        json.dumps(aggregate, indent=2, allow_nan=False) + "\n"
    )
    temporary.replace(comparison)
    print_summary(aggregate)
    print(f"\nWrote {comparison}")


if __name__ == "__main__":
    main()
