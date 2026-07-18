# N12 — guest3/cap2 worker captivity

Date: 2026-07-18  
Status: complete under G0 override; no fixes

## Strict verdicts

| Question | Verdict | Status |
|---|---|---|
| G0 anchor ratified? | **NO** — 27,098 missed the ±1.5% range | failed, continued by operator |
| H-CAP | **MAJOR** — ramp RPC+KV captivity median 69.6% | **conditional**, G2 failed |
| RPC component | 62.6% of 16-worker ramp capacity | conditional |
| KV mutex component | 7.03% | conditional |
| Ramp concentrated? | **YES** — 80.9% of captive worker-time before first-full | **accepted**, G3 passed |
| Phase 1 call-site ranking | **UNRESOLVED** | stacks end at primitive |

## Provenance and fixed configuration

| Item | Value |
|---|---|
| Source before N12 | `4dd3b2d5` |
| Production behavior base | `dd87bef6` |
| Predictions | `4f0c1968` |
| G0 override | `c69ba3a5` |
| Timeline sampler | `e541b712` |
| Engine SHA-256 | `8db6b8ebbf566369626374665c6b87f46eba770a0768b582c152ee3aeac31ae3` |
| Guest3 SHA-256 | `f5a7f4f6ee657eb7c7df2e26d3a2c4eae5a6c6a9feebd630684dee2fc4231732` |
| Shape | CUDA, Qwen3-0.6B, c0/256 + 2 warmup, 128 output tokens |
| Runtime | cap2, workers16, prewarm64 |

Every run used compact `PIE_LEDGER_TIMING`; full fire timing was off.

## Phase 0 — re-baseline

| Run | Whole | N5 steady | First-full | Sustained-full | Missing/wave | Deferred/wave | Depth-capped | Demotions |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | 27,098 | 39,940 | 347.052 ms | 342.253 ms | 0.55 | 1.25 | 0 | 188 |
| 2 | 26,843 | 38,680 | 283.404 | 278.906 | 0.00 | 0.77 | 0 | 498 |
| 3 | 28,303 | 39,579 | 267.305 | 252.392 | 3.49 | 1.42 | 0 | 367 |
| **median** | **27,098** | **39,579** | **283.404** | **278.906** | **0.55** | **1.25** | **0** | **367** |

G0 range was 27,203.73–28,032.27 around the N11 point 27,618. The median
was -1.883%, missing by 105.9 tok/s. G0 therefore failed. The operator
explicitly authorized continuation; 27,098 is used only as a **provisional
comparison anchor**, not labeled ratified. Historical 29,781 remains
unreproducible.

## Phase 1 — existing one-second capture

N11 raw capture:
`profiling-artifacts/n11-fire-timing/offcpu-bcc-v3/offcpu.txt`.

| Category | Main-worker core-seconds | Caller ranking |
|---|---:|---|
| `SubmissionCompletion` / crossbeam receive | **3.153** | unresolved |
| `KvStore` mutex | **2.058** | unresolved |

The optimized user stacks preserve only:

```text
crossbeam_channel::...SubmissionCompletion...recv
std::sync::Mutex<KvStore>::lock
```

The caller above each primitive is `[unknown]`; bind versus
register_channels_bind versus copy_kv versus close/freeze cannot be split.
Likewise host KV calls versus preemption versus reclaim cannot be ranked.
The top raw stacks are retained verbatim in
`profiling-artifacts/n12-worker-captivity/final-report.json`.

## Phase 2 — matched ramp and steady off-CPU windows

BCC was attached to an idle external server before the client started. A
client `measured-start` trigger cleared the BPF maps, then captured exactly
350 ms:

- ramp: 0–350 ms;
- steady: 1000–1350 ms.

### G2 and battery

| Window/run | Whole | Control | Δ whole | G2 | Missing/wave | Demotions |
|---|---:|---:|---:|---|---:|---:|
| ramp 1 | 28,031 | 27,075 | +3.53% | conditional | 17.60 | 513 |
| ramp 2 | 27,757 | 27,075 | +2.52% | conditional | 16.23 | 485 |
| steady 1 | 27,436 | 27,209 | +0.84% | conditional | 18.02 | 372 |
| steady 2 | 27,304 | 27,209 | +0.35% | **accepted** | 21.72 | 556 |

G2 required |Δ whole| ≤0.5%. Both ramp captures failed, so ramp magnitudes
are conditional.

### Captive fractions

Denominator: `0.350 s × 16 workers = 5.6 worker-seconds`.

| Window/run | RPC receive | KV mutex | Combined | Gate |
|---|---:|---:|---:|---|
| ramp 1 | 56.82% | 7.96% | 64.78% | conditional |
| ramp 2 | 68.36% | 6.11% | 74.47% | conditional |
| **ramp median** | **62.59%** | **7.03%** | **69.62%** | **conditional** |
| steady 1 | 13.88% | 20.95% | 34.83% | conditional |
| steady 2 | 17.28% | 21.13% | 38.41% | **accepted** |
| **steady median** | **15.58%** | **21.04%** | **36.62%** | mixed |

The preregistered H-CAP MAJOR threshold was 15% combined ramp captivity.
Observed median is 69.6%, so:

> **H-CAP MAJOR — conditional on G2 failure.**

RPC waits are not predominantly steady-state: steady/ramp normalized RPC
fraction is 0.25×, far below the 2× rule. KV mutex captivity is the opposite:
steady median is approximately 3× ramp, but the ramp KV contribution is still
7.03% (MINOR by itself).

Raw artifacts:
`profiling-artifacts/n12-worker-captivity/phase2-external/`.

## Phase 3 — 5 ms captive-worker timeline

A privileged BCC sampler attached before client fire, recorded off-CPU
intervals with user+kernel stacks, and binned the exact first 500 ms. Matching
no-sampler controls are the two Phase 2 external controls.

### G3

| Run | Whole | Control | Δ whole | G3 | First-full |
|---|---:|---:|---:|---|---:|
| 1 | 27,101 | 27,075 | +0.095% | **accepted** | 274.328 ms |
| 2 | 27,331 | 27,209 | +0.448% | **accepted** | 284.165 ms |

Both pass the ±0.5% gate.

Average workers per 5 ms bucket:

| Run | on-CPU | idle park | RPC receive | KV mutex | other block |
|---|---:|---:|---:|---:|---:|
| 1 | 2.85 | 4.16 | 7.39 | 1.59 | 0.01 |
| 2 | 1.90 | 5.34 | 7.10 | 1.59 | 0.07 |

At individual buckets RPC and KV classifications each reached as high as
15–16 workers, showing fleet-wide synchronous captivity episodes.

### Coincidence rule

| Run | Captive 5 ms worker-slots | Before first-full | Fraction |
|---|---:|---:|---:|
| 1 | 898 | 704 | **78.40%** |
| 2 | 869 | 724 | **83.31%** |
| **median** | — | — | **80.86%** |

The acceptance rule was ≥60%.

> **Captivity is RAMP-CONCENTRATED — accepted.**

Timeline/device overlays:

- `profiling-artifacts/n12-worker-captivity/derived/timeline-r1.timeline-overlay.csv`
- `profiling-artifacts/n12-worker-captivity/derived/timeline-r2.timeline-overlay.csv`

Raw interval files:
`profiling-artifacts/n12-worker-captivity/phase3/`.

## Final interpretation

The accepted Phase 3 result confirms the structural part of H-CAP: most
synchronous worker captivity occurs before the first full device wave.
Phase 2 estimates its magnitude as major and identifies RPC receive as the
dominant ramp component, but that percentage remains conditional because BCC
changed whole throughput by 2.5–3.5%.

Caller-level ownership remains unresolved due optimized-stack symbol loss.
No fix, config change, or design proposal was made.

Machine report:
`profiling-artifacts/n12-worker-captivity/final-report.json`.
