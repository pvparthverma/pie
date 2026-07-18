# N3 device-feedback design delta

Date: 2026-07-18  
Status: premise contradiction; implementation parked  
Baseline: depth2, workers32/prewarm64

## Resized prize

The ratified N9/factorial baseline carried:

- 65% pre-enqueued waves;
- 14.3% late-host share;
- 7.74 missing and 6.84 deferred per steady wave;
- approximately 39.4-40.6k steady tok/s.

The fresh A0 workers32/depth2 battery read 39.27k steady with 2.93 missing and
1.53 deferred at its median, but showed substantial run variance. The N7 upper
bounds remain 221.6 us/wave late host plus at least 252.1 us/wave already
pre-enqueued dependency wait. N3's nominal full-transition prize remains at
most approximately 3,114 tok/s; increment 1 must not claim the whole line.

## Required dependency from the work order

The work order describes increment 1 as removing:

> host settlement -> mirror write on the pre-enqueued wave's token-value path

Current production code does not contain that dependency for the c0/256 decode
path:

1. The benchmark constructs an unseeded, device-only `tok_in` channel before
   prefill submission. Prefill writes the first sampled token and every decode
   fire reads then rewrites the same channel
   (`tests/inferlets/text-completion-bench/src/lib.rs:226-281`).
2. For a pending channel cell, the fixed-decode descriptor points directly to
   `pending_cell` and deliberately omits a host-ready check
   (`driver/cuda/src/pipeline/dispatch.cu:4923-4935`).
3. `compose_fixed_decode` dereferences that device token pointer on stream,
   validates the device commit/readiness words, and writes the next graph's
   token input without a D2H mirror round trip
   (`driver/cuda/src/pipeline/dispatch.cu:441-475,600-620`).
4. The production graph-safe TP=1 path explicitly enables device composition
   (`driver/cuda/src/batch/compose.cpp:630-642`).

The host-visible `out` mirror is used by the guest drain to replenish the
standing depth after one output is consumed. It is not the token value consumed
by an already pre-enqueued wave. N7 measured a dependency interval, but the
current code does not support naming that interval "host-fed token value."

## Dormant machinery assessment

Two historical implementations cannot be reused without qualification:

- `MachineryUploadArena` (`abc8a2b6`) provided
  `kUploadStagingDepth` rotating pinned/device slots for pull, settle, and
  commit-bump tables. It was correct scaffolding but was explicitly reverted
  after n=3 showed no throughput or attributed-pool improvement; the added
  host memcpy slightly worsened settlement (`ptir-revise.md`, iteration 61).
  It is suitable only if a future graph-exec design needs stable per-slot
  pointers, not as a standalone lever.
- The generic sampled-token `next_input` injector (`d31dbed4`) was later
  deleted when PTIR device channels became the sole forward surface. Restoring
  a parallel next-input carrier would duplicate the live `tok_in` channel and
  violate the clean-path rule.

## Standing chain depth K

K must be explicit. The current operator-ratified default is K=2, with a
driver staging ceiling of 3 and `kUploadStagingDepth=4`.

Keeping more than K guest-independent fires standing would require
engine-generated successor fires. The repository previously had exactly that
`FireChain`/`submit-chain` machinery, but the operator later removed the public
chain surface (`89bbe943`) and the current guest owns submission, cancellation,
and stop-token behavior. Reintroducing implicit chaining would be a new
semantic decision, not increment-1 device feedback.

## Geometry ownership

Geometry is already subsumed by the device-composed fixed-decode descriptor:
position, KV length, write slot/offset, page translation, and containment are
read from device channel cells by `compose_fixed_decode`. A separate host
geometry-owner path is neither required nor authorized.

## Retry, demotion, and dummy-run correctness

Any future K-chain design must retain:

- `pull_validate` as the readiness/commit gate;
- commit-word failure turning successors into dummy rows;
- retry without publishing channel/KV effects;
- cancellation stopping successor creation;
- demotion accounting against real submitted work;
- host validation trailing device execution, never leading it.

The current fixed-decode kernel already fail-stops an invalid chain by clearing
the pass commit word and emitting a dummy row. That is evidence for a future
implementation, not permission to mint successor fires.

## Falsification metric and decision

Before any N3 code, one aggregate-only measurement must answer:

- fraction of steady waves using `device_composed`;
- fraction of their token sources pointing at pending device cells;
- transition idle for device-composed versus non-device-composed waves.

If at least 95% of steady waves are device-composed with pending-cell token
sources, the "host-fed token value" premise is refuted and N3 must be re-scoped
to replenishment/submission or graph-launch dependency. If not, increment 1 may
target the measured fallback fraction.

**Decision for this unattended run:** do not build B2. The named dependency is
already absent in the production hard-default path, and both plausible
alternatives require either a new observer or reintroducing operator-removed
chain semantics. This contradiction is parked for operator review rather than
redesigned around.
