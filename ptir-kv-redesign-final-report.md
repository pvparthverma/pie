# KV store and fire-path redesign: final report

Date: 2026-07-19

## Verdict

**NORTH STAR PASSED.**

The reviewed final engine reaches a c0/256 whole-throughput median of
**33,618.92 tok/s**, versus the operator-ratified in-family vLLM reference of
33,273 tok/s: **+1.04%**. All three Pie runs completed 256/256 with zero
demotions.

| Run | Whole tok/s | Whole-run missing/wave | Demotions |
|---|---:|---:|---:|
| Final r1 | 33,382.24 | 0.348 | 0 |
| Final r2 | 33,618.92 | 1.261 | 0 |
| Final r3 | 33,828.36 | 0.993 | 0 |

Final engine:
`946ad96e8d026dd2da08000ff15eab602bc296abadfb1d99b7023ef7e5606ab0`.

The serial batch-width-one oracle matches the predecessor on all 256 request
token hashes.

## Landed design

### Exact liveness

The whole-store `collect_backings` mark/sweep is gone. Trie nodes carry local
exact/path anchor counts; removing the final anchor detaches and recycles only
the newly unreachable path. Owner compaction runs only on touched nodes.

### One state and one cursor

Prepare publishes mapping, hash, chain, and flat-table state immediately in
guest program order. Pending overlays, snapshot-pin write transactions,
`submitted_cursor`, and the per-fire visible-bound read are deleted.
`ForwardPass::committed_tokens` is the sole cursor.

GPU failure fail-stops the pipeline. CAS publication alone remains gated on
GPU success.

### Prepare-at-submit

KV preparation now runs inline before scheduler admission. The scheduler
receives launch-ready requests only. Deleted machinery includes:

- `pie-prepare`;
- Prepare queue items and completion round-trips;
- active/blocked preparation lanes and order floors;
- preparation retry/grant plumbing;
- `pie-kv-finalize` flat-combining executor.

### Isolation and lifecycle

- Working sets and fork/slice children remain permanently scoped to their first
  pipeline, preventing failed optimistic state from escaping.
- Physical page recycling occurs only when the store has no in-flight fires.
  This deliberately trades some pressure-time reuse for no per-sequence
  completion state.
- `copy_into` drains predecessors, awaits its native copy, invalidates
  destination metadata, and carries a cancellation guard that preserves the
  working-set lease through native settlement.
- Device-geometry post-publication errors fail both pass and pipeline and
  reclaim their pending lease grant.
- After bounded cache-root eviction, an unexpected in-lease allocation failure
  fail-stops instead of introducing a mid-fire wait state machine.

## Milestone results

### M1

Exact liveness removed laggard bursts. The non-instrumented conservative
observed lower bound was +14.92% whole versus B4; exact magnitude was discarded
because the preregistered rig pair exceeded the noise threshold.

### M2 + M3

M2 alone failed because the decode pass binds before deferred prefill
preparation. Combining it with prepare-at-submit supplied the required guest
order. The combined implementation passed the 256-request serial oracle and
produced a pre-review c0/256 median of 34.10k tok/s with zero demotions.

### M4

Posting consecutive synchronous bind controls without worker round-trips was
**refuted and reverted**:

| Metric | M3 | M4 |
|---|---:|---:|
| First-full | 149.59ms | 148.06ms |
| Whole | 34,357.18 | 34,222.12 |

It missed the 130ms gate and did not improve whole throughput.

## Review corrections

The deferred full review found and fixed:

1. unsafe global epoch retirement across independently settling pipelines;
2. `copy_into` overtaking and cancellation lifetime holes;
3. incomplete device-geometry fail-stop routing;
4. failed optimistic state escaping through pipeline-scope transfer.

The final engine library suite passes 316/316.

## Face-off caveat

The vLLM environment used by N7 was unavailable on this machine at final
measurement time. The comparison therefore uses the operator-ratified
33,273 tok/s in-family reference, not a fresh same-day interleaved vLLM rerun.

Machine report:
`profiling-artifacts/kv-redesign-final/final-report.json`.
