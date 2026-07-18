# PTIR decisions pending

## A0 host pin failed its fresh landing gates

The unattended order pre-authorized workers16/prewarm64 only if it reproduced
the factorial result. On the fresh depth-2 binary, paired n=3 medians were:

| arm | whole | steady | missing | deferred | demotions |
|---|---:|---:|---:|---:|---:|
| workers32/prewarm64 | 27,619 | 39,270 | 2.93 | 1.53 | 286 |
| workers16/prewarm64 | 26,780 | 37,329 | 10.30 | 5.95 | 468 |

Workers16 lost whole in 2/3 pairs and steady in 3/3. Both throughput
reproduction gates and the demotion gate failed; both c1 shapes remained
bitwise identical. The attempt is preserved on
`experiments/north-star-a0-pin`.

**Recommendation:** do not pin workers16 from the stale factorial result.
Retain the separately ratified depth-2 default, keep the existing
host-derived worker default, and size paced admission against the fresh
workers32/depth2 baseline. Operator confirmation is needed before revisiting
the host pin.

## A2 pacing point is downstream of the binding envelope

The preregistered 32-active, cohort-8/2.5 ms pacer was tested n=3 against the
64-permit baseline on one experiment binary.

| arm | whole | steady | ready span | missing | deferred | demotions |
|---|---:|---:|---:|---:|---:|---:|
| baseline | 27,271 | 37,402 | 237.7 ms | 11.97 | 6.50 | 332 |
| paced | 27,529 | 39,683 | 249.1 ms | 1.62 | 1.85 | 122 |

The pacer improved steady density and service tails, but whole gained only
0.95% median, with two of three paired losses. Prewarm-admission spread grew
24.4 ms and first-ready spread grew 11.4 ms: the coordinator sits after the
receipt-to-task release point that owns the envelope. First-output SHA also
changed and varied across runs on the 256 shape; the 128 shape changed too.

**Recommendation:** do not land or tune this pacer. Any next ramp design must
move pacing before process-task creation/receipt dispatch and separately prove
why request-order changes can preserve bit identity. That surgery is outside
the preregistered second-iteration condition, so it needs operator review.
The attempt is preserved on `experiments/north-star-a2-paced-birth`.

## A3 multiplexing finds the upstream lever but triggers the stop rule

One multiplexed message carrying 256 independent launch records reduced engine
receipt span from 144.2 to 1.6 ms, prewarm-admission span by 75.6 ms,
first-ready span by 44.2 ms, ramp by 29.5 ms, and drain by 77.9 ms. The
pre-engine diagnosis is therefore confirmed experimentally.

The simultaneous process-task wake moved the cost into steady scheduling in
the first pair: whole -2.95%, steady -8.37%, missing 18.46/wave, deferred
10.14/wave, demotions 500. Missing exceeded the preregistered 15.49 stop
threshold, so the track stopped before n=3. No gate-adjacent result is claimed.

**Recommendation:** the next ramp design must compose upstream transport
multiplexing with a release controller before `process::spawn`, not inside
`Process::run`. This combined design was not pre-authorized and needs operator
review. The prototype remains on
`experiments/north-star-a3-multiplexed-ingest`.

## B1 correction: token payload is device-side, but N3's dependency remains

The first B1 conclusion was too broad. `tok_in` payloads stay device-side on
eligible fixed-decode waves, but every device-only channel still publishes
head/tail through pinned host words. The successor's pull-validation reads
those host words. Host-readable `out` is also copied D2H before the global
`publications_done` event that every successor stream waits.

Beyond depth 2, callback -> guest take -> host submit is required to replenish
the standing window. On device-composition fallback, descriptor values
themselves are D2H-read and H2D-uploaded.

**Corrected recommendation:** reopen B2, targeting device-resident sequence
words plus a split device-commit/host-publication fence. Keep K=2 and do not
restore a duplicate token carrier or implicit chain. Full corrected delta:
`ptir-n3-delta.md`.

## C1 scheduler-cost observer is perturbation-void

The aggregate-only timer/counter plus four-snapshot procfs observer changed
whole by -2.23% and steady by -8.75% in its first flag-off/on pair, far beyond
the +/-0.5% gate. The observer ran 34,778 scan-pass timers and 8,877 preview/
decision timers over 200 waves; even aggregate atomics at that reevaluation
frequency changed scheduling behavior.

**Recommendation:** accept no scheduler-cost magnitude from this run. A future
observer must sample outside the process or use hardware tracing unavailable
on this host. Scheduler-core rework remains design-only. The failed observer is
preserved on `experiments/north-star-c1-scheduler-cost`.
