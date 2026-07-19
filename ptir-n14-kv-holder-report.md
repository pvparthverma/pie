# N14 — KV mutex holder forensics

Date: 2026-07-18  
Status: **complete under G1 override; all holder magnitudes conditional**

## Strict verdict

| Rule | Baseline | B2 | Result |
|---|---:|---:|---|
| Burst waves overlapping ≥2 ms hold | 4/5 = 80.0% | **5/16 = 31.25%** | CONVOY threshold 60% not met |
| Long-hold rate | 11.72/s | **25.21/s** | B2 has 2.15× more |
| Long-hold p50 / p99 | 3.045 / 4.244 ms | **3.194 / 5.230 ms** | B2 holds are modestly longer |
| Waiters per long hold p50 | 12.0 | **16.5** | B2 convoy size is larger |
| Burst-window utilization p50 | 66.1% | **21.3%** | SATURATION threshold 70% not met |
| Burst windows ≥70% utilization | 40.0% | **12.5%** | not saturation-dominant |
| Recorded hold p99 | 1.547 ms | **2.335 ms** | SATURATION requires <1 ms |

> **Verdict: NEITHER — conditional.**

B2 has more long scheduler-tag holds and more waiters per hold, but those holds
overlap only 31.25% of B2 missing bursts. The thresholded utilization and hold
p99 also fail the preregistered SATURATION rule. Neither mechanism explains the
majority of the observed B2 bursts under the strict criteria.

## Gates

The original G1 stop was explicitly overridden before any trace-on arm:
`profiling-artifacts/n14-kv-holder/g1-override.json`.

| Gate | Baseline | B2 | Result |
|---|---:|---:|---|
| G1 original whole | 28,133.06 | 27,181.11 | reference |
| G1 instrumented OFF | 28,772.62 | 26,911.32 | — |
| G1 delta | +2.27% | −0.99% | both fail ±0.5% |
| G2 trace OFF | 28,772.62 | 26,911.32 | reference |
| G2 trace ON | 27,761.13 | 27,699.62 | — |
| G2 delta | **−3.52%** | **+2.93%** | both fail ±0.5% |

G1 is operator-accepted despite failure. G2 failure makes all holder timing,
correlation, and utilization values **conditional**.

## Main trace-on battery

| Run | Whole tok/s | N5 steady | Missing/wave | Deferred/wave | Demotions | First-full | Records | Dropped |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| baseline-r1 | 28,100.65 | 41,242.39 | 1.43 | 1.45 | 456 | 256.418 ms | 2,916 | 0 |
| B2-r1 | 27,664.89 | 35,448.59 | 11.07 | 5.00 | 139 | 184.995 ms | 2,667 | 0 |
| baseline-r2 | 27,761.15 | 40,352.29 | 6.77 | 1.81 | 404 | 281.026 ms | 2,823 | 0 |
| B2-r2 | 27,413.82 | 35,384.14 | 14.90 | 9.25 | 164 | 192.417 ms | 2,701 | 0 |

All main and gate runs completed 256/256 with first-output prefix
`66fdcecbbed100f1`, zero rollback firings, and zero scheduler-owned close
failures.

## Holder distributions by tag

Only `host-other` and `scheduler` crossed the 250 µs wait/hold recording
threshold during N5.

| Binary / tag | Count | Count/s | Hold p50 | p90 | p99 | Max |
|---|---:|---:|---:|---:|---:|---:|
| baseline `host-other` | 2,237 | 2,383/s | 0.216 µs | 0.419 | 7.094 | 13.384 |
| B2 `host-other` | 1,986 | 2,086/s | 0.348 µs | 0.859 | 8.800 | 57.937 |
| baseline `scheduler` | 196 | 208.8/s | 499.114 µs | 1,660.383 | 3,325.707 | 4,253.835 |
| B2 `scheduler` | 152 | 159.7/s | 571.737 µs | 2,787.057 | 4,750.687 | 5,331.774 |

The long holds are scheduler-tag acquisitions from the flat-combining
`pie-kv-finalize` executor. `host-other` entries were recorded because their
wait exceeded threshold; their actual holds remain microsecond-scale.

## Long holds and convoy size

| Metric | Baseline | B2 |
|---|---:|---:|
| Holds ≥2 ms | 11 | 24 |
| Holds ≥2 ms per second | 11.72 | 25.21 |
| Duration p50 | 3.045 ms | 3.194 ms |
| Duration p90 | 4.153 ms | 4.510 ms |
| Duration p99 | 4.244 ms | 5.230 ms |
| Duration max | 4.254 ms | 5.332 ms |
| Overlapping waiters p50 | 12.0 | 16.5 |
| Overlapping waiters p90 | 16.0 | 17.0 |
| Overlapping waiters max | 17 | 17 |

B2 therefore has both **more long holds** and **more waiters per hold**.
However, burst correlation does not support these holds as the dominant source
of B2 missing bursts.

## Burst correlation

A burst is an N5 wave with `missing >= 32`. Its formation window is the prior
wave dispatch through its own dispatch.

| Run | Burst waves | Overlap ≥2 ms hold | Correlation |
|---|---:|---:|---:|
| baseline-r1 | 1 | 0 | 0% |
| baseline-r2 | 4 | 4 | 100% |
| **baseline aggregate** | **5** | **4** | **80.0%** |
| B2-r1 | 7 | 4 | 57.1% |
| B2-r2 | 9 | 1 | 11.1% |
| **B2 aggregate** | **16** | **5** | **31.25%** |

The dominant overlapping tag is `scheduler`.

Matched per-wave artifacts:
`profiling-artifacts/n14-kv-holder/derived/*n5-wave-holder-correlation.csv`.

## Utilization

The 250 µs trace undercounts sub-threshold holds by construction.

| Metric | Baseline | B2 |
|---|---:|---:|
| Burst-window utilization p50 | 66.1% | 21.3% |
| Burst-window utilization p90 | 79.5% | 75.8% |
| Burst-window utilization max | 82.4% | 99.7% |
| Burst windows ≥70% | 40.0% | 12.5% |
| Per-50 ms recorded-utilization max | 39.6% | 45.5% |

The preregistered 50 µs / five-second diagnostic did not produce data:
baseline terminated with a segmentation fault before result and trace dump;
B2 was not run afterward under the stop discipline. Consequently the
total-rate × mean-hold auxiliary estimate is unavailable.

## Dormant instrumentation

`PIE_KV_LOCK_TRACE` is cached once. Trace OFF executes the original plain
mutex lock path. Trace ON measures wait and hold time, records qualifying
entries into a preallocated 1,048,576-entry
`crossbeam_queue::ArrayQueue`, and serializes after runtime shutdown.

Record:

```text
{t_acquire_us, wait_ns, hold_ns, tag}
```

Related code:

- recorder/wrapper/dump: `runtime/engine/src/store/registry.rs`
- post-wall dump: `runtime/engine/src/bootstrap.rs:50-57`
- envs: `PIE_KV_LOCK_TRACE`, `PIE_KV_LOCK_TRACE_FILE`,
  `PIE_KV_LOCK_TRACE_THRESHOLD_US`

## Production call-site → tag mapping

47 production acquisitions were converted. Remaining direct
`stores.kv.lock()` uses are test-only.

| File and lines | Count | Tag |
|---|---:|---|
| `inferlet/host/forward.rs:355` | 1 | `host-other` |
| `inferlet/host/kv_working_set.rs:31,48,65,89,111,137` | 6 | `host-working-set` |
| `inferlet/process/preemption.rs:161,196` | 2 | runtime-selected `preemption-suspend` / `preemption-restore` |
| `inferlet/process/preemption.rs:481,540` | 2 | `preemption-suspend` |
| `inferlet/process/preemption.rs:564,618` | 2 | `preemption-restore` |
| `pipeline/fire.rs:114` | 1 | `reclaim` |
| `pipeline/fire.rs:671,784,952,998,1037,1230,1568,1758,1772,1817,1844,1903,1944,2008` | 14 | `host-other` |
| `pipeline/offload.rs:1190,1317,1347,1352,1372,1412,1422,1435,1452,1469` | 10 | `host-other` |
| `server/handler.rs:48` | 1 | `other` |
| `store/kv/working_set.rs:84` | 1 | `host-working-set` |
| `store/reclaim.rs:1953,1960,1967,1979,1986` | 5 | `reclaim` |
| `store/registry.rs:264` | 1 | `scheduler` |
| `store.rs:96` | 1 | `other` |

## Provenance

| Item | Value |
|---|---|
| Predictions commit | `d554545d` |
| Instrumentation commit | `0297385f` |
| G1 override commit | `9621213b` |
| Baseline instrumentation commit | `09b00c12` |
| Baseline original engine | `8db6b8ebbf566369626374665c6b87f46eba770a0768b582c152ee3aeac31ae3` |
| Baseline instrumented engine | `485aad91d374498092c105d6e869f96cf42d931ea72657c3b328a9f99714692f` |
| B2 original engine | `c95e75d481a41d7502dbe10bcd81e78c2c9d9ca5ebaa748c7f4f9b1f845080dd` |
| B2 instrumented engine | `23f17b1c0e81bd4e478108c0e01e644034a25797ef864090c7414fb2807f2146` |
| Guest3 WASM | `f5a7f4f6ee657eb7c7df2e26d3a2c4eae5a6c6a9feebd630684dee2fc4231732` |
| Shape | CUDA, Qwen3-0.6B, c0/256 + 2 warmup, 128 output tokens |

## Artifacts

- Machine report: `profiling-artifacts/n14-kv-holder/final-report.json`
- G1: `profiling-artifacts/n14-kv-holder/gates/g1/`
- G2: `profiling-artifacts/n14-kv-holder/gates/g2/`
- Main traces: `profiling-artifacts/n14-kv-holder/arms/trace/`
- Failed low-threshold diagnostic:
  `profiling-artifacts/n14-kv-holder/arms/low50/baseline-low50.log`
- Derived correlation CSVs:
  `profiling-artifacts/n14-kv-holder/derived/`
- Preserved binaries: `profiling-artifacts/n14-kv-holder/binaries/`
