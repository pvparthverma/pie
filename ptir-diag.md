# PTIR diagnostic status

Date: 2026-07-18  
Ground truth: north-star autonomous closeout

## Current production baseline

| item | value |
|---|---:|
| runahead depth | 2 |
| Tokio workers on reference host | 32 (host-derived) |
| prewarm width | 64 |
| fresh whole | 27,619 tok/s |
| fresh steady | 39,270 tok/s |
| vLLM anchor | 33,273 tok/s |
| gate-1 trigger | 35.5k whole |
| gate-1 target | approximately 36.6k whole |

Final production engine:
`aa7ad124fa1ddd6fc5bd82fbb36fc08d6ee0b5f1f286a3b89e09425d862fe215`.
Both c1 shapes produce `66fdcecbbed100f1`.

## Solved diagnoses

| line | status | evidence |
|---|---|---|
| P1 raggedness owner | solved | depth2 is the dose-response winner |
| Composer ramp capacity | refuted | queued-ready prefills median zero |
| Ramp supply direction | solved | first-fire supply reproduces start spread |
| Prewarm nominal width as sole owner | refuted | service inflates before average width saturation |
| Upstream receipt serialization | confirmed | multiplexing cut receipt span 144.2 to 1.6 ms |
| Join-period absorption premise | refuted | 4.5-11.2 us/join |
| N6 | cancelled | operator ruling |

## Open ramp line

The binding design point is now narrower:

> multiplex before `process::spawn`, then pace process-task creation before the
> Tokio wake burst.

A2 pacing inside `Process::run` capped concurrency and improved steady density,
but sat downstream of the receipt-to-task envelope. A3 multiplexing removed
that envelope, but simultaneous task creation raised missing to 18.46/wave and
triggered the stop rule. Combining those mechanisms requires a new design and
operator approval.

N10 did not refine the actor owner. Its Session/task/linker observer failed
the perturbation gate after three implementations (final pair: whole +1.52%,
steady -3.00%), so H1/H2/H3 remain unmeasured. Eight-connection sharding and
a six-thread birth runtime each triggered the missing stop rule at n=1.
The fresh workers16/prewarm64 control was itself unstable (26,725 whole /
38,670 steady median; 246.0-298.9 ms ready span; one run at 31.79
missing/wave), so no counterfactual verdict was promoted.

The operator-requested `PIE_LINKER_PREINSTANTIATE=1` follow-up was also not a
win: paired-median ready span -5.53%, whole -0.58%, steady -2.12%, while
prewarm-to-instantiated fleet spread worsened by 11.817 ms. The full
per-instance linker remains constructed before the cache lookup.

A subsequent true prelinked fast path moved the cache lookup before
per-launch `WasmLinker` construction. Its first pair was promising (+7.87%
whole, +12.29% steady, -37.790 ms prewarm-to-instantiated spread, -8.816 ms
receipt-to-task spread), but the off control hit 28.91 missing/wave and
triggered the stop rule. It remains an experiment pending a stable n=3 rerun.

## Open steady lines

- N3 is reopened. The fixed-path token payload is device-carried, but
  device-only channel sequence truth still roundtrips through pinned host
  words, and host-output D2H sits before the global event awaited by successor
  waves. B2 should split device commit from host publication without adding a
  duplicate token carrier.
- Scheduler cost remains unknown. C1's aggregate timers/procfs observer changed
  steady by -8.75% and is void.
- WavePlan unification is designed on correctness grounds only.

## Parked

- E4 system/runtime latency tail
- exact A1 per-lane classifier
- FIFO retirement HOL
- prep parallelism
- 20.4 ms drain residual, except after a future landed ramp change
- public-claim benchmark variants

## Gate status

Gate-1 was not attempted. No valid n=3 battery reached the 35.5k trigger, so no
fresh vLLM anchor was run.
