# B2 — assembly-aware quorum

Date: 2026-07-18  
Status: **complete; stopped after P1 failure**

## Strict verdicts

| Rule | Baseline | B2 | Result |
|---|---:|---:|---|
| P1 whole median | 28,803.72 tok/s | 26,700.29 tok/s (**−7.30%**) | **FAIL**; required ≥30,243.90 |
| P2 device first-full | 274.671 ms median | 190.023 ms median; reached 3/3 | **PASS**, including ≤240 ms stretch |
| P3 N5 steady median | 39,341.95 tok/s | 33,321.42 tok/s (**−15.30%**) | **FLAG**; outside ±1.5% |
| P4 missing/wave | 3.014 | 21.107 | **FAIL**; limit 3.514 |
| P4 demotions | 510 | 235 | paired check passes; preregistered absolute limit 190.8 fails |
| P5 front spans | received 9.131 ms; task 224.815 ms | received 14.207 ms; task 14.216 ms | front-span subchecks pass |
| P5 assembly | dispatch 277.956 ms; bind occupancy 201.739 ms | dispatch 98.249 ms; bind occupancy 86.077 ms | **FAIL** against preregistered ~220/~209 ms expectation |

P1 failed, so the preregistered stop rule applied. No iteration, tuning, or
additional fix was attempted.

## Compact interleaved runs

Order was exactly `baseline-r1, B2-r1, baseline-r2, B2-r2, baseline-r3,
B2-r3`.

| Run | Whole tok/s | N5 steady tok/s | Missing/wave | Deferred/wave | Depth-capped/wave | Demotions | Device first-full |
|---|---:|---:|---:|---:|---:|---:|---:|
| baseline-r1 | 27,549.04 | 39,341.95 | 1.284 | 1.770 | 0.000 | 670 | 294.029 ms |
| B2-r1 | 28,070.38 | 34,531.16 | 15.324 | 8.394 | 0.000 | 350 | 189.880 ms |
| baseline-r2 | 28,803.72 | 38,991.12 | 7.658 | 5.288 | 0.000 | 510 | 274.671 ms |
| B2-r2 | 26,269.13 | 33,321.42 | 21.107 | 13.160 | 0.000 | 235 | 190.023 ms |
| baseline-r3 | 29,681.77 | 40,442.40 | 3.014 | 1.451 | 0.000 | 282 | 268.472 ms |
| B2-r3 | 26,700.29 | 33,006.65 | 24.959 | 8.110 | 0.000 | 193 | 191.288 ms |
| **baseline median** | **28,803.72** | **39,341.95** | **3.014** | **1.770** | **0.000** | **510** | **274.671 ms** |
| **B2 median** | **26,700.29** | **33,321.42** | **21.107** | **8.394** | **0.000** | **235** | **190.023 ms** |

Every run completed 256/256 requests with first-output prefix
`66fdcecbbed100f1`. Rollback-rule firings and scheduler-owned close failures
were zero.

## Assembly-window evidence

The B2 invariant operated as specified in the conditional production-shape
trace:

| Metric | Baseline | B2 |
|---|---:|---:|
| Measured bind controls | 512 | 512 |
| Binds completed before first wave | 10 | **512** |
| Waves between first and last bind | 44 | **0** |
| Per-bind occupancy p50 | 0.160 ms | 0.150 ms |
| Per-bind occupancy p90 | 0.213 ms | 0.172 ms |
| Per-bind occupancy p99 | 4.208 ms | **0.395 ms** |
| Mean occupancy excluding max | 0.381 ms | 0.158 ms |
| First wave size | 7 | **14** |
| First wave after first bind | 2.520 ms | 85.865 ms |

Thus B2 did make the lane drain binds contiguously at low per-bind occupancy.
The first wave nevertheless contained only 14 lanes. The measured first-fire
submit spread remained 55.771 ms after bind assembly, and subsequent waves
accumulated the P4 missing/deferred regression.

The separate 64-lane verification trace also drained 128/128 binds before the
first measured wave with no intervening wave. Its warm bind occupancy was
p50/p90/p99 0.136/0.155/0.488 ms; one cold fifth-bind outlier was 526.060 ms.

## Conditional waterfall and bind queue

| Fleet span | Baseline ms | B2 ms |
|---|---:|---:|
| received | 9.131 | 14.207 |
| task start | 224.815 | 14.216 |
| prewarm admitted | 224.815 | 14.215 |
| instantiated | 247.526 | 14.588 |
| guest main | 247.528 | 14.620 |
| execution admitted | 247.521 | 14.614 |
| first prep complete | 269.650 | 55.856 |
| ready | 269.717 | 55.417 |
| dispatch | 277.956 | 98.249 |

Both waterfalls reconcile with zero residual.

| Bind metric | Baseline | B2 |
|---|---:|---:|
| `driver_bind` p50 | 6.161 ms | 31.142 ms |
| `driver_bind` p90 | 12.265 ms | 39.631 ms |
| `driver_bind` p99 | 18.777 ms | 41.607 ms |
| `driver_bind` max | 19.861 ms | 41.716 ms |
| `register_channels_bind` controls | 516 | 516 |
| Control occupancy total | 201.739 ms | 86.077 ms |
| Control start span | 557.208 ms | 377.327 ms |
| First-fire submit span | 265.511 ms | 55.771 ms |

Full timing is a known perturbator, so P5 and these magnitudes are
**conditional**.

## Verification and provenance

The unit invariant used four active lanes with two pending binds: the candidate
reported two present/two missing and held even after 60 seconds and under a
structural-full signal; after both binds completed and readiness arrived, it
fired with zero missing. The complete engine test suite passed. CUDA smoke
completed 8/8 with missing/wave 0, demotions 0, clean teardown, and zero
rollback firings.

| Item | Value |
|---|---|
| Predictions commit | `64493c78` |
| B2 implementation commit | `5a65430e` |
| B1 implementation base | `ba9a78493fd3996e79f7b82b0ffd4447deee34e0` |
| Baseline source commit | `de54822a` |
| Baseline engine SHA-256 | `8db6b8ebbf566369626374665c6b87f46eba770a0768b582c152ee3aeac31ae3` |
| B2 engine SHA-256 | `c95e75d481a41d7502dbe10bcd81e78c2c9d9ca5ebaa748c7f4f9b1f845080dd` |
| Guest3 WASM SHA-256 | `f5a7f4f6ee657eb7c7df2e26d3a2c4eae5a6c6a9feebd630684dee2fc4231732` |
| Shape | CUDA, Qwen3-0.6B, c0/256 + 2 warmup, 128 output tokens |
| Runtime | cap2, workers16, prewarm64, guest credits K=3 |

Compact runs used `PIE_LEDGER_TIMING=1`,
`PIE_KV_CACHE_ROOTS_MAX=0`, and unset `PIE_FIRE_TIMING` /
`PIE_SCHED_MAX_IN_FLIGHT`. Waterfall runs replaced compact timing with
`PIE_FIRE_TIMING=1`; all other inputs were identical. Guest2 was restored
after measurement.

## Artifacts

- Machine report: `profiling-artifacts/b2-assembly-quorum/final-report.json`
- Predictions: `profiling-artifacts/b2-assembly-quorum/predictions.json`
- Smoke: `profiling-artifacts/b2-assembly-quorum/smoke/`
- Verification trace: `profiling-artifacts/b2-assembly-quorum/debug-trace/`
- Compact raw runs: `profiling-artifacts/b2-assembly-quorum/arms/compact/`
- Waterfall raw runs: `profiling-artifacts/b2-assembly-quorum/arms/waterfall/`
- Preserved binaries: `profiling-artifacts/b2-assembly-quorum/binaries/`
