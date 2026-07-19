# N16 exploratory phase-jitter diagnostics

Date: 2026-07-19

## Ranked hypotheses

| Rank | Hypothesis | Verdict | Evidence |
|---:|---|---|---|
| 1 | Scheduler-to-prepare admission and prepare-result publication jitter | **SUPPORTED — strongest** | U5 enqueue→prepare-start p99 14.56 ms vs A 2.40 ms; prepared→ready p99 8.76 ms vs A 77 us |
| 2 | Rare guest/Tokio wake-to-submit bursts | **SUPPORTED — burst-only** | U5 submitted-spread median 1.47 ms but p99 30.15 ms; A median 8.28 ms, p99 12.95 ms |
| 3 | Wave phase/demotion feedback | **SUPPORTED, simple patience model refuted** | 3/9/12 ms patience sweep is non-monotonic; 3 ms has the lowest missing count |
| 4 | Prepare computation saturation | **REFUTED** | Prepare execution p99 is 29 us in U5 vs 32 us in A; `pie-prepare` is parked 88% of N5 |
| 5 | Raw scheduler-thread CPU saturation | **REFUTED** | `pie-sched-0` is parked 65.6% of N5 |
| 6 | Remaining submit-path mutex convoy | **REFUTED by U5** | Removing the last known submit mutex still leaves U5 steady -11.26% vs A |

The strongest remaining mechanism is not a long-running prepare operation. It
is delayed admission into the single prepare worker and delayed publication of
completed preparation back into scheduler readiness.

## Full-fire timing experiment

One A and one U5 run used full `PIE_FIRE_TIMING`. A changed -2.59% versus its
compact median (**conditional**); U5 changed -3.40% (**void**). Absolute timing
magnitudes therefore retain those gate labels, but the stage identity and
orders-of-magnitude tail differences are reported.

### Per-fire stage latency

| Stage | A p50 / p99 | U5 p50 / p99 | Interpretation |
|---|---:|---:|---|
| submit → scheduler enqueue | 6 us / 1.80 ms | 432 us / 2.73 ms | U5 producer/inbox hop is consistently slower |
| enqueue → prepare start | 152 us / 2.40 ms | 299 us / **14.56 ms** | Dominant prepare-admission tail |
| prepare execution | 2 us / 32 us | 1 us / 29 us | Computation itself is acquitted |
| prepared → ready publication | 4 us / 77 us | 3 us / **8.76 ms** | Dominant scheduler result-drain tail |
| ready → dispatch | 4.94 ms / 10.99 ms | 6.43 ms / 21.54 ms | Readiness tails propagate into wave delay |

### Per-wave arrival spread

| Metric | A p50 / p99 | U5 p50 / p99 |
|---|---:|---:|
| Host submitted spread | 8.28 / 12.95 ms | 1.47 / **30.15 ms** |
| Scheduler-enqueued spread | 8.27 / 12.96 ms | 0.53 / **29.56 ms** |
| Prepare-start spread | 7.96 / 12.98 ms | 0.50 / **16.79 ms** |
| Ready spread | 7.14 / 11.84 ms | 0.45 / **13.39 ms** |
| Latest ready vs earliest-ready+6 ms | +1.14 / +5.84 ms | -5.55 / +7.39 ms |
| Dispatch vs deadline proxy | +5.51 / +8.84 ms | +0.77 / +18.73 ms |

U5 is usually tightly phased, but rare waves split into 13–30 ms tails. Missing
correlations with any single spread metric are weak (absolute `r < 0.10`), so
this is not one continuously overloaded stage; it is episodic phase breakage.

Derived per-wave data:

- `profiling-artifacts/n16-phase-jitter/derived/A-full.n5-wave-arrivals.csv`
- `profiling-artifacts/n16-phase-jitter/derived/U5-full.n5-wave-arrivals.csv`

## Wave-patience causal sweep

Single U5 diagnostics changed only `PIE_SCHED_WAVE_WINDOW_US`.

| Patience | Whole tok/s | N5 steady | Missing/wave | Deferred/wave | First-full |
|---:|---:|---:|---:|---:|---:|
| 3 ms | 27,920.07 | 37,002.53 | **2.942** | 1.304 | 194.555 ms |
| 6 ms | 27,513.51 median | 35,626.17 median | 14.875 | 5.403 | 192.478 ms median |
| 9 ms | 26,982.62 | 34,419.97 | 13.662 | 6.845 | 186.340 ms |
| 12 ms | **28,210.69** | 36,012.36 | 5.130 | 8.377 | 191.672 ms |

The response is non-monotonic. In particular, shortening to 3 ms reduces
missing sharply, so “6 ms is simply too short” is refuted. Patience changes the
phase/demotion trajectory rather than merely waiting longer for one stable
arrival distribution. These are single diagnostic runs, not ratified defaults.

## All-thread frame-pointer capture

The U5 all-thread capture ran at 26,813.60 tok/s (-2.54% versus its compact
median, **conditional**). N5 parked fractions:

| Thread group | TIDs | Parked fraction | Dominant parked state |
|---|---:|---:|---|
| `pie-prepare` | 1 | **88.0%** | 331.7 ms unresolved futex/receive; 98.4 ms inside submit preparation |
| `pie-sched-0` | 1 | **65.6%** | 316.5 ms parked on scheduler inbox receive |
| `pie-kv-finalize` | 1 | **71.7%** | 346.0 ms parked waiting for jobs; only 2.6 ms in commit lock wait |
| `pie-driver-0` and inherited CUDA workers | 10 | 90.6% | condition-variable waits |
| CUDA event handler | 1 | 99.5% | poll |

Neither the prepare thread, scheduler thread, nor KV finalizer is continuously
CPU-saturated. The prepare worker spends little time computing, while the
fire-timing ledger shows long delays before work reaches it and before its
result becomes ready. This localizes the likely cause to scheduler orchestration
and phase coupling, not compute capacity.

Thread summary:
`profiling-artifacts/n16-phase-jitter/derived/U5-all.n5-thread-summary.csv`.

## Conclusion

The observed failure mechanism is still late/narrow waves, but the likely cause
is now narrower:

> **Episodic scheduler/prepare handoff and result-publication jitter breaks the
> otherwise tight 256-lane phase.**

The single prepare thread is not compute-bound, and changing patience does not
produce a monotonic recovery. Further mutex hunting is not supported by these
results.

## Provenance and artifacts

| Item | Value |
|---|---|
| Baseline engine | `8db6b8ebbf566369626374665c6b87f46eba770a0768b582c152ee3aeac31ae3` |
| U5 engine | `32316e186bf466e834a260d722039aa8a6bdb7e90683cfc5015fda124fa72e2e` |
| U5 frame-pointer engine | `16c57f5bad0aa5ab51b042c81cd9745742405bb8f6890bd8419dd4f7adcb5900` |
| Guest3 WASM | `f5a7f4f6ee657eb7c7df2e26d3a2c4eae5a6c6a9feebd630684dee2fc4231732` |
| Machine report | `profiling-artifacts/n16-phase-jitter/final-report.json` |
| Full timing | `profiling-artifacts/n16-phase-jitter/arms/full/` |
| Patience sweep | `profiling-artifacts/n16-phase-jitter/arms/window-sweep/` |
| All-thread capture | `profiling-artifacts/n16-phase-jitter/arms/all-thread/` |
