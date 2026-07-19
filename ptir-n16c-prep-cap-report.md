# N16c bounded preparation pumping

Date: 2026-07-19

## Verdict

**PARTIAL, one-shot diagnostic.** Limiting active preparations to 32 raised
N5 steady by **8.94%**, reduced missing/wave by **47.14%**, and reduced
deferred/wave by **84.72%**. It met the steady threshold but narrowly missed
the preregistered requirement to halve missing, so the conditional n=3 repeat
was not triggered.

The result supports unbounded preparation pumping as a material contributor,
not a complete root cause. Tighter limits did not continue the trend.

## Sweep

| Arm | Whole tok/s | N5 steady | Missing/wave | Deferred/wave | Demotions | First-full | Output SHA |
|---|---:|---:|---:|---:|---:|---:|---|
| Unlimited | 27,098.33 | 33,628.95 | 19.028 | 7.113 | 180 | 192.913 ms | `66fdcecbbed100f1` |
| Cap 32 | **28,422.70** | **36,636.47** | **10.058** | **1.087** | 145 | 189.489 ms | `66fdcecbbed100f1` |
| Cap 8 | 27,221.99 | 34,274.63 | 22.732 | 0.831 | 130 | 186.566 ms | `66fdcecbbed100f1` |
| Cap 1 | 25,690.75 | 34,445.90 | 24.592 | 0.171 | 93 | 184.601 ms | `66fdcecbbed100f1` |

| Arm | Whole delta | Steady delta | Missing delta | Deferred delta |
|---|---:|---:|---:|---:|
| Cap 32 | **+4.89%** | **+8.94%** | **-47.14%** | **-84.72%** |
| Cap 8 | +0.46% | +1.92% | +19.47% | -88.32% |
| Cap 1 | -5.19% | +2.43% | +29.24% | -97.60% |

## Interpretation

The diagnostic cap stops the scheduler preparation pump when
`active_preparations` reaches the selected limit. The outer loop then receives
and publishes preparation completions before admitting more work.

Cap 32's simultaneous steady gain and missing/deferred reduction is the first
direct behavior change consistent with the preparation-pump hypothesis.
However:

- It is a single run.
- Missing did not quite halve.
- Cap 8 and cap 1 reduce deferred work but increase missing, showing that
  excessive backpressure merely moves lanes from deferred into absent.
- Cap 32 remains 10.25% below the n=10 same-day A steady median of 40,819.90
  tok/s.

The likely production design is therefore not a globally tiny preparation
limit. It is moderate bounded pumping plus prompt result draining, with the
remaining ready-but-non-deferred barrier measured separately.

## Provenance and artifacts

| Item | Value |
|---|---|
| Predictions | `84a11a6b` |
| Diagnostic implementation | `c49c3153` |
| Diagnostic engine SHA-256 | `26dadfdba4592cb35758d735711de122f0b36ca3a8c6429c828f007cbff93546` |
| Machine report | `profiling-artifacts/n16c-prep-cap/final-report.json` |
| Raw runs | `profiling-artifacts/n16c-prep-cap/arms/compact/` |
| Preserved binary | `profiling-artifacts/n16c-prep-cap/binaries/diag/` |
