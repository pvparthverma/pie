# B5.1 exact visible-token publication — hard stop

Date: 2026-07-19

## Verdict

**STOP.** Exact-value `AtomicU64` publication does not fix the missing
same-working-set ordering. A guest can mutate a live `WorkingSetId` after
`submit` returns but before that submit's deferred preparation or finalization.

No predictions, production changes, validation build, CUDA smoke, landing
matrix, or sampler run were started.

## Decisive race 1: fork after in-place classification

1. A fire classifies a write as `PreparedTarget::InPlace` and pins the current
   terminal (`store/kv.rs:545-628`).
2. `submit` queues deferred preparation and returns.
3. The guest calls `fork`; it clones the same terminal into a new child ID
   (`store/kv/page_table.rs:231-244`).
4. The older fire commits the page in place (`store/kv.rs:658-666`).

The child now observes a mutation that was classified while the page was
private to the parent. Publishing the parent's exact atomic does not update the
child's independent atomic, so data state and published lengths can diverge.

## Decisive race 2: discard after submit's bound read

1. `submit_pass` reads visible extent, constructs the optimistic cursor, queues
   deferred preparation, and returns (`pipeline/fire.rs:729-744,955-1085`).
2. The guest calls `discard` on the same ID.
3. `discard` reduces `mapped_len` and `page_len`
   (`store/kv/page_table.rs:1203-1274`).
4. The already-queued deferred preparation continues from state captured
   before the discard.

An Acquire load can be exact when performed and still be invalid for the later
deferred operation. Atomic publication supplies visibility, not ordering.

## Why existing ordering does not cover it

| Surface | Actual behavior |
|---|---|
| Guest synchronous hostcalls | Their Rust host bodies do not overlap, but `submit` is run-ahead and returns after enqueue, before deferred prepare/finalize |
| `discard`, `fork`, `slice` | Accept `on: Pipeline` as `_on`; do not inspect it, claim scope, or drain its FIFO (`inferlet/host/kv_working_set.rs:76-152`) |
| Pipeline finalizer mutex | Serializes FIFO pop-through-finalize only; not held from submit through deferred preparation |
| Pipeline scope | Rejects another pipeline's submit/copy; does not serialize host discard/fork/slice |
| `copy_into` | Correctly claims pipeline scope and enters the FIFO; it is the exception |
| Working-set drop | `KvFireLease` delays actual release until fires retire |
| Suspend/restore | Freeze and drain ordering exists; only backing residency changes |

## Consequence for B5.1

The proposed shared cell and centralized Release stores would accurately
publish each mutation's result, but readers and deferred writers still lack a
single same-WS order. This violates required correctness argument (b).

Before the locked read can be removed, `discard/fork/slice` must be ordered
against pending fires through their supplied pipeline, or deferred preparation
must validate a per-WS mutation epoch/gate. Both are outside B5.1, so no
implementation was attempted.

## Provenance

| Item | Value |
|---|---|
| Branch base | `9f5df306` |
| B4 implementation | `ae3292d6`, `5bc4500b` |
| Machine report | `profiling-artifacts/b51-exact-visible-bound/stop-report.json` |
