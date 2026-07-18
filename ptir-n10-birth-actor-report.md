# N10 birth-path actor attribution

Date: 2026-07-18  
Status: **partial only — actor observer void; E-A3/E-A4 stopped at n=1**

## Executive result

N10 produced no admissible H1/H2/H3 attribution. Three successively cheaper
actor observers all failed the required ±0.5% whole-and-steady perturbation
gate, so their Session, spawn-to-first-poll, and singleton-hop distributions
are not evidence and are not quoted here.

The existing accepted fire-timing ledger remained usable for the client-only
sharding and dedicated-runtime counterfactuals. Both hit the standing missing
stop rule on their first run (27.00 and 24.30 missing/wave, respectively,
against the 15.49 stop threshold), so neither was extended to n=3 and neither
receives a verdict.

The fresh workers16/prewarm64/depth2 control itself was unstable: median
26,725 whole / 38,670 steady tok/s, 268.416 ms first-ready span, with a 52.846
ms ready-span range and one run at 31.79 missing/wave. This does not reproduce
the 29.4–29.8k whole reference and prevents an endgame actor attribution on
this battery.

## Configuration and provenance

| Item | Value |
|---|---|
| Shape | Qwen3-0.6B, RTX 4090, 256 measured + 2 warmup, c0, 128 output tokens |
| Runtime | runahead depth 2, Tokio workers 16, prewarm 64 |
| Predictions commit | `80761283` |
| Diagnostic source | `afc9e108` |
| Embedded engine SHA-256 | `507949b06560c8cd9fcf69476b63129c1f13928d8ae0caf9fd921a9a0a7d7050` |
| First-output SHA | `66fdcecbbed100f1` in every retained run |
| Process actor task | skipped; stamping it requires changing generic `service.rs` |
| Tokio queue-depth metric | skipped; not zero-risk after the observer gate failed |

The source was tracked-clean before every retained arm. Every retained run used
the same embedded engine.

## Perturbation gate

Both arms retained the accepted `PIE_FIRE_TIMING` + `PIE_LEDGER_TIMING`
vantage. The only difference was `PIE_N10_ACTOR_TIMING`.

| Observer form | Whole delta | Steady delta | Gate |
|---|---:|---:|---|
| live Session row | -0.83% | -0.68% | FAIL |
| Session row deferred until after wall | -1.08% | +0.08% | FAIL |
| all actor rows batched until after wall | +1.52% | -3.00% | **FAIL** |

The final pair was 26,725 / 40,638 tok/s off and 27,132 / 39,419 on. Since
both whole and steady had to remain within ±0.5%, all E-A1/E-A2 numbers are
void. H1, H2, and H3 decision rules were not applied.

The benchmark installed the program on every client Session before warmup.
The final observer's setup check found `installed_before_launch=true` for all
256 measured launches, but this is only a setup assertion; no actor timing
from that observer is promoted.

## Fresh control re-baseline

| Run | Whole | Steady | Ready span | Missing/wave | Deferred/wave | Depth-capped/wave | Demotions |
|---|---:|---:|---:|---:|---:|---:|---:|
| r1 | 26,725 | 40,638 | 298.850 ms | 0.00 | 0.48 | 0 | 441 |
| r2 | 27,154 | 38,670 | 268.416 ms | 2.00 | 1.80 | 0 | 356 |
| r3 | 25,595 | 34,093 | 246.004 ms | **31.79** | 12.61 | 0 | 458 |
| **median** | **26,725** | **38,670** | **268.416 ms** | **2.00** | **1.80** | **0** | **441** |

Ready-span range was 52.846 ms. Run 3 independently crossed the standing
missing stop threshold. Relative to the stated references, median whole was
below 29.4k by 9.2%; steady was below 39.4k by 1.9%; ready span was 18.4 ms
above the top of the 230–250 ms reference band.

### Conserving control waterfall

Control r2 is the median-ready run and therefore the conserving headline.

| Stage | Spread added |
|---|---:|
| inherited client send | 2.578 ms |
| client send → engine receipt | 153.964 |
| receipt → process task start | 54.392 |
| task start → prewarm admitted | -0.001 |
| prewarm admitted → instantiated | 47.362 |
| instantiated → guest main | -0.002 |
| guest main → execution admitted | -0.014 |
| execution admitted → first prep complete | 10.126 |
| first prep complete → first ready | 0.011 |
| **first-ready span** | **268.416** |
| **residual** | **0.000** |

Stage ownership moved heavily between the three controls: launch→receipt was
14.218 / 153.964 / 11.593 ms, while task→prewarm was 160.246 / -0.001 /
201.055 ms. The stable statement remains the prior superstage attribution;
this round does not isolate a stable actor line.

## E-A1 / E-A2 actor ledgers

| Requested quantity | Status |
|---|---|
| Session mailbox wait and handle occupancy p50/p90/p99 | VOID — perturbation gate |
| parse / spawn / respond split and sum(handle occupancy) | VOID — perturbation gate |
| `Process::run` spawn→first-poll distribution | VOID — perturbation gate |
| Linker-task spawn→first-poll distribution | VOID — perturbation gate |
| delay versus launch-index series | artifacts retained, not admissible |
| Process actor task | skipped; would touch generic service framework |

## E-A3 / E-A4 counterfactuals

These are stop-rule observations, not promoted A/B results.

| Arm | n | Whole | Steady | Ready span | Missing/wave | Deferred/wave | Depth-capped | Demotions |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| control | 3 | 26,725 | 38,670 | 268.416 ms | 2.00 | 1.80 | 0 | 441 |
| 8 connections | **1 stop** | 26,014 | 34,253 | 238.581 ms | **27.00** | 13.27 | 0 | 619 |
| birth runtime, 6 threads | **1 stop** | 26,295 | 36,586 | 250.041 ms | **24.30** | 6.40 | 0 | 726 |

### Full waterfall conservation

| Stage | Control r2 | 8 connections n=1 | Birth RT n=1 |
|---|---:|---:|---:|
| inherited client send | 2.578 | 6.303 | 7.643 |
| client send → receipt | 153.964 | 78.571 | -0.071 |
| receipt → task start | 54.392 | 13.102 | 9.594 |
| task start → prewarm admitted | -0.001 | 90.245 | 140.475 |
| prewarm admitted → instantiated | 47.362 | 22.456 | 74.089 |
| instantiated → guest main | -0.002 | 0.003 | 0.000 |
| guest main → execution admitted | -0.014 | -0.007 | -0.019 |
| admitted → first prep complete | 10.126 | 27.586 | 18.051 |
| prep complete → first ready | 0.011 | 0.322 | 0.279 |
| **first-ready span** | **268.416** | **238.581** | **250.041** |
| **residual** | **0.000** | **0.000** | **0.000** |

The sharded n=1 arm compressed launch→receipt only 1.96×, below the predicted
4×, and reduced ready span by 29.835 ms. Its upstream reduction reappeared
principally as +90.246 ms in task→prewarm and +17.460 ms in admitted→prep.
Because missing rose to 27.00/wave, this is not an H1 verdict.

The birth-runtime n=1 arm reduced ready span by 6.85%, which would be below the
10% refutation boundary only after a valid n=3 result. It moved 140.476 ms into
task→prewarm and added 26.727 ms to prewarm→instantiated, explicitly showing
interaction with the unchanged 64-slot semaphore. Missing rose to 24.30/wave
and steady fell 5.39%, so the arm stopped and the contention verdict is
withheld.

## Strict verdicts

| Charge | Verdict |
|---|---|
| H1 — Session actor owns launch→receipt | **VOID / no verdict** |
| H2 — receipt→task-start is pure Tokio queueing | **VOID / no verdict** |
| H3 — singleton hops are negligible | **VOID / no verdict** |
| E-A3 — 8-way sharding attribution | **STOPPED at n=1; no verdict** |
| E-A4 — birth/main-runtime contention | **STOPPED at n=1; no verdict** |

## Recorded code notes

- `linker.rs` still constructs the full per-instance `WasmLinker` before an
  `InstancePre` hit can help, and `PIE_LINKER_PREINSTANTIATE` defaults off.
  No flag-flip arm was run.
- `ProgramService::Install` runs inline in its singleton mailbox and can block
  component/manifest lookups. Installation completed before the timed window
  in this harness.
- No remedy, constant change, pool-width change, or production optimization
  was attempted.

Machine report: `profiling-artifacts/n10/final-report.json`. Per-run waterfall
and queue-growth CSVs are under `profiling-artifacts/n10/derived/`.

## Operator-requested InstancePre follow-up

The later explicit flag arm superseded this round's original do-not-run note
for that experiment only. `PIE_LINKER_PREINSTANTIATE=1` improved first-ready
span by a paired median 5.53%, but steady regressed 2.12% and whole regressed
0.58%. Prewarm→instantiated fleet spread worsened by 11.817 ms. Verdict:
regression/inconclusive, no production change. Full report:
`ptir-n10-instance-pre-report.md`.
