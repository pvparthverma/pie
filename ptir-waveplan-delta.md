# WavePlan unification design

Date: 2026-07-18  
Status: design only; scheduler-core build not authorized

## Goal

Unify `peek_launch_batch` and `dispatch_launch_batch` so one single-owner pass
decides exact wave membership and the dispatcher consumes that same immutable
decision. This is primarily a correctness simplification. C1 failed its
perturbation gate, so this document makes no performance claim.

## Current split

The scheduler currently:

1. reconstructs `pipeline_order_floor`;
2. scans `pending` in `peek_launch_batch`;
3. rebuilds grouping, barrier, deferred, submitted, and capacity state;
4. asks `WaitAllPolicy` whether the preview may fire;
5. repeats the queue scan and composition in `dispatch_launch_batch`.

Both implementations encode:

- lifecycle-control skipping;
- preparation and pre-launch-copy barriers;
- same-instance and cross-instance ordering;
- stale/settled/cancelled request removal;
- solo-mask rules;
- token, request, page-reference, and grouping capacity;
- deferred and submitted pipeline accounting.

The scheduler thread is the only state owner, so no useful mutation occurs
between a Fire decision and dispatch. Duplicating the logic adds divergence
risk without adding concurrency safety.

## Proposed type

```text
WavePlan {
    queue_epoch
    actions[]:
      SkipLifecycle(queue_id)
      BarrierPrepare(queue_id, instance_id, pipeline_id)
      BarrierCopy(queue_id, pipeline_id)
      DropSettled(queue_id, credit)
      DropCancelled(queue_id, credit, completion)
      DropStale(queue_id, credit, completion)
      SelectLaunch(queue_id, logical_fire_id)
      DeferLaunch(queue_id, reason)

    grouping
    batch_geometry
    candidate_count
    pipelines
    deferred_pipelines
    submitted_pipelines
    structurally_full
}
```

`queue_id` is a monotonic enqueue sequence, not a `VecDeque` index. Indexes
become invalid when controls rotate; sequence identity remains stable and also
provides an explicit fail-stop if the executor consumes a different item.

The plan owns no driver resources and performs no side effects. It is an
immutable description of the exact queue prefix and launch set.

## State epoch and lifecycle

The scheduler owns `queue_epoch`, incremented on:

- enqueue;
- queue rotation;
- preparation transition;
- cancellation/settlement visibility;
- instance bind/close;
- launch/control retirement that changes eligibility.

Planning snapshots the epoch. A Fire decision must execute immediately on the
same scheduler pass and asserts that the epoch is unchanged. An epoch mismatch
discards the plan and restarts planning; it never dispatches a best-effort
subset.

A Wait decision may cache the plan summary, but not blindly reuse its launch
actions. Reevaluation happens only when:

- `queue_epoch` changes;
- the one quorum deadline expires;
- a completion changes the depth cap.

The current 200 us timer remains a hang backstop, not a reason to recompose an
unchanged queue.

## Planning

`build_wave_plan` performs one forward traversal:

1. Build the per-pipeline logical-fire floor once from `pending`, blocked
   preparations, and active preparation lanes.
2. Record lifecycle/control actions while carrying barrier instance and
   pipeline sets.
3. Classify settled, cancelled, and stale launches as explicit drop actions.
4. Apply same-instance, cross-instance, mask-solo, and structural-capacity
   rules once.
5. Feed accepted launches into one `LaunchGrouping`/`BatchAccumulator`
   preview representation.
6. Freeze the exact candidate/deferred/submitted sets consumed by wait-all.

No request is moved and no credit is consumed while planning.

## Execution

`execute_wave_plan`:

1. asserts `queue_epoch`;
2. consumes actions in recorded order, matching every `queue_id`;
3. applies drop/reject/credit effects exactly once;
4. moves selected requests into the batch accumulator without re-running any
   eligibility rule;
5. restores deferred controls/launches in original order;
6. posts the resulting launch to the driver lane;
7. publishes the policy depth/credit effects only after successful post, as
   today.

Driver rejection, retry, cancellation, dummy-run, and completion handling stay
outside the plan and retain current semantics.

## Correctness invariants

- Wait-all sees exactly the set dispatch will post.
- Same-instance logical fire order never changes.
- Cross-instance pipeline order floor remains authoritative.
- Preparation/copy barriers affect only their own instance/pipeline.
- Mask-solo and capacity partitioning remain fail-loud.
- A settled/cancelled request consumes no launch slot and resolves its credit
  once.
- Queue-relative control ordering is preserved.
- A failed post creates no target-epoch gap.
- The driver remains single-threaded and program-agnostic.

## Dense-state follow-on

WavePlan unification does not require dense lane state. After correctness
lands separately, UUID sets and repeated order-floor construction can be
replaced by slot-indexed state and bitsets:

```text
LaneState[slot]
ready/deferred/submitted bitsets
inflight_count[slot]
lowest_logical_fire[slot]
generation[slot]
```

That second step is not part of this run.

## Verification plan for a future authorized build

1. Unit-test each current preview/dispatch edge case against one plan result.
2. Property-test arbitrary queue mixtures: preview count and executed batch
   membership must be identical with zero lost/duplicated credits.
3. Assert queue-epoch invalidation on every intervening mutation.
4. Run the full engine scheduler suite.
5. c1 both production shapes.
6. Paired n=3 battery with whole, steady, missing, deferred, depth-capped, and
   demotions.

No implementation or performance threshold is authorized by this document.
