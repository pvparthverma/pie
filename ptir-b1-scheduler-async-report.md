# B1 — awaitable SchedulerHandle RPC surface

Date: 2026-07-18  
Status: **complete; stopped after P1/P2 failure**

## Strict verdicts

| Rule | Baseline | B1 | Result |
|---|---:|---:|---|
| P1 whole median | 29,087.63 tok/s | 24,087.03 tok/s (**−17.19%**) | **FAIL**; required ≥30,542.02 |
| P2 device first-full median | 335.018 ms | **never reached in 3/3 runs** | **FAIL**; required ≤200 ms |
| P3 N5 steady median | 40,735.83 tok/s | 29,221.82 tok/s (**−28.27%**) | **FLAG**; outside ±1.5% |
| P4 missing/wave | 0.000 | 11.859 | **FAIL** |
| P4 demotions | 159 | 218 (**+37.11%**) | **FAIL** |
| P5 received span | 83.799 ms paired baseline; 73.986 ms N11 reference | 10.187 ms | **PASS, conditional**; paired shrink 87.84% |
| P5 task-start span | 241.022 ms paired baseline; 141.477 ms N11 reference | 11.074 ms | **PASS, conditional**; paired shrink 95.41% |

P1 and P2 failed, so the preregistered stop rule applied. No iteration, tuning,
or additional fix was attempted.

## Compact interleaved runs

Order was exactly `baseline-r1, B1-r1, baseline-r2, B1-r2, baseline-r3,
B1-r3`.

| Run | Whole tok/s | N5 steady tok/s | Missing/wave | Deferred/wave | Depth-capped/wave | Demotions | Device first-full |
|---|---:|---:|---:|---:|---:|---:|---:|
| baseline-r1 | 29,024.19 | 40,624.84 | 0.000 | 1.194 | 0.000 | 256 | 343.878 ms |
| B1-r1 | 24,087.03 | 26,321.30 | 6.635 | 2.760 | 0.000 | 210 | not reached |
| baseline-r2 | 29,195.81 | 41,909.73 | 0.162 | 1.581 | 0.000 | 69 | 335.018 ms |
| B1-r2 | 23,941.51 | 29,221.82 | 12.544 | 3.878 | 0.000 | 218 | not reached |
| baseline-r3 | 29,087.63 | 40,735.83 | 0.000 | 1.056 | 0.000 | 159 | 313.121 ms |
| B1-r3 | 24,860.82 | 31,442.10 | 11.859 | 2.090 | 0.000 | 240 | not reached |
| **baseline median** | **29,087.63** | **40,735.83** | **0.000** | **1.194** | **0.000** | **159** | **335.018 ms** |
| **B1 median** | **24,087.03** | **29,221.82** | **11.859** | **2.760** | **0.000** | **218** | **not reached** |

Every run completed 256/256 requests with the canonical first-output prefix
`66fdcecbbed100f1`. Rollback-rule firings and scheduler-owned close failures
were both zero.

## Conditional full-timing pair

| Run | Whole tok/s | N5 steady tok/s | Missing/wave | Deferred/wave | Demotions | Device first-full |
|---|---:|---:|---:|---:|---:|---:|
| baseline-waterfall | 28,847.50 | 40,676.85 | 1.644 | 1.178 | 236 | 295.132 ms |
| B1-waterfall | 22,797.14 | 24,998.73 | 2.777 | 2.204 | 256 | not reached |

| Fleet span | Baseline ms | B1 ms | Change |
|---|---:|---:|---:|
| received | 83.799 | 10.187 | −87.84% |
| task start | 241.022 | 11.074 | −95.41% |
| prewarm admitted | 241.023 | 11.074 | −95.41% |
| instantiated | 251.623 | 12.823 | −94.90% |
| guest main | 251.626 | 12.827 | −94.90% |
| execution admitted | 251.769 | 12.836 | −94.90% |
| first prep complete | 273.260 | 136.093 | −50.20% |
| ready | 273.870 | 136.091 | −50.31% |
| dispatch | 275.822 | 139.841 | −49.30% |

Both waterfalls reconcile with zero residual. P5 passes, but all magnitudes
remain conditional because full `PIE_FIRE_TIMING` is a known perturbator.

## P4 queue evidence

The awaitable surface collapsed the receipt/task fleet spread, while the same
run exposed a serialized bind-control queue:

| Metric | Baseline | B1 |
|---|---:|---:|
| `driver_bind` p50 | 5.864 ms | 111.569 ms |
| `driver_bind` p90 | 11.972 ms | 666.660 ms |
| `driver_bind` p99 | 20.040 ms | 683.015 ms |
| `driver_bind` max | 23.498 ms | 695.730 ms |
| `register_channels_bind` controls | 516 | 516 |
| control occupancy total | 209.044 ms | 655.680 ms |
| control start span | 562.050 ms | 1,080.353 ms |
| first-fire submit span | 265.744 ms | 136.179 ms |

Thus the P4 bind-storm concern is **live** in this round: birth tasks started
together, the bind RPC wait distribution expanded by more than an order of
magnitude, missing/wave rose, and no B1 compact run reached full device width.

## Implementation and blocking proof

All bounded-response SchedulerHandle methods use
`tokio::sync::oneshot`; their dispatch and hostcall paths are async.
`register_program` and `register_channels_bind` drop `program_ids` guards
before awaiting. `close_instance` and, by operator clarification,
`close_channel` are ordered fire-and-forget. Programs are retained on a
cancelled reply because the driver ABI has no unregister verb; created
instances/channels and their wait slots are rolled back.

There are **no `blocking_recv()` exceptions** and no `rx.recv()` left on the
SchedulerHandle client surface. Remaining blocking receives in
`scheduler/worker.rs` are:

| Site | Justification |
|---|---|
| `728–733` lane shutdown response | Explicitly out-of-scope shutdown handshake after `lane_inflight == 0`. |
| `1477` preparation worker queue | Dedicated synchronous preparation thread, not a Tokio caller. |
| `2096`, `2140` scheduler inbox | Explicitly out-of-scope plain scheduler thread inbox. |
| `4973` test reply pump | `cfg(test)` lane synchronization helper only. |

The CUDA smoke completed 8/8 requests with missing/wave 0, demotions 0, clean
teardown, and zero rollback-rule firings.

## Provenance and fixed configuration

| Item | Value |
|---|---|
| Predictions commit | `9b6901c1` |
| B1 implementation commit | `ba9a78493fd3996e79f7b82b0ffd4447deee34e0` |
| Baseline source commit | `de54822a` |
| Baseline engine SHA-256 | `8db6b8ebbf566369626374665c6b87f46eba770a0768b582c152ee3aeac31ae3` |
| B1 engine SHA-256 | `473b050949bac6cf94b9aeac577a2bab7c5e27c3390a36f5be377c9ddf721bcd` |
| Guest3 WASM SHA-256 | `f5a7f4f6ee657eb7c7df2e26d3a2c4eae5a6c6a9feebd630684dee2fc4231732` |
| Shape | CUDA, Qwen3-0.6B, c0/256 + 2 warmup, 128 output tokens |
| Runtime | cap2, workers16, prewarm64, guest credits K=3 |

Compact runs used `PIE_LEDGER_TIMING=1`,
`PIE_KV_CACHE_ROOTS_MAX=0`, and unset `PIE_FIRE_TIMING` /
`PIE_SCHED_MAX_IN_FLIGHT`. Waterfall runs replaced compact timing with
`PIE_FIRE_TIMING=1`; all other inputs were identical.

## Artifacts

- Machine report: `profiling-artifacts/b1-scheduler-async/final-report.json`
- Predictions: `profiling-artifacts/b1-scheduler-async/predictions.json`
- Smoke: `profiling-artifacts/b1-scheduler-async/smoke/`
- Compact raw runs: `profiling-artifacts/b1-scheduler-async/arms/compact/`
- Waterfall raw runs: `profiling-artifacts/b1-scheduler-async/arms/waterfall/`
- Preserved binaries: `profiling-artifacts/b1-scheduler-async/binaries/`
