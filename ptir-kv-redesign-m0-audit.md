# KV/fire redesign M0 audit

Date: 2026-07-19

## Verdict

**GO to M1 on N19's intervention evidence, with the literal GC-storm
explanation withdrawn.**

The existing trace does not show 256 lanes crossing a page boundary in one
wave. Page crossings are spread across 9--16 waves. The burst episodes follow
the corresponding boundary cohorts, but the trace has no `collect_backings`
timestamps and therefore cannot assign that lag directly to collection.

The operator chose not to add another instrumentation round. M1 is justified
by N19 R2's direct removal experiment, not by a same-wave boundary narrative.

## M0.1: burst alignment

Input: the existing `U5-full` trace and N5 missing-stage attribution. Page size
is 16.

The 11 catastrophic waves were:

| N5 index | Wave ID | Missing |
|---:|---:|---:|
| 11 | 73014454260 | 137 |
| 29 | 77309421844 | 149 |
| 45 | 73014450185 | 214 |
| 46 | 115964127385 | 247 |
| 47 | 120259094681 | 80 |
| 64 | 77309421950 | 249 |
| 65 | 120259093231 | 238 |
| 66 | 81604389341 | 127 |
| 67 | 94489290749 | 48 |
| 68 | 115964117161 | 36 |
| 69 | 94489288696 | 94 |

All burst waves have modal reconstructed pre-fire KV counts of
83/99/115/131, or 3 modulo 16. No burst is at literal boundary phase 0.
Only 34 of 1,024 inferred boundary-crossing fires occur in burst waves, and
the maximum crossing count in any N5 wave is 99.

There is a lagged association: the four burst episodes follow the
80/96/112/128-token cohort peaks by 3--4 scheduler waves. This is compatible
with a boundary-triggered backlog, but it is descriptive and post hoc.

Auditable outputs:

- `benches/analyze_n16_page_boundaries.py`
- `profiling-artifacts/n16-phase-jitter/m0-1-page-boundary-analysis.json`

## M0.2: failure routing

**Conditional GO.**

- In-flight successors are finalized in pipeline FIFO order. Once an earlier
  fire fails, later fires observe the shared pipeline failure and finalize with
  `success = false` (`runtime/engine/src/pipeline/fire.rs:1580-1674`).
- Another pipeline cannot submit or copy through the same working set while
  its original `PipelineScope` remains live
  (`runtime/engine/src/store/kv/working_set.rs:182-204`).
- `KvFireLease` delays working-set release until native work retires, and
  process teardown drains pending operations before dropping resources
  (`runtime/engine/src/store/kv/working_set.rs:70-128`;
  `runtime/engine/src/inferlet/process/preemption.rs:46-98`).

Two contracts must be preserved without adding a new failure graph:

1. A prepare-at-submit error after direct table mutation must set the shared
   pipeline failure, not only `ForwardPass::failed`. The current synchronous
   submit-error path sets only the pass
   (`runtime/engine/src/pipeline/fire.rs:1190-1194`).
2. KV `discard`, `fork`, and `slice` currently ignore their pipeline argument
   and do not reject an already-failed pipeline
   (`runtime/engine/src/inferlet/host/kv_working_set.rs:76-152`). M3 should
   reuse a nonblocking settled drain plus the existing shared failure check.

An intentional mid-flight fork may still capture unarrived content. A child
derived that way is the guest's failure domain; the engine does not add
cross-pipeline dependency tracking.

## M0.3: CAS consumers

**Conditional GO. Positive CAS publication may be lazy.**

The only production insertion is canonical full-page publication in
`KvStore::commit`; the only production consumer is opportunistic longest-prefix
matching (`runtime/engine/src/store/kv.rs:716-730,1006-1044,1095-1118`;
`runtime/engine/src/pipeline/fire/kv.rs:220-262`). A miss falls through to
remote prefill or full local compute, so delayed insertion costs dedup rather
than correctness.

The following remain synchronous:

- mapping and chain-state publication;
- flat-table invalidation and pool accounting;
- pending-overlay retirement;
- cache-root lifetime transfer on working-set release.

Disaggregated prefill uses explicit page transfer and home-store adoption.
Only the adopted mapping and chain state must precede suffix preparation; its
CAS insertion may lag.

`copy_into` can mutate bytes without invalidating token hashes. Correcting that
with generations or hazard tracking would violate the simplicity rule. The
simple M3 contract is to invalidate canonical metadata for touched destination
pages, making any old CAS entry fail its existing lookup validation.

## M0.4: suspend, offload, and move paths

| Path | Classification under the target design |
|---|---|
| Fire snapshot pin | Auto-resolved by prepare-time publication; delete it with the overlay transaction. |
| `KvFireLease` | Keep. It is the simple physical-lifetime guard through native completion and teardown. |
| Suspend/restore pins | Keep. Terminal and exact swap-location pins protect asynchronous D2H/H2D backing replacement, not fire rollback. |
| Preemption | Redefine as freeze, drain all ready operations, then suspend. With no deferred preparation there is no "safe unprepared" state. |
| `PendingMove` | Not auto-resolved. It owns no KV lifetime or recycle epoch today. Prefer making `copy_into` completion-synchronous and deleting `PendingMove`, rather than adding move epochs. |
| Detached prefill offload | Not auto-resolved. The task can outlive caller cancellation, although its lease preserves physical lifetime. Accept late adoption inside the dead guest's isolation boundary; do not add cancellation generations. |
| Working-set drop | Auto-resolved by retaining `KvFireLease`; no new state. |
| Multi-pass deferred prepare | Auto-resolved when the deferred preparation worker is deleted and guest task order becomes the mutation order. |

The simplicity boundary is explicit: M3 will not build a general per-working-set
ingress sequencer, dependency graph, or cancellation-generation system.

## M1 constraint

Exact liveness may add only local node accounting that replaces the global
scan. If it requires a second ownership model or broad hazard machinery, M1
stops and the tradeoff returns to the operator.
