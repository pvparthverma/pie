# N10 experiment — prelinked `InstancePre` cache hit

Date: 2026-07-18  
Status: **stopped at n=1; promising but not promotable**

## Change tested

For flag-enabled, no-dependency, no-Python programs, the warm
`(ProgramName, generation)` cache is now consulted before constructing a
per-launch `WasmLinker`. Cache hits instantiate the shared `InstancePre`
directly with the per-process `Store`; cold misses and all dependency/Python
programs retain the original path.

This is the operator-approved correction to the prior dead-work confound.
`InstancePolicy` is engine-global at Linker spawn and therefore does not enter
the key. `OutputMode` and per-process state remain in `ProcessCtx`/`Store`.

## Stop result

The first off/on pair produced a strong candidate result, but the off control
crossed the preregistered missing threshold:

| Metric | Off | Prelinked on | Change |
|---|---:|---:|---:|
| Whole tok/s | 25,770 | 27,798 | **+7.87%** |
| Steady tok/s | 35,240 | 39,572 | **+12.29%** |
| First-ready span | 280.028 ms | 272.360 ms | **-2.74%** |
| Missing/wave | **28.91** | 0.00 | -28.91 |
| Deferred/wave | 8.33 | 0.39 | -7.94 |
| Depth-capped/wave | 0 | 0 | 0 |
| Demotions | 495 | 389 | -106 |

The control exceeded the 15.49 missing/wave stop threshold, so the experiment
stopped at n=1. No n=3 effect or production claim is accepted.

## Mechanism lines

| Line | On-minus-off |
|---|---:|
| receipt→task-start spread added | **-8.816 ms** |
| prewarm→instantiated spread added | **-37.790 ms** |
| prewarm→instantiated service p50 | +13.978 ms |
| service p90 | -21.061 ms |
| service p99 | -80.249 ms |
| `process_link_work` p50 | +3.054 ms |
| `process_link_work` p90 | -27.646 ms |
| `process_link_work` p99 | -80.449 ms |

The fleet spread and long service tail moved in the predicted direction,
including an 8.816 ms reduction in the adjacent scheduler line. However, the
preregistered direct mechanism check (`link_work` p50 improves by at least
2 ms) failed; p50 worsened while p90/p99 compressed sharply. Combined with the
pathological control, the +7.87%/+12.29% throughput pair cannot be separated
from run variance.

## Disposition

- Predictions/design were committed before implementation and arms:
  `b8f00048`, refined by the operator before arms at `3b319672`.
- Experimental engine:
  `efb91061859b2b458a498241f22ca3705b812c57717fc57844fdaf53a4504363`.
- First-output SHA remained `66fdcecbbed100f1`.
- Machine report:
  `profiling-artifacts/n10-prelinked-instance-pre/final-report.json`.
- The implementation is preserved on
  `experiments/n10-prelinked-instance-pre`; production keeps the flag-off
  original path until a stable n=3 rerun.
