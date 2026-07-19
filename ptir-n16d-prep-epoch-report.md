# N16d preparation-epoch diagnostic

Date: 2026-07-19

## Verdict

**REFUTED for the scheduler-pass proxy.** Publishing all preparations admitted
by one `dispatch_ready_items` pass as an epoch reduced N5 steady by **6.20%**
and created missing/deferred work. The conditional n=3 repeat was not
triggered.

This does not test a real `ReadyWavePlan`: observed epoch boundaries did not
match wave boundaries.

## Pair

| Arm | Whole tok/s | N5 steady | Missing/wave | Deferred/wave | Demotions | First-full | Output SHA |
|---|---:|---:|---:|---:|---:|---:|---|
| Default | 26,736.25 | **37,002.22** | **0.000** | **0.507** | 217 | 185.739 ms | `66fdcecbbed100f1` |
| Prep epoch | 26,907.49 | 34,708.02 | 9.803 | 8.070 | 8 | 185.529 ms | `66fdcecbbed100f1` |

Epoch versus default: whole **+0.64%**, steady **-6.20%**, deferred
**+1,491.67%**.

## Why the proxy failed

| Epoch statistic | Value |
|---|---:|
| Epochs | 2,271 |
| Total preparations | 33,024 |
| Mean size | 14.54 |
| p50 | 3 |
| p90 | 43 |
| p99 | 135.2 |
| Max | 256 |
| Size-1 epochs | 927 |

A scheduler pass is not a wave generation. The proxy therefore withheld
readiness for thousands of tiny, unrelated fragments rather than preparing
one complete successor wave. It moved publication later without creating an
immutable next-wave plan, increasing both missing and deferred work.

The experiment rules out "batch whatever one dispatch pass happens to admit."
It does not rule out true double buffering keyed to an explicit wave/dispatch
epoch. That design would require a scheduler-owned `BuildingWave` whose
membership is defined by the next run-ahead slot, not incidental queue-pass
boundaries.

## Provenance and artifacts

| Item | Value |
|---|---|
| Predictions | `c2a10d28` |
| Diagnostic implementation | `46c41ff5` |
| Diagnostic engine SHA-256 | `0610ce87ca7481d2cb44028f35f946f2ad30594366787e3ba8f0415b1462cefd` |
| Machine report | `profiling-artifacts/n16d-prep-epoch/final-report.json` |
| Raw runs | `profiling-artifacts/n16d-prep-epoch/arms/compact/` |
| Preserved binary | `profiling-artifacts/n16d-prep-epoch/binaries/diag/` |
