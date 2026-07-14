#!/usr/bin/env python3
"""Repeated, order-balanced Pie/vLLM text-throughput comparison."""

from __future__ import annotations

import argparse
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

from common import BENCH_PROMPT, BENCH_SYSTEM

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent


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
        if prefix_caching:
            environment.pop("PIE_KV_CACHE_ROOTS_MAX", None)
        else:
            environment_overrides["PIE_KV_CACHE_ROOTS_MAX"] = "0"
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
    return {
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
    }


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
    parser.add_argument("--model", default="Qwen/Qwen3-0.6B")
    parser.add_argument("--inferlet-dir")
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
    parser.add_argument("--repetitions", type=int, default=6)
    parser.add_argument("--cooldown", type=float, default=2.0)
    parser.add_argument("--out-dir", default="out/text-compare")
    parser.add_argument("--run-name")
    parser.add_argument("--pie-python", default=sys.executable)
    parser.add_argument("--vllm-python", default="/root/.venv/vllm/bin/python")
    parser.add_argument(
        "--engines", choices=["both", "pie", "vllm"], default="both"
    )
    parser.add_argument(
        "--max-prompt-token-delta-per-request", type=float, default=1.0
    )
    args = parser.parse_args()
    numeric_ranges = {
        "--repetitions": (args.repetitions, 1),
        "--requests": (args.requests, 1),
        "--num-requests": (args.num_requests, 1),
        "--concurrency": (args.concurrency, 1),
        "--max-tokens": (args.max_tokens, 1),
        "--max-model-len": (args.max_model_len, 1),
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
    if len(engines) == 2 and args.repetitions % 2 != 0:
        parser.error("--repetitions must be even for an order-balanced comparison")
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
    engine_args = {"vllm": [*common, prefix_flag]}
    if "pie" in engines:
        engine_args["pie"] = [
            *common,
            "--driver",
            "cuda_native",
            "--inferlet-dir",
            str(Path(args.inferlet_dir).resolve()),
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
