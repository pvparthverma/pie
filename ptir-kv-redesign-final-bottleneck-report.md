# Reviewed-final remaining bottleneck

Date: 2026-07-19

## Verdict

**Ramp is the dominant remaining whole-throughput cost. Recurring
laggard/demotion is gone.**

Instrumentation perturbation was +0.26%, accepted. The n=3 medians are:

| Metric | Median |
|---|---:|
| Whole | 34,057.76 tok/s |
| Client N5 steady | 40,483.08 tok/s |
| Whole edge penalty | 6,425.33 tok/s |
| Engine first-full | 146.24ms |
| N5 missing/wave | 0.000 |
| N5 deferred/wave | 0.000 |
| Demotions | 0 |

## Ramp / steady / drain conservation

| Window | Duration | Token deficit at N5 lane rate | Whole-rate penalty |
|---|---:|---:|---:|
| Ramp | 134.40ms | 5,110 tokens | **5,311 tok/s** |
| Steady | 788.85ms | -83 tokens | -86 tok/s |
| Drain | 38.87ms | 1,155 tokens | **1,200 tok/s** |

Ramp accounts for 82.7% of the 6,425 tok/s whole-versus-steady edge loss.
Drain accounts for 18.7%; the tiny negative steady residual is ordinary window
placement/noise.

Ramp is not a laggard storm:

- 10 median ramp waves;
- mean batch 35;
- mean missing 0;
- mean deferred 217.7.

The work exists but is composer/order/cohort-deferred while the fleet fills.
That is a ramp assembly problem, not late preparation and not demotion.

## Residual missing signal

Each run has exactly one narrow transient after client occupancy first reaches
256:

- batch size 2--6;
- missing 250--254;
- about 14ms after the full-width occupancy point;
- zero demotions;
- outside N5 steady.

This is a prefill-to-decode handoff transient. It is not a recurring steady
laggard mechanism.

## Steady-state ceiling

N5 waves are exactly width 256 with a median period of 6.281ms. The remaining
steady ceiling is wave period, not density:

| Steady full-wave component | Median |
|---|---:|
| Scheduler batch build | 31us |
| Driver submit | 1,573us |
| CUDA host total | 1,523us |
| Settlement enqueue | 667us |
| Settlement preparation | 385us |
| Epilogue | 280us |
| Native in-flight | 8,930us |
| Retire/settle | 387us |

Native work overlaps at K=2, so these components do not add directly to the
6.281ms period. The largest remaining host slice is still CUDA submission,
especially settlement preparation and epilogue construction.

## Priority

1. For **whole throughput**, attack ramp assembly / first-full.
2. For **steady throughput**, reduce the 1.52ms host submit path, especially
   settlement preparation and epilogue work.
3. Do not spend more work on demotion/laggard handling for c0/256; its measured
   N5 contribution is zero.

Machine report:
`profiling-artifacts/kv-redesign-final-bottleneck/final-report.json`.
