# N13 — B2 steady-state regression forensics

Date: 2026-07-18  
Status: **complete; deferred-lane identity unresolved by existing trace schema**

## Verdicts

| Hypothesis | Evidence | Verdict |
|---|---|---|
| H4 — KV amplification | Baseline steady KV-mutex median 5.07%; B2 19.70%; ratio **3.89×** | **CONFIRMED — conditional** |
| H1 — oneshot wake latency | N5 SchedulerHandle items 0/s in both binaries; B2 crossbeam/SchedulerHandle blocked share 0.000009% | **UNSUPPORTED** |
| H2 — accounting leak | N5 counter populations identical; all 256 lanes first-ready before N5; definitional share **0%** | **UNSUPPORTED** |
| Per-wave pattern | Mostly-zero waves with large fleet-wide bursts; B2 trends upward in runs 2/3 | **BURSTY, with degrading tendency** |

Three of four off-CPU captures failed the inherited ±0.5% throughput gate, so
H4's magnitude is conditional. The observed ratio still exceeds the
preregistered 1.5× threshold by a wide margin.

## Phase A — steady off-CPU

Window: `[fire+1000 ms, fire+1350 ms]`, 16 main Tokio workers.

| Run | Whole tok/s | N5 steady | Missing/wave | Deferred/wave | Demotions | First-full | Δ whole vs control | Gate |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| baseline control | 29,130.07 | 40,757.47 | 0.00 | 1.29 | 342 | 291.757 ms | — | control |
| baseline offcpu-r1 | 29,010.72 | 40,623.69 | 0.00 | 1.08 | 299 | 284.273 | −0.41% | **accepted** |
| baseline offcpu-r2 | 29,473.07 | 39,620.62 | 11.11 | 3.52 | 300 | 275.769 | +1.18% | conditional |
| B2 control | 28,148.63 | 34,588.77 | 14.00 | 8.09 | 268 | 188.261 | — | control |
| B2 offcpu-r1 | 28,536.64 | 36,095.35 | 8.34 | 3.85 | 151 | 190.714 | +1.38% | conditional |
| B2 offcpu-r2 | 28,329.48 | 36,293.69 | 20.57 | 2.21 | 159 | 190.425 | +0.64% | conditional |

| Captive fraction | Baseline r1 | Baseline r2 | Baseline median | B2 r1 | B2 r2 | B2 median |
|---|---:|---:|---:|---:|---:|---:|
| KV mutex | 2.87% | 7.27% | **5.07%** | 17.31% | 22.10% | **19.70%** |
| Broad RPC-like classifier | 8.08% | 9.67% | 8.88% | 7.45% | 6.14% | 6.80% |
| Idle park | 7.36% | 3.75% | 5.56% | 5.08% | 6.52% | 5.80% |
| Other block | 1.40% | 3.25% | 2.32% | 0.51% | 0.70% | 0.60% |

The broad B2 RPC-like value is **not** the awaitable SchedulerHandle surface.
Raw stacks split it as:

- baseline: crossbeam `SubmissionCompletion::recv` median **7.98%**, plus
  `drain_settled` bridge 0.90%;
- B2: crossbeam/SchedulerHandle **0.000009%**, while
  `futures_executor::block_on(pipeline::fire::drain_settled)` is **6.80%**.

Thus the ≤1% SchedulerHandle sanity check passes after stack attribution. The
nonzero broad bucket names a distinct completion-await bridge, not oneshot
task requeue latency.

### On-CPU diagnostic

Exact `/proc` CPU-tick deltas over the matched window:

| Binary | Main-worker core-seconds | Fraction of 16 workers |
|---|---:|---:|
| baseline | 0.160 | 2.86% |
| B2 | 0.150 | 2.68% |

B2 is lower by 0.18 percentage points, so there is no spin/churn signal.
`profile-bpfcc` failed to compile against this kernel; matched privileged
`perf cpu-clock:u` retries produced zero stack samples in both arms. No
on-CPU top stack can therefore be named, and no throughput claim is made from
these diagnostic runs.

## Phase B — wave pattern

The N5 series are not uniformly elevated. Missing and deferred are sparse,
large bursts:

| Run | Missing zero-wave share | Missing thirds | Missing max | Deferred zero-wave share | Deferred thirds | Deferred max |
|---|---:|---:|---:|---:|---:|---:|
| baseline-r1 | 99% | 3.96 / 0 / 0 | 95 | 47% | 2.33 / 1.76 / 1.24 | 9 |
| baseline-r2 | 92% | 22.33 / 0 / 0.92 | 150 | 51% | 13.21 / 1.29 / 1.52 | 117 |
| baseline-r3 | 99% | 9.30 / 0 / 0 | 214 | 48% | 2.17 / 1.62 / 0.58 | 8 |
| B2-r1 | 87% | 10.17 / 35.58 / 0 | 250 | 62% | 1.43 / 23.46 / 0 | 149 |
| B2-r2 | 77% | 0 / 31.28 / 32.04 | 183 | 65% | 0.28 / 23.76 / 15.44 | 157 |
| B2-r3 | 81% | 25.96 / 12.00 / 36.44 | 252 | 73% | 4.04 / 2.33 / 17.56 | 147 |

B2 runs 2 and 3 have positive late-window missing and deferred slopes; run 1
has one middle-window burst. Classification: **bursty with a degrading
tendency**, not uniform elevation.

Derived series:
`profiling-artifacts/n13-steady-forensics/derived/*n5-wave-series.csv`.

## Lane identity

Full timing names every missing lane at patience expiry, and the names
reconcile exactly to the recorded N5 missing totals.

| Missing distribution | Baseline | B2 |
|---|---:|---:|
| Unique lanes | 256/256 | 256/256 |
| Total N5 missing occurrences | 1,021 | 1,666 |
| Per-lane p50 | 4 | 7 |
| Per-lane max | 6 | 10 |
| CV | 0.308 | 0.230 |
| Top-10 share | 5.88% | 5.52% |

The late lanes rotate across the **entire fleet**; no persistent subset
explains the regression.

Deferred identities are **UNRESOLVED**. All available schemas record only the
deferred count. A ready-backlog reconstruction matched the recorded count in
35.1% of baseline waves and 31.1% of B2 waves, insufficient for an audited
identity verdict. No new engine instrumentation was added.

## Demotion-halving explanation

| Demotion evidence | Baseline | B2 |
|---|---:|---:|
| Patience-expiry trigger events | 70 | 37 |
| Actual demotions | 511 | 326 |
| Unique demoted lanes | 253 | 206 |
| Per-lane p50 / max | 2 / 4 | 2 / 3 |
| Trigger-time p50 | 244.202 ms | 942.135 ms |
| N5 trigger events | 9 | 11 |
| N5 actual demotions | 7 | 0 |

The reduction is caused by **fewer and much later trigger events**, not a new
steady eligibility population. B2's assembly hold and wave-clock reset defer
the first eligible expiry; after assembly, the demotion predicate is unchanged.

## H2 accounting audit

### Baseline `de54822a`

- Missing: active, non-demoted, below-depth pipelines absent from the candidate
  and not composer-deferred:
  `runtime/engine/src/scheduler/quorum.rs:570-585`.
- Deferred: unique process IDs with queued launches excluded by ordering,
  grouping, or the candidate stop:
  `runtime/engine/src/scheduler/worker.rs:2900-3017`.
- Demotions: missing pipelines not in submitted work, after grace and
  last-activity checks:
  `runtime/engine/src/scheduler/quorum.rs:635-675`.
- Exported counters use `missing.len()` and `candidate.deferred.len()`:
  `runtime/engine/src/scheduler/worker.rs:3210,3246`.

### B2 `5a65430e`

- Pending-bind IDs are inserted into `active` and are temporarily missing, but
  the wave is forbidden to fire while they remain pending:
  `runtime/engine/src/scheduler/quorum.rs:609-669`.
- Deferred construction is unchanged:
  `runtime/engine/src/scheduler/worker.rs:3164-3281`.
- After pending binds clear, demotion eligibility is the same predicate:
  `runtime/engine/src/scheduler/quorum.rs:687-727`.
- Exported counters remain `missing.len()` and `candidate.deferred.len()`:
  `runtime/engine/src/scheduler/worker.rs:3474,3510`.

In both full-trace arms all 256 lanes had a first readiness credit before N5,
and the N5 SchedulerHandle control census was zero. Therefore B2's temporary
bind population does not enter any emitted N5 wave. The definitional share of
the steady missing delta is **0%**.

## H1 steady RPC census

The N5 full traces contain **zero** scheduler lane-control items in both arms:
no bind/register, close, copy, freeze, or resume activity. The benchmark also
has no preemption activity. Surface area for a steady oneshot requeue penalty
is therefore 0 items/s.

Fresh `PIE_SCHED_TRACE` runs corroborate queue behavior but are diagnostic
only:

| Run | Whole tok/s | N5 steady | Missing/wave | Deferred/wave | Demotions | First-full |
|---|---:|---:|---:|---:|---:|---:|
| baseline sched-trace | 27,099.94 | 37,377.37 | 22.98 | 9.78 | 445 | 265.205 ms |
| B2 sched-trace | 28,056.96 | 35,439.38 | 13.25 | 2.81 | 127 | 190.514 ms |

## Diagnostic-run batteries

These runs carry no throughput claim.

| Run | Whole tok/s | N5 steady | Missing/wave | Deferred/wave | Demotions | First-full |
|---|---:|---:|---:|---:|---:|---:|
| baseline timeline | 29,683.08 | 41,565.19 | 0.00 | 1.08 | 401 | 268.608 ms |
| B2 timeline | 27,291.46 | 33,012.86 | 25.10 | 10.51 | 241 | 192.246 ms |
| baseline CPU ticks | 27,787.75 | 40,070.82 | 0.00 | 0.58 | 500 | 295.478 ms |
| B2 CPU ticks | 27,488.81 | 36,141.56 | 10.83 | 2.42 | 148 | 188.418 ms |
| baseline perf | 28,865.76 | 39,671.93 | 7.32 | 5.24 | 371 | 248.792 ms |
| B2 perf | 27,901.42 | 33,608.06 | 27.60 | 11.78 | 178 | 189.053 ms |

All N13 runs completed 256/256 with first-output prefix
`66fdcecbbed100f1`, zero rollback-rule firings, and zero scheduler-owned close
failures.

## Provenance and artifacts

| Item | Value |
|---|---|
| Predictions commit | `8861bd53` |
| Baseline code commit | `de54822a` |
| B2 code commit | `5a65430e` |
| Baseline engine SHA-256 | `8db6b8ebbf566369626374665c6b87f46eba770a0768b582c152ee3aeac31ae3` |
| B2 engine SHA-256 | `c95e75d481a41d7502dbe10bcd81e78c2c9d9ca5ebaa748c7f4f9b1f845080dd` |
| Guest3 WASM SHA-256 | `f5a7f4f6ee657eb7c7df2e26d3a2c4eae5a6c6a9feebd630684dee2fc4231732` |
| Shape | CUDA, Qwen3-0.6B, c0/256 + 2 warmup, 128 output tokens |
| Runtime | cap2, workers16, prewarm64, guest credits K=3 |

- Machine report:
  `profiling-artifacts/n13-steady-forensics/final-report.json`
- Raw Phase A:
  `profiling-artifacts/n13-steady-forensics/phase-a/`
- Fresh scheduler traces:
  `profiling-artifacts/n13-steady-forensics/phase-b/sched-trace/`
- Derived wave and lane CSVs:
  `profiling-artifacts/n13-steady-forensics/derived/`
