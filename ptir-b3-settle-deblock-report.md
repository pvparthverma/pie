# B3 settle-path de-blocking bundle

Date: 2026-07-18

## Verdicts

| Prediction | Per-run values | Medians / comparison | Verdict |
|---|---|---|---|
| P1 whole | A: 29,601.62 / 28,571.50 / 28,221.65; C: 28,313.18 / 26,550.21 / 27,177.73 tok/s | A 28,571.50; C 27,177.73 (**-4.88%**) | **FAIL** |
| P2 N5 steady | A: 40,746.50 / 39,424.45 / 40,528.58; C: 34,516.62 / 33,894.70 / 35,266.03 tok/s | A 40,528.58; C 34,516.62 (**-14.83%**) | **FAIL** |
| P3 C first-full | 186.563 / 191.561 / 192.441 ms | 191.561 ms; reached <=220 ms in 3/3 | **PASS** |
| P4 battery | Missing A: 0.000 / 7.122 / 3.173; C: 15.797 / 21.108 / 15.521. Demotions A: 181 / 383 / 427; C: 120 / 134 / 157 | Missing 15.797 > 3.173 + 0.5; demotions 134 <= 1.5 x 383 | **FAIL** on missing; demotions pass |
| P5 D vs C | C whole: 28,313.18 / 26,550.21 / 27,177.73; D: 25,764.46 / 26,282.18 / 25,745.49 tok/s | D median is **-5.20%** vs C; D missing 32.895 vs C 15.797 | **NO recommendation** |
| P6 context | vLLM: 33,164.29 tok/s; C median: 27,177.73; D median: 25,764.46 | vLLM -0.33%, C -18.32%, D -22.57% vs 33,273 | Context only |

P1 and P2 trigger the preregistered stop rule. No tuning or second increment
was attempted.

## Battery

| Run | Whole tok/s | N5 steady tok/s | Missing/wave | Deferred/wave | Depth-capped/wave | Demotions | First-full ms |
|---|---:|---:|---:|---:|---:|---:|---:|
| A-r1 | 29,601.62 | 40,746.50 | 0.000 | 1.887 | 0.000 | 181 | 298.025 |
| A-r2 | 28,571.50 | 39,424.45 | 7.122 | 4.473 | 0.000 | 383 | 293.318 |
| A-r3 | 28,221.65 | 40,528.58 | 3.173 | 1.853 | 0.000 | 427 | 319.681 |
| **A median** | **28,571.50** | **40,528.58** | **3.173** | **1.887** | **0.000** | **383** | **298.025** |
| B-r1 | 26,557.28 | 32,742.74 | 18.292 | 11.667 | 0.000 | 254 | 191.484 |
| B-r2 | 26,741.66 | 32,631.39 | 26.838 | 9.757 | 0.000 | 332 | 187.079 |
| B-r3 | 27,256.17 | 35,014.30 | 10.271 | 4.971 | 0.000 | 121 | 193.596 |
| **B median** | **26,741.66** | **32,742.74** | **18.292** | **9.757** | **0.000** | **254** | **191.484** |
| C-r1 | 28,313.18 | 34,516.62 | 15.797 | 8.623 | 0.000 | 120 | 186.563 |
| C-r2 | 26,550.21 | 33,894.70 | 21.108 | 8.459 | 0.000 | 134 | 191.561 |
| C-r3 | 27,177.73 | 35,266.03 | 15.521 | 7.493 | 0.000 | 157 | 192.441 |
| **C median** | **27,177.73** | **34,516.62** | **15.797** | **8.459** | **0.000** | **134** | **191.561** |
| D-r1 | 25,764.46 | 32,211.47 | 34.370 | 19.296 | 0.000 | 157 | 196.262 |
| D-r2 | 26,282.18 | 31,900.27 | 31.974 | 17.416 | 0.000 | 124 | 206.833 |
| D-r3 | 25,745.49 | 31,040.65 | 32.895 | 11.487 | 0.000 | 472 | 205.860 |
| **D median** | **25,764.46** | **31,900.27** | **32.895** | **17.416** | **0.000** | **157** | **205.860** |

All twelve matrix runs completed 256/256, produced the expected output prefix,
and had zero scheduler cancellation rollbacks.

## Gates

The 1.5% / 3% delta protocol applies to the same-code sampler perturbation,
not to the intentional A/B/C/D behavior contrasts.

| Gate | Comparison | Delta | Status |
|---|---|---:|---|
| Bit identity | B3 256-shape prefix vs `66fdcecbbed100f1` | exact | **accepted** |
| Matrix integrity | 12/12 complete and output-identical | exact | **accepted** |
| B sampler | 28,485.48 vs B matrix median 26,741.66 tok/s | +6.52% | **void** |
| C sampler | 27,593.50 vs C matrix median 27,177.73 tok/s | +1.53% | **conditional** |

The small c0 smoke completed 8/8 with missing/wave 0, demotions 0, and zero
rollback firings. Teardown was not warning-free: B3 emitted 61
`close_channel: ... instance attachments` warnings. The identical smoke
reproduced 98 on preserved B2, and the original B2 smoke log already contains
92 despite its earlier report saying clean. This is flagged as pre-existing;
no teardown change was made.

## Sampler anatomy

The B and C sampler captures use the N12 `finish_task_switch` BCC lineage,
16 main Tokio workers, 5 ms buckets, and each run's matched compact N5 wave
series. Burst formation windows end at N5 waves with `missing >= 32`.

| Window | Arm / gate | on-CPU | idle-park | block_on-drain | KV-mutex-wait | other-block | Burst waves |
|---|---|---:|---:|---:|---:|---:|---:|
| N5 mean workers | B / void | 2.989 | 9.500 | **0.565** | 2.946 | 0.000 | 6 |
| N5 mean workers | C / conditional | 3.242 | 9.042 | **0.000** | 0.000 | 3.716 | 8 |
| Burst-window mean workers | B / void | 0.111 | 6.444 | **2.889** | 6.556 | 0.000 | 6 |
| Burst-window mean workers | C / conditional | 0.100 | 6.400 | **0.000** | 0.000 | 9.500 | 8 |

The named `block_on(drain_settled)` state is absent in C, both overall and in
burst windows. That structural result did not recover baseline throughput or
the missing-wave battery. B's magnitude is void under the perturbation gate;
C's is conditional. Trigger-file alignment was +9.86 ms for B and +7.20 ms for
C, with at most 5 ms additional BPF detection uncertainty.

## Implementation and verification

- Channel reads pop a settled FIFO entry only while holding a per-pipeline
  async finalizer permit, release the Wasmtime `Accessor` borrow, perform real
  awaits, then re-enter only for pass failure or device-geometry reclamation.
- Every FIFO drain path shares that permit, preserving pop-through-finalize
  order across concurrent Wasmtime host futures.
- `KvStoreExecutor` executes at most 32 jobs per mutex acquisition and sends a
  chunk's responses after unlock before taking the next chunk. The 64-job unit
  test observed a maximum chunk of exactly 32.
- Engine check and all 317 engine unit tests passed.

## Provenance

| Item | Value |
|---|---|
| Predictions commit | `fc00a62a` |
| B3 implementation commit | `10fa306b` |
| Baseline engine SHA-256 | `8db6b8ebbf566369626374665c6b87f46eba770a0768b582c152ee3aeac31ae3` |
| B2 engine SHA-256 | `c95e75d481a41d7502dbe10bcd81e78c2c9d9ca5ebaa748c7f4f9b1f845080dd` |
| B3 engine SHA-256 | `027ff6092df28cbcbe5fa0ded5acc60429b42a380c5fd45f170c70295faa5f02` |
| Guest3 WASM SHA-256 | `f5a7f4f6ee657eb7c7df2e26d3a2c4eae5a6c6a9feebd630684dee2fc4231732` |
| D resolved worker count | 32 (`available_parallelism().min(64)`) |
| vLLM | 0.22.0 |
| Shape | CUDA, Qwen3-0.6B, c0/256 + 2 warmup, 128 output tokens |
| Runtime | cap2, prewarm64; A/B/C workers16; D workers32 |

## Artifacts

- Machine report: `profiling-artifacts/b3-settle-deblock/final-report.json`
- Predictions: `profiling-artifacts/b3-settle-deblock/predictions.json`
- Compact matrix: `profiling-artifacts/b3-settle-deblock/arms/compact/`
- Sampler captures: `profiling-artifacts/b3-settle-deblock/arms/sampler/`
- Matched sampler overlays and N5 waves:
  `profiling-artifacts/b3-settle-deblock/derived/`
- Same-day vLLM: `profiling-artifacts/b3-settle-deblock/arms/vllm/vllm-r1.json`
- Smoke and bit-identity gate: `profiling-artifacts/b3-settle-deblock/smoke/`
- Preserved B3 binary:
  `profiling-artifacts/b3-settle-deblock/binaries/b3/`
