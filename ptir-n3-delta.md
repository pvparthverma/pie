# N3 device-feedback design delta

Date: 2026-07-18  
Status: corrected after end-to-end roundtrip audit; B2 reopened  
Baseline: depth2, workers32/prewarm64

> **Correction:** the first version of this delta correctly observed that the
> next-token payload can stay device-side, but incorrectly generalized that
> observation into "the host dependency is absent." Device-only channel
> sequence words, host-output publication, fallback descriptor readback, and
> depth replenishment still cross the host boundary. Iteration 98 and
> `profiling-artifacts/north-star/n3-roundtrip-audit.json` supersede that
> conclusion.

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

## Exact dependency from the work order

The work order describes increment 1 as removing:

> host settlement -> mirror write on the pre-enqueued wave's token-value path

The token payload itself does stay on device on an eligible fixed-decode wave:

1. The benchmark constructs an unseeded, device-only `tok_in` channel before
   prefill submission. Prefill writes the first sampled token and every decode
   fire reads then rewrites the same channel
   (`tests/inferlets/text-completion-bench/src/lib.rs:226-281`).
2. `compose_fixed_decode` dereferences the selected device token cell on stream,
   validates the device commit/readiness words, and writes the next graph's
   token input without a D2H mirror round trip
   (`driver/cuda/src/pipeline/dispatch.cu:441-475,600-620`).
3. The production graph-safe TP=1 path explicitly enables device composition
   (`driver/cuda/src/batch/compose.cpp:630-642`).

That does **not** remove the device-host dependency:

1. Every channel, including device-only `tok_in`, carries sequence tickets
   pointing at pinned host head/tail words
   (`driver/cuda/src/pipeline/dispatch.cu:1798-1871`).
2. The predecessor settlement kernel system-release stores those host words
   (`driver/cuda/src/pipeline/channels.hpp:312-350`).
3. The pre-enqueued successor's pull-validation kernel system-acquire loads
   those same host words before it may commit
   (`driver/cuda/src/pipeline/channels.hpp:221-258`).
4. Every host-readable `out` token is copied D2H before settlement and before
   the global `publications_done` event
   (`driver/cuda/src/pipeline/dispatch.cu:4038-4078,4116-4190`).
5. Every later wave's launch stream waits that global event
   (`driver/cuda/src/pipeline/dispatch.cu:3504-3510`).

Therefore an already submitted successor does not wait for host CPU or guest
code, but it does wait for device-to-pinned-host bookkeeping and host-output
D2H publication. The N7 pre-enqueued dependency line remains real.

For fires beyond standing depth 2, the host dependency is stronger:
`out.take()` must observe the D2H mirror, the CUDA callback must wake/retire,
and the guest submits the replacement fire
(`tests/inferlets/text-completion-bench/src/lib.rs:295-405`).

Finally, device composition is conditional. On fallback, dynamic descriptor
cells are packed D2H with a stream synchronize, then token/geometry inputs are
copied H2D (`dispatch.cu:284-316,5297-5398`;
`batch/compose.cpp:980-993`).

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

## Increment-1 corrected design

B2 should not add another token carrier. It should:

1. Add device-resident sequence/readiness words for device-only channels.
   `k_pull_validate` and `k_settle` use those device words on the pre-enqueued
   path; pinned host words become a trailing validation/publication mirror.
2. Split the current global publication point into:
   - `device_commit_done`, recorded after device channel commit/settle;
   - `host_publications_done`, recorded after host-reader D2H and pinned-word
     publication.
   A pre-enqueued successor waits only `device_commit_done`.
3. Preserve host-reader D2H, callbacks, poison, retry, and output visibility,
   but let them trail the next graph instead of gating it.
4. Count device-composed versus fallback waves. Fallback keeps the existing
   synchronized readback until it is independently redesigned.

This directly attacks the >=252.1 us/wave pre-enqueued dependency line without
changing token sampling or guest semantics.

## Standing chain depth K

K must be explicit. The current operator-ratified default is K=2, with a
driver staging ceiling of 3 and `kUploadStagingDepth=4`.

Keeping more than K guest-independent fires standing would require
engine-generated successor fires. The repository previously had exactly that
`FireChain`/`submit-chain` machinery, but the operator later removed the public
chain surface (`89bbe943`) and the current guest owns submission, cancellation,
and stop-token behavior. Reintroducing implicit chaining would be a new semantic decision, not
increment-1 device feedback. B2 therefore keeps K=2; B3 owns any later K
revisit.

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

The earlier proposed "pending-cell source fraction" is insufficient because
physical predecessor-slot provenance can use `committed_cell` after sequence
ticket reindexing. Measure `device_composed` directly and count whether the
successor waited `device_commit_done` or the host-publication event.

Falsification:

- device-composed steady coverage below 95% means fallback is material and the
  increment cannot claim the full line;
- host-publication waits remaining on device-composed successors means the
  split is incomplete;
- c1 mismatch, retry/dummy-run divergence, or missing increase stops B2.

**Corrected decision:** B2 is technically justified and should be reopened.
Its target is the host-word/publication ordering dependency, not a duplicate
next-token payload carrier.
