# N10 delta — prelinked `InstancePre` cache hit

Date: 2026-07-18  
Status: preregistered experiment, default off

## Ledger lines

This experiment attacks only the N10
`prewarm_admitted → instantiated` line directly and its per-lane
`process_link_work` service. It may also reduce the adjacent
`receipt → process task start` line indirectly by removing linker-construction
CPU pressure from the shared run queue. It does not change launch transport,
prewarm permit semantics, guest PTIR registration, driver bind, or wave
formation.

The prior flag arm retained a roughly 12 ms median `link_work`. Of that,
per-launch `WasmLinker` construction and host-binding registration is expected
to cost 2–3 ms. Removing it across 256 measured lanes predicts 512–768 ms of
aggregate CPU work removed from the ramp, so the scheduling-side effect can be
larger than the directly charged stage-spread reduction.

## Change

For the already-cacheable simple-program path
(no component dependencies, no Python runtime, flag enabled):

1. resolve the installed component and create the per-process `ProcessCtx` and
   `Store` as today;
2. consult the existing `(ProgramName, generation)` `InstancePre` cache;
3. on hit, instantiate directly and return before constructing a new
   `WasmLinker`;
4. on miss, retain the existing full linker construction, pre-link outside the
   cache lock, insert, and instantiate;
5. leave dependency/Python/fallback paths byte-for-byte structurally
   unchanged.

The two warmup processes populate the cache before the measured 256 launches.
The global Linker service owns one fixed policy, so the existing key remains
sufficient; program generation invalidates stale entries. No lock is held
across async instantiation.

## Correctness boundaries

- `PIE_LINKER_PREINSTANTIATE` remains default off.
- Program install, component generation, `ProcessCtx`, `Store`, guest run,
  prewarm permit lifetime, wait-all quorum, and driver paths are unchanged.
- Concurrent cold misses may still build equivalent values twice, matching
  current behavior.
- Programs with dependencies or a Python runtime stay on the original path.
- No production-default change is authorized by this document.

## Falsification

The mechanism is false if measured `link_work` p50 does not fall by at least
2 ms. The performance lever is not useful if steady falls more than 1%,
missing crosses 15.49/wave, or first-ready span improves less than 5%.
