# B5.2 pipeline-ordered WS mutations — hard stop

Date: 2026-07-19

## Verdict

**STOP.** Ordering only `discard`, `fork`, and `slice` through the current
pipeline finalizer permit does not create the required total order for all
same-WS mutations. Further production paths bypass or outlive that order.

No predictions, production changes, tests, validation build, CUDA smoke,
landing matrix, or sampler run were started.

## Remaining ordering holes

| Path | Hole |
|---|---|
| `copy_into(on)` | Translates committed pages before prior remaps are drained, then pushes `PendingMove` only after scheduler submission (`pipeline/fire.rs:1275-1280,1340-1350`) |
| `PendingMove` | Holds no `KvFireLease`; release can recycle WS pages while the move is active |
| Multi-pass deferred prepare | Preparation ordering includes `instance_id`, so two passes sharing one WS can prepare independently (`fire.rs:1175-1183`, `scheduler/worker.rs:259-264`) |
| Remote offload adoption | Detached task can outlive caller cancellation and later adopt into the home WS (`pipeline/offload.rs:1215-1237,1475-1478`) |
| Preemption suspend/restore | Pipeline guards are released before the complete state-save/restore mutation cycle (`preemption.rs:208-230,445-480`) |
| `reserve` and resource `drop` | Have no pipeline argument; `KvLifecycle` remembers only a `PipelineScope` ID, not the queue/permit |
| Device-geometry submit | Allocation can honor preemption while a broad submit permit would be held |

## Why the proposed finalizer-permit reuse is insufficient

The design would close the original fork/discard races only if submit held the
permit from before the bound read through scheduler enqueue and `PendingOp`
publication, every mutator used that exact queue, and every deferred prepare
was ordered by WS.

Those assumptions do not hold:

- `drain_settled` and `drain_rs_predecessors` acquire the finalizer internally;
  broad submit ownership would deadlock without parallel permit-aware paths.
- Forward drop, pipeline close/drop, and preemption already acquire the same
  finalizer.
- Holding finalizer ownership through allocation/offload can block the
  finalization needed to release pages.
- Tokio mutex fairness orders `lock()` calls, not guest-operation creation.
  Admission/preemption awaits occur before the lock, so later operations may
  arrive first.

## Independent cursor hole

Even if exact visible-bound publication were ordered, the per-WS
`SubmittedCursor.next_token` only advances:

```text
start = max(pass_cursor, visible_bound, submitted_cursor.next_token)
submitted_cursor.next_token = start + token_count
```

`store/kv/working_set.rs:206-224`

Discard can reduce the exact WS extent while this optimistic cursor remains at
its old high value. The next submit can therefore still skip past post-discard
state.

## Required prerequisite

A correct implementation needs a separate per-WS ingress sequencer:

- tickets allocated before admission/preemption awaits;
- remembered owning pipeline queue for operations without `on`;
- mutation epoch validation during deferred preparation;
- preparation ordering keyed by `WorkingSetId`, independent of pass instance;
- cancellation-safe ownership through copy/offload;
- quiescence ownership across the full suspend/restore cycle.

That architecture is outside the two B5.2 changes. Per the work order, no
partial implementation was attempted.

## Provenance

| Item | Value |
|---|---|
| Branch base | `f478881a` |
| Production base | `5bc4500b` |
| Machine report | `profiling-artifacts/b52-fifo-visible-bound/stop-report.json` |
