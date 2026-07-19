# N16b wake-jitter causality — void / stopped

Date: 2026-07-19

## Verdict

**VOID — no cadence-model verdict.** The J=3000 arm changed the first-output
SHA from `66fdcecbbed100f1` to `0839ba59cffdd058`. Per the preregistered token
gate, the round stopped immediately; remaining repetitions and A controls were
not run.

The diagnostic knob was deleted in commit `243b1293`.

## Dormancy

| Arm | Whole tok/s | B4 matrix median | Delta | Gate |
|---|---:|---:|---:|---|
| Instrumented J=0 | 27,257.87 | 27,347.92 | -0.33% | **PASS** (<=1.5%) |

J=0 produced the expected output SHA.

## Partial curve

These are single, incomplete arms. They are reported but cannot receive the
preregistered CONFIRMED/PARTIAL/REFUTED labels.

| Arm | Whole tok/s | N5 steady | Missing/wave | Deferred/wave | Demotions | First-full | Output SHA |
|---|---:|---:|---:|---:|---:|---:|---|
| J=0 dormancy | 27,257.87 | 33,897.65 | 21.808 | 6.548 | 318 | 190.563 ms | `66fdcecbbed100f1` |
| J=0 r1 | 27,015.42 | 32,489.33 | 28.149 | 13.149 | 215 | 191.662 ms | `66fdcecbbed100f1` |
| J=500 r1 | 27,652.87 | 37,258.12 | 9.278 | 1.444 | 146 | 189.418 ms | `66fdcecbbed100f1` |
| J=1500 r1 | 28,694.84 | 36,126.89 | 15.043 | 5.214 | 83 | 188.824 ms | `66fdcecbbed100f1` |
| J=3000 r1 | 27,080.69 | 32,555.42 | 32.671 | 12.132 | 307 | 191.384 ms | **`0839ba59cffdd058`** |

Relative to J=0 r1:

- J=500: steady +14.68%, missing -67.04%.
- J=1500: steady +11.20%, missing -46.56%.
- J=3000: steady +0.20%, missing +16.06%, but token-divergent.

J=500 is suggestive of the cadence model, but it is one run, the n=2 matrix
was not completed, and the round is void. No performance claim is accepted.

## Instrument

`PIE_DIAG_WAKE_JITTER_US` was read once. J>0 delayed each pending channel wake
with deterministic SplitMix-derived `tokio::time::sleep` in `[0,J)`, seeded by
process/pipeline UUID and per-process wake step. J=0 performed no sleep and did
not advance the step counter.

The divergence at J=3000 means the instrument did not satisfy the required
token-preservation premise. No mechanism is inferred from the divergent run.

## Provenance and artifacts

| Item | Value |
|---|---|
| Predictions commit | `7a5d993d` |
| Instrument commit | `3828ab5b` |
| Instrument deletion | `243b1293` |
| Baseline engine | `8db6b8ebbf566369626374665c6b87f46eba770a0768b582c152ee3aeac31ae3` |
| Instrumented engine | `2cabd7536406592c50c3f77de356d192f85ff92ec7c853677581d4e4b0490071` |
| Guest3 WASM | `f5a7f4f6ee657eb7c7df2e26d3a2c4eae5a6c6a9feebd630684dee2fc4231732` |
| Machine report | `profiling-artifacts/n16b-wake-jitter/final-report.json` |
| Partial arms | `profiling-artifacts/n16b-wake-jitter/arms/compact/` |
