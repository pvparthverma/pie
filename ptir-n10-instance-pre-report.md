# N10 follow-up — `PIE_LINKER_PREINSTANTIATE`

Date: 2026-07-18  
Status: **complete; regression/inconclusive; no production change**

## Result

The flag is not a win on the production c0/256 shape. Across three paired
off/on repetitions, the paired median changes were:

| Metric | Paired median change |
|---|---:|
| Whole throughput | **-0.58%** |
| Steady throughput | **-2.12%** |
| First-ready span | **-5.53%** |

Ready span improved in two pairs and regressed in one
(-5.53% / +6.39% / -10.95%). The result misses the preregistered meaningful
threshold (ready span at least -10% with steady no worse than -1%); steady
instead regressed 2.12%.

## Arms and battery

| Arm median | Whole | Steady | Ready span | Missing/wave | Deferred/wave | Depth-capped | Demotions |
|---|---:|---:|---:|---:|---:|---:|---:|
| InstancePre off | 28,014 | 39,828 | 271.773 ms | 0.12 | 0.58 | 0 | 462 |
| InstancePre on | 26,693 | 38,342 | 243.214 ms | 0.00 | 1.51 | 0 | 495 |

The ratio of arm medians is not used as the paired verdict because different
repetitions supplied the medians. Per-pair whole changes were +0.45% / -7.25%
/ -0.58%; steady changes were -2.12% / -3.73% / +0.96%. No run crossed the
15.49 missing/wave stop threshold, and every run retained first-output SHA
`66fdcecbbed100f1`.

## Stage effect

The cache did not remove the binding median work:

| Stage metric | Paired median on-minus-off |
|---|---:|
| prewarm-admitted→instantiated spread added | **+11.817 ms** |
| per-lane prewarm→instantiated service p50 | **+2.259 ms** |
| service p90 | -10.484 ms |
| service p99 | -58.324 ms |

The flag compressed the service tail but increased median service and the
stage's fleet spread. That is consistent with the code confound: each launch
still creates and populates a full `WasmLinker`, registers WASI and Pie host
bindings, resolves ProgramService lookups, and only then reaches the
`InstancePre` cache lookup. The arm therefore cannot be interpreted as
isolating Wasm instantiation work.

## Provenance and disposition

- Predictions: `profiling-artifacts/n10-instance-pre/predictions.json`,
  committed at `e8fec125` before arms.
- Source/build: restored production source, embedded engine
  `aa7ad124fa1ddd6fc5bd82fbb36fc08d6ee0b5f1f286a3b89e09425d862fe215`.
- Machine report:
  `profiling-artifacts/n10-instance-pre/final-report.json`.
- The flag remained default-off. No code, constant, or production-default
  change was made.
