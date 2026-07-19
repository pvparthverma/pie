# N20 CUDA driver submit ablation

Date: 2026-07-19

## Verdict

ABI/resource/program validation and per-wave allocation of the 4-byte PTIR
layer scalar are **not** the 1.76 ms driver-submit bottleneck.

The remaining synchronous cost is concentrated in:

- `Dispatch::begin`: per-lane snapshot/ticket/state construction;
- `Dispatch::finish`: epilogue and settlement/publication preparation.

## Phase-0 full-width decomposition

The lean-KV R2 full trace was accepted at -1.47% whole perturbation. It
contained 21 N5 full-width CUDA-submit records.

| Stage | p50 | p90 |
|---|---:|---:|
| Host total | 1,583 us | 1,771 us |
| `Dispatch::begin` | **625 us** | 690 us |
| └ Generated Prologue execution | **517 us** | — |
| Descriptor resolve | 44 us | 46 us |
| Geometry compose | 15 us | 16 us |
| Wire finalize | 21 us | 22 us |
| Plan | 2 us | 2 us |
| H2D prepare | 54 us | 61 us |
| Forward enqueue | 10 us | 11 us |
| Settlement enqueue | **704 us** | 809 us |
| └ Epilogue | 282 us | 295 us |
|   └ Epilogue grouping | **159 us** | — |
| └ Settlement lock | 0 us | 0 us |
| └ Settlement prep | **420 us** | 504 us |
| Unstamped teardown | ~114 us | — |

Validation/compose is not dominant. The unexplained begin mass is generated
Prologue execution, not allocation. Finish is split between epilogue grouping
and per-lane settlement preparation. These plus teardown account for almost
the entire host submit duration.

## Behavioral arms

The behavioral binary was built on sound B4 source. Throughput is context only;
matched N5 full-width `driver_submit_us` is primary.

| Arm | Disabled cumulatively | Driver-submit p50 | Whole | Steady | Output |
|---|---|---:|---:|---:|---|
| D0 | Nothing | 1,714 us | 27,862.52 | 33,416.66 | canonical |
| D1 | ABI, completion, resource, PTIR validation | 1,680 us | 27,721.63 | 36,912.97 | canonical |
| D2 | + per-wave device-layer malloc/free | 1,691 us | 27,400.25 | 34,854.46 | canonical |

Incremental driver-submit result:

- D1-D0: **-1.98%**
- D2-D1: **+0.65%**

Both are below the preregistered 3% relevance floor. D2 directly refutes the
hypothesis that the unexplained begin time is the 4-byte CUDA allocation.

## Remaining target

The 625 us begin path allocates and fills per-wave lane objects, commit
snapshots, ticket staging, pull staging, and event dependencies. The 704 us
finish path:

- assembles and launches the generated epilogue;
- constructs 256 commit-bump lanes;
- predicts host outputs;
- builds settlement lanes, publication/consumption updates, and copy vectors;
- enqueues callback fences and completion publication.

These are semantic state transitions, not validation overhead. A useful next
implementation must cache/reuse per-instance lane/settlement tables or move
their preparation off the synchronous launch path; simply disabling checks or
allocators cannot recover the prize.

The next GPU-preserving ablation is therefore static-plan caching inside
`execute_declared_phase`: cache homogeneous Prologue/Epilogue grouping and
bind-time `sample_output_channel_mask`, patching only per-wave pointers. After
that, persistent pinned/device control arenas can remove repeated ticket and
settlement-table uploads. More aggressive fixed-token/minimal-settlement arms
would be GPU/control-path contaminated.

## Provenance

| Item | Value |
|---|---|
| Predictions | `f22d8414` |
| Behavioral predictions | `845d34cd` |
| Implementation | `e9a7e61f` |
| Base correction | `1f3d5589` |
| Diagnostic engine | `ecb5aa854d034e27953f2cc2ee5687d66f5a4a4568302bb84374d37b668446f1` |
| Machine report | `profiling-artifacts/n20-driver-submit-ablation/final-report.json` |
