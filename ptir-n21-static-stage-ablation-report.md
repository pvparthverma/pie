# N21 homogeneous PTIR stage-grouping ablation

Date: 2026-07-19

## Verdict

**REFUTED.** Forcing every stage lane into one homogeneous execution group
reduced full-width driver-submit p50 by only **3.06%**, while steady throughput
fell **8.90%** and missing/deferred work returned.

| Metric | Default | Fast group |
|---|---:|---:|
| Whole tok/s | 28,351.96 | 26,422.74 |
| N5 steady | 37,650.62 | 34,298.44 |
| Missing/wave | 0.000 | **16.493** |
| Deferred/wave | 0.029 | **11.853** |
| Mean width | 255.97 | 226.85 |
| Full-width driver submit p50 | 1,729 us | 1,676 us |
| Full-width native in-flight p50 | 11,606.5 us | 11,545 us |
| Request-0 output | canonical | canonical |

The GPU forward timing remains close (-0.53%), but host grouping semantics
change the scheduler/channel phase enough to destroy wave density.

## Interpretation

`GroupedStageAccumulator` is not merely redundant signature validation. It
also rejects lanes that cannot safely share one generated launch because of
channel-slot aliasing and ordering topology. The diagnostic bypass saved only
53 us of the 157 us measured grouping slice; downstream phase damage cost far
more.

A valid static-plan cache must retain the exact grouping partition and be keyed
by the current lane binding/alias topology. Caching only the program signature
is unsound.

## Provenance

| Item | Value |
|---|---|
| Predictions | `44404aab` |
| Implementation | `0e64a94b` |
| Diagnostic engine | `68686b19d381a9df195226a6992023d5c9a4256ad488a438f76febc49283cfb3` |
| Machine report | `profiling-artifacts/n21-static-stage-ablation/final-report.json` |
