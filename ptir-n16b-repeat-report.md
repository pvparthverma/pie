# N16b wake-jitter repeats — operator-overridden completion

Date: 2026-07-19

## Verdict

**PARTIAL, conditional on non-identical output.** After the preregistered stop
at J500-r2, the operator accepted token divergence and authorized completing
the remaining curve. J1500 raised median N5 steady by **4.69%** and reduced
missing/wave by **18.84%** versus J0. This is between the preregistered
confirmation and refutation thresholds.

It is not same-operation causal evidence: J500 diverged in 1/3 runs and J1500
diverged in 2/3 runs.

## Curve

| Run | Whole tok/s | N5 steady | Missing/wave | Deferred/wave | Demotions | First-full | Output SHA |
|---|---:|---:|---:|---:|---:|---:|---|
| J0-r1 | 27,015.42 | 32,489.33 | 28.149 | 13.149 | 215 | 191.662 ms | `66fdcecbbed100f1` |
| J0-r2 | 26,727.14 | 34,667.06 | 18.534 | 2.658 | 455 | 193.248 ms | `66fdcecbbed100f1` |
| J0-r3 | 27,615.04 | 34,708.42 | 17.817 | 5.366 | 186 | 192.591 ms | `66fdcecbbed100f1` |
| J500-r1 | 27,652.87 | 37,258.12 | 9.278 | 1.444 | 146 | 189.418 ms | `66fdcecbbed100f1` |
| J500-r2 | 26,722.97 | 31,811.41 | 45.000 | 10.436 | 154 | 189.067 ms | **`1f2094dd9085b409`** |
| J500-r3 | 26,873.96 | 35,341.37 | 22.303 | 6.895 | 155 | 189.146 ms | `66fdcecbbed100f1` |
| J1500-r1 | 28,694.84 | 36,126.89 | 15.043 | 5.214 | 83 | 188.824 ms | `66fdcecbbed100f1` |
| J1500-r2 | 28,646.15 | 37,449.02 | 10.343 | 0.871 | 113 | 191.656 ms | **`d6e893a661ef8df8`** |
| J1500-r3 | 28,462.62 | 36,292.71 | 15.357 | 1.886 | 143 | 190.445 ms | **`5cfa39a9a41e6582`** |
| A-r1 | 29,062.56 | 41,742.84 | 0.000 | 1.595 | 254 | 319.188 ms | `66fdcecbbed100f1` |
| A-r2 | 28,761.98 | 40,736.19 | 0.041 | 1.658 | 261 | 275.551 ms | `66fdcecbbed100f1` |

## Medians

| Arm | n | Whole tok/s | N5 steady | Missing/wave | Deferred/wave | Steady vs J0 | Missing vs J0 |
|---|---:|---:|---:|---:|---:|---:|---:|
| J0 | 3 | 27,015.42 | 34,667.06 | 18.534 | 5.366 | — | — |
| J500 | 3 | 26,873.96 | 35,341.37 | 22.303 | 6.895 | +1.95% | +20.33% |
| J1500 | 3 | 28,646.15 | 36,292.71 | 15.043 | 1.886 | **+4.69%** | **−18.84%** |
| A | 2 | 28,912.27 | 41,239.52 | 0.021 | 1.626 | — | — |

Best-J whole is 0.92% below A, while best-J steady remains 12.00% below A.

The completed medians reject both extreme readings: J1500 exceeds the 3%
refutation ceiling, but it neither reaches +8% steady nor halves missing/wave.
The cadence model therefore receives only conditional partial support.

The source knob remains deleted. Production B4 binary and guest2 were restored.

## Provenance and artifacts

| Item | Value |
|---|---|
| Original predictions | `7a5d993d` |
| Repeat predictions | `197c08af` |
| Operator override | `dcacc946` |
| Instrumented binary | `2cabd7536406592c50c3f77de356d192f85ff92ec7c853677581d4e4b0490071` |
| Machine report | `profiling-artifacts/n16b-wake-jitter/repeat-report.json` |
| Override record | `profiling-artifacts/n16b-wake-jitter/repeat-override.json` |
| Raw runs | `profiling-artifacts/n16b-wake-jitter/arms/compact/` |
