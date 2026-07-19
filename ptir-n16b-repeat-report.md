# N16b token-safe jitter repeats — void / stopped

Date: 2026-07-19

## Verdict

**VOID — stopped on J500-r2.** The second J=500 run changed first-output SHA
from `66fdcecbbed100f1` to `1f2094dd9085b409`.

The remaining six planned repetitions/controls were not started.

## Completed repeats

| Run | Whole tok/s | N5 steady | Missing/wave | Deferred/wave | Demotions | First-full | Output SHA |
|---|---:|---:|---:|---:|---:|---:|---|
| J0-r2 | 26,727.14 | 34,667.06 | 18.534 | 2.658 | 455 | 193.248 ms | `66fdcecbbed100f1` |
| J500-r2 | 26,722.97 | 31,811.41 | 45.000 | 10.436 | 154 | 189.067 ms | **`1f2094dd9085b409`** |

## Interpretation

The wake-delay instrument is not token-preserving even at J=500. Its earlier
J500-r1 result (+14.68% steady, -67.04% missing) cannot establish cadence
causality because the same arm changes observable model output on repetition.

No safe jitter width above zero has been demonstrated:

- J500 diverged on repetition 2.
- J3000 diverged on repetition 1.
- J1500 has only one token-matching run and was not repeated after the stop.

The source knob remains deleted. Production B4 binary and guest2 were restored.

## Provenance and artifacts

| Item | Value |
|---|---|
| Repeat predictions | `197c08af` |
| Instrumented binary | `2cabd7536406592c50c3f77de356d192f85ff92ec7c853677581d4e4b0490071` |
| Repeat machine report | `profiling-artifacts/n16b-wake-jitter/repeat-report.json` |
| Raw partial runs | `profiling-artifacts/n16b-wake-jitter/arms/compact/` |
