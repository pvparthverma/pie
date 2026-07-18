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
| Scheduler cap owner | solved | cap2 improves wave density, but guest producer depth remains open |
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

N11 changes the depth interpretation. The historical 29,781 factorial was
effectively guest3/cap2. On the same current cap2 engine, guest3 versus guest2
improved whole 8.25%, steady 4.24%, and missing 20.35→0, while making device
first-full 19.5% longer. The current matched guest2/cap2 tree therefore
removed a queued-credit reservoir and caused material steady/tree drift.

N11 also acquitted full fire timing as the source of the ramp envelope:
device E_A/E_B=0.947, above the 0.85 acquittal threshold. Full timing still
moved whole -3.1%, but the proposed stderr convoy was absent: A/B/C workers
all slept primarily in `futex_do_wait`, and B used a regular file rather than
a pipe.

ProgramService tail releases clustered (76.9% of p90+ lanes in ≤1 ms groups),
confirming it as a fleet-step amplifier. Receipt/task versus component-lookup
tails had Jaccard 0.041 and Spearman -0.274, showing distinct mechanisms.
The bounded outbox remains void but never exceeded depth179/1000; filesystem
contention is acquitted by zero filesystem wchans and ctx/store max 0.020 ms.

N11's privileged conditional off-CPU arm finally names the missing worker
state. Over a one-second ramp+early-steady capture, main workers spent 26.4%
of off-CPU time in blocking driver `SubmissionCompletion` crossbeam receives
and 17.2% waiting on the `KvStore` mutex; true idle park was 46.9%.
Fire-timing stderr locks were only 0.004%. These are now the leading
shared-poll-delay candidates, but their exact ramp-only shares remain
conditional because the BCC capture was not limited to 0–300 ms.

N12 attempted to ratify guest3/cap2 as the new anchor. Clean-engine n=3
produced 27,098 whole / 39,579 steady, device first-full 283.4 ms, missing
0.55/wave, and 367 demotions. Whole was -1.883% from the 27,618 N11 point,
outside the ±1.5% G0 range by 0.383 percentage points. N12 stopped before
worker-captivity phases; guest3/cap2 remains provisional rather than ratified.

The operator overrode G0 and completed N12. Exact dual-window BCC estimates
ramp RPC/KV captive fraction at 62.6%/7.03% (69.6% combined, H-CAP MAJOR),
but both ramp captures failed G2 and magnitudes are conditional. The accepted
5 ms timeline passed G3 in both runs and places 80.9% of captive worker-time
before device first-full, confirming ramp concentration. Steady RPC fraction
is only 0.25× ramp, while steady KV mutex fraction rises to 21.0%.
Optimized stacks do not retain caller frames above recv/Mutex::lock, so
bind/copy/close and host/preemption/reclaim rankings remain unresolved.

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
