# N16b wake-jitter repeats — operator-overridden completion

Date: 2026-07-19

## Verdict

**PARTIAL, conditional on non-identical output.** After the preregistered stop
at J500-r2, the operator accepted token divergence and authorized extending
every arm to n=10. J1500 raised median N5 steady by **4.00%** and reduced
missing/wave by **11.33%** versus J0. This is between the preregistered
confirmation and refutation thresholds.

It is not same-operation causal evidence: J500 diverged in 5/10 runs and J1500
diverged in 5/10 runs.

## Ten-run distributions

| Arm | Metric | Median | Mean | Sample SD | IQR |
|---|---|---:|---:|---:|---:|
| J0 | Whole tok/s | 27,575.63 | 27,422.92 | 582.11 | 27,019.56–27,793.11 |
| J0 | N5 steady | 34,818.42 | 34,641.74 | 1,462.27 | 34,522.93–35,112.79 |
| J0 | Missing/wave | 17.142 | 17.245 | 8.738 | 12.648–18.355 |
| J500 | Whole tok/s | 27,391.04 | 27,564.40 | 742.13 | 27,109.62–27,897.23 |
| J500 | N5 steady | 35,836.18 | 35,347.70 | 1,781.22 | 34,238.23–36,729.84 |
| J500 | Missing/wave | 20.587 | 21.019 | 10.908 | 14.742–23.784 |
| J1500 | Whole tok/s | 27,786.56 | 27,718.11 | 789.57 | 27,294.87–28,347.23 |
| J1500 | N5 steady | 36,209.80 | 35,907.32 | 1,232.43 | 35,364.33–36,836.89 |
| J1500 | Missing/wave | 15.200 | 14.921 | 7.360 | 9.927–18.628 |
| A | Whole tok/s | 28,768.18 | 28,575.46 | 831.56 | 28,362.25–29,177.80 |
| A | N5 steady | 40,819.90 | 40,258.39 | 1,907.60 | 40,283.30–41,213.22 |
| A | Missing/wave | 0.021 | 4.048 | 8.346 | 0.000–1.339 |

## Median curve

| Arm | n | Whole tok/s | N5 steady | Missing/wave | Deferred/wave | Steady vs J0 | Missing vs J0 |
|---|---:|---:|---:|---:|---:|---:|---:|
| J0 | 10 | 27,575.63 | 34,818.42 | 17.142 | 5.873 | — | — |
| J500 | 10 | 27,391.04 | 35,836.18 | 20.587 | 5.596 | +2.92% | +20.10% |
| J1500 | 10 | 27,786.56 | 36,209.80 | 15.200 | 2.348 | **+4.00%** | **−11.33%** |
| A | 10 | 28,768.18 | 40,819.90 | 0.021 | 1.402 | — | — |

Best-J whole is 3.41% below A, while best-J steady remains 11.29% below A.

The completed medians reject both extreme readings: J1500 exceeds the 3%
refutation ceiling, but it neither reaches +8% steady nor halves missing/wave.
The cadence model therefore receives only conditional partial support. A
100,000-resample bootstrap places J1500's median steady uplift at
**+0.48% to +7.27% (95%)**. Its missing/wave interval crosses zero
(−48.23% to +41.78%), so the missing reduction is not established.

## Output identity

| Arm | Baseline SHA | Divergent runs | Divergent SHA distribution |
|---|---:|---:|---|
| J0 | 10/10 | 0/10 | — |
| J500 | 5/10 | 5/10 | `1f2094dd...` ×3, `e7696b18...` ×1, `4cf90632...` ×1 |
| J1500 | 5/10 | 5/10 | five distinct divergent SHAs |
| A | 10/10 | 0/10 | — |

The source knob remains deleted. Production B4 binary and guest2 were restored.

## Provenance and artifacts

| Item | Value |
|---|---|
| Original predictions | `7a5d993d` |
| Repeat predictions | `197c08af` |
| Operator override | `dcacc946` |
| n=10 predictions | `61258e60` |
| Instrumented binary | `2cabd7536406592c50c3f77de356d192f85ff92ec7c853677581d4e4b0490071` |
| Machine report | `profiling-artifacts/n16b-wake-jitter/repeat-report.json` |
| Override record | `profiling-artifacts/n16b-wake-jitter/repeat-override.json` |
| Raw runs | `profiling-artifacts/n16b-wake-jitter/arms/compact/` |
