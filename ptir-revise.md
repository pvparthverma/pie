# ptir-revise — campaign log

Living log for the PTIR revise campaign. Phases R0–R5 (revision) and the
verification campaign V1–V5 are complete; this document now tracks **V6:
the iterative, profile-driven performance campaign** and its correctness
prerequisites. Keep it updated: one entry per measurement/lever iteration.

## Mission (V6)

Beat vLLM on the reference setup (RTX 4090, Qwen3-0.6B, preset c64-o128:
256 requests, concurrency 64, max_tokens 128, temp 0, ignore_eos, unique
prompts) by a meaningful margin in EVERY measured dimension:

1. steady-state decode throughput ≥ 110% of vLLM's
2. TTFT not worse than vLLM
3. prefix-heavy workload throughput (graft wins must show)
4. mixed prefill/decode phases (no cliff vLLM doesn't have)
5. p99 per-token latency (no tail vLLM doesn't have)

The campaign ends when all five hold across 3 consecutive runs, recorded
here.

## The loop

Measure (3 runs, medians, variance; `PIE_FIRE_TIMING=1` + nsys via
`benches/analyze_nsys.py`) → attribute (write the ranking BEFORE touching
code) → attack exactly the top contributor (one lever, one commit) →
re-measure and gate (the lever must move its own attributed cost; full
engine suite + CUDA tests stay green; a bench win never justifies a red
test; a lever that didn't move its cost is reverted) → record here.

Every perf change passes four litmus tests, answered in the commit
message: universality (a new inferlet gets it automatically), structure
not content (wire-contract facts only — never op patterns, node counts,
program identity, sampler kind), deletion over bypass (make the slow path
fast; never a recognized-subset fast path), expressiveness invariant
(nothing becomes inexpressible or demoted to a slower class).

Forbidden regardless of profile: op-pattern/node-count matchers, shape or
program whitelists, backend-kind string forks, program identity in graph
or cache keys, arrival-order scheduling in any disguise (including
window floors near zero), capability bits the driver does not fully
implement, silent fallbacks or caps, benchmark-workload detection.

Magic numbers need a runtime derivation from a measured quantity, or a
documented measurement at the definition site + env override + loud
out-of-regime warning.

Comparison hygiene: vLLM at its current release (0.22.0 in
`~/vllm-bench-venv`), same model/quantization/workload generator, warm-up
excluded both sides, same box, same session. Never compare numbers across
different build flags (`PIE_CUDA_QWEN_ONLY=ON` release throughout).

## State entering V6 (2026-07-16)

Round-2 review blockers B1–B6 all closed (precondition for the first
measurement):

- B4 `b13d81ab` — wave-window knob floored at the cold-hold gather;
  demotion counters (straggler/cold-hold) count in every build.
- B6 `f63b79ba` — per-fire readiness-credit tracking (cancel-before-copy
  no longer corrupts wave accounting); RETRY re-arm gets the departed
  guard; the wave clock pauses under the depth cap.
- B6c `8a88f52d` — multi-row masks without a row CSR reject at admission
  instead of panicking the scheduler thread.
- B5 `7ba88a38` — general-path KV containment clamps to device truth
  (kv_len − live rows), unified with the composed kernel's clamp.
- B3 `1fac840b` — pinned staging depth single-sourced in
  `driver/cuda/src/runahead.hpp`; all three pools at run-ahead + 1
  (DeviceBuffer's was 2 — suspected hypothesis #1 for the V5 gap).
- B1 `9f1d61b7` — channel-registry grow quiesces the device (RV-27);
  regression in the dispatch race stress via ballast + capacity stat.
- B2 `f9b13676` — ATTN_MASK capability withdrawn on CUDA (RV-26): masked
  envelopes take the loud Host fallback instead of dying at bind.

Also landed (round-2 "before trusting V5" items): C2 `42dd6e30`
(deferred-geometry exemption keyed per instance class), C3 `a1d8e71a`
(RV-14 remnant: canonical KV demands its append geometry). Open: C1
(evaluator↔device parity corpus), C4 (RV-6 finish), C5 (dummy-driver
geometry oracle), #16 (KV translation contract for device-geometry
envelope fires — 9 red e2e suites), #10, #14.

Prior reference numbers (V5, 2026-07-16 pre-B-fixes, same build flags):

- pie median **15,176 tok/s** (14,650–16,082, 6 reps, 0 failures)
- vLLM median **18,720 tok/s** (18,607–18,757)
- pie fire-timing: ~2.3 ms GPU + ~0.7 ms host residual per wave;
  startup ramp ~400 ms of the ~13 s run; ceiling analysis ≈ 27k tok/s.
- History: 11.4k → 15.2k during V5/V6-residual (wave window 2→6 ms,
  grouped-stage staging depth, launch-rotation deadlock fix).

Measurement-infrastructure gaps (to close early in the campaign; harness
work, not levers):

- TTFT: vllm_bench tput mode reports no latency fields; pie side has
  p50/p99 request latency but not TTFT. Dimension 2 needs both.
- Prefix-heavy and mixed prefill/decode presets: no preset exists yet.
- p99 per-token latency: derive from fire timing / per-request traces.

## V6 log

### Iteration 0 — baseline after B-fixes (2026-07-16)

Build: `a1d8e71a` (B1–B6 + C2 + C3), release, PIE_CUDA_QWEN_ONLY=ON.
Run: `run_text_compare.py --preset c64-o128 --repetitions 3` → 6
alternating reps/engine, fire timing on. Artifacts:
`scratchpad/v6-campaign/iter0-baseline/20260716T050209Z/`.

- pie **16,066 tok/s median** (15,836–16,502, spread 4.1%, 0 failures)
- vLLM **18,722 tok/s median** (18,694–18,765)
- ratio **85.8%** (was 81.1% at V5 pre-B-fixes → the B stack, most
  plausibly B3's DeviceBuffer staging depth, bought ~+900 tok/s)
- pie latency: p50 ≈ 1,290 ms, p99 ≈ 2,030 ms per request
- Gate 1 target (110% of vLLM): 20,594 tok/s → need +28%.

Fire-timing decomposition (rep 02-1, in-engine window 1,945 ms,
harness elapsed 1,986 ms → only 41 ms outside the fire window):

- 540 waves, steady batch locked at 64 (p50=p90=p99=64).
- Steady cadence p50 **3,079 µs**/wave (≈20.8k tok/s instantaneous),
  mean 3,224, p99 9,219.
- Budget identity: 540 × p50 = 1,663 ms floor + **282 ms excess**, of
  which **271 ms is 42 spike waves** (cadence > 2× p50) clustered at
  the initial ramp (waves 0–14, ~100 ms) and the three cohort
  turnovers (~460–560 ms, ~950–1,050 ms, ~1,450 ms) where prefill
  mixes in (spike waves carry 300–500 tokens and batch dips to 41–54).
- Host per wave: driver_submit p50 833 µs on the scheduler thread
  (p99 4 ms), batch_build 14 µs, retire 89 µs; native_inflight p50
  7.1 ms ≈ 2.3 cadences (pipe runs ~2.3 of 3 deep).

Attribution ranking (nsys `--cuda-graph-trace=graph`, steady window
skip-first 30 / skip-last 10; artifacts `iter0-nsys/`):

1. **Steady cadence 3,079 µs = forward graph 2,795 (89%) + PTIR tail
   kernels 235 (fused sampler ~128 + settle/pull/commit ~60 + compose
   ~10) + true device idle 66.** The floor term is model-graph time;
   moving it needs kernel-level comparison against vLLM's equivalent
   step (not yet captured).
2. **Cohort-turnover excess 271 ms** — now mechanically attributed via
   fire-timing submit breakdowns (host clocks, profiler-free): mixed
   prefill/decode waves pay `finish_epilogue` 3.0–5.4 ms (vs 140 µs
   steady p50), scaling with wave tokens, ~10–15 waves per turnover ×
   3 turnovers ≈ 120–150 ms; plus `forward_enqueue` 2.4–10 ms on
   graph-shape misses (mid-run `cudaGraphInstantiate`, 47 × ~0.9 ms ≈
   43 ms); plus occasional wire_compose/descriptor_resolve bursts.
   Grouping is NOT the problem (mixed waves form exactly 2 groups,
   2 body launches). Probe level 1 (assemble/group/execute split in
   FinishBreakdown, `probe2.out`): assemble ≈ 8 µs, group ≈ 63 µs,
   **execute 3.7–8.4 ms** — 98% inside `run_generated_stage`. Probe
   level 2 (`probe3.out`): build ≈ 20 µs, workspace ≈ 2 µs, launch ≈
   10 µs, **upload 3.3–5.2 ms** — the pinned staging arena's REGROW
   path: `cudaFreeHost` synchronizes the whole device, so every
   capacity ratchet on a bigger-than-before wave drained one full GPU
   wave on the submit thread. The tokens-linearity was really
   P(regrow): bigger metadata exceeds more slots' high-water marks.

### Iteration 1 — lever: never free pinned staging on the hot path

Probes `975f5ae7` (finish breakdown sectioned two levels deeper; rides
fire timing, zero cost when off). Lever `5fa92266`:
`PinnedUploadStaging::acquire` parks superseded blocks until
destruction instead of cudaFreeHost (an in-flight upload keeps reading
valid memory, so the regrow path sheds its event sync too) and grows
geometrically (O(log) ratchets per slot per process; retained memory
bounded ≈ 2× final capacity).

- Lever moved its own cost: worst `finish_epilogue_execute_us`
  **8,441 → 460 µs**; the 3–5 ms mixed-wave class vanished
  (`lever1.out`).
- Gates: ctest 41/41 green post-lever; workspace check green.
- Clean A/B (direct pie runs, no instrumentation, back-to-back, same
  session): with lever [14,281 / 15,535 / 15,531] median **15,531**;
  without [15,396 / 14,734 / 15,143] median **15,143**. +2.6% on
  medians but inside this box's noise band (below). VERDICT: **keep**
  — the attributed cost moved decisively; aggregate gain is real but
  under-resolved by the environment.

**Environment / methodology findings (2026-07-16, corrected same
day):** the box runs `intel_pstate` in powersave. An initial pair of
runs suggested `PIE_FIRE_TIMING=1` makes pie ~+7% faster (observer
effect); a matched re-test with per-core frequency sampling REFUTED
this — clean 14,949 vs instrumented 15,024, identical frequency
profiles. The real phenomenon: **pie's clean-run throughput varies
14.3–15.7k (±5%) run to run while vLLM holds ±0.3%.** Single-lever
aggregate effects (~1–2%) are unmeasurable until the variance is
tamed; micro-attribution is the verdict mechanism meanwhile.
**Operator directive: the governor stays as-is — vLLM does not need
the box tuned, so pie may not ask.** Anything clock-related must be
fixed in-engine or not at all.

### Iteration 2 — attribution: the run-to-run variance IS the target

Segmented wave-trace comparison across three instrumented runs
(`probe2` 16,369 / `probe3` 16,085 / `lever1` 15,296 tok/s):

- Steady cadence is IDENTICAL across runs (p50 3,008 / 2,998 /
  3,006 µs). The fast/slow difference lives entirely in the
  turnover/swap regions: spike excess 283 / 316 / 355 ms and, most
  telling, narrow-wave (batch < 55) bursts at late turnovers — the
  slow run pays bursts of 35 and 38 narrow waves at ~1.4 s and
  ~2.4 s where the fast run pays 7 and 4.
- Interpretation: at cohort swap, ~30–60 pipelines leave and join
  nearly simultaneously (uniform 128-token completions). While the
  new cohort binds + prefills, the active fleet is structurally
  small (narrow waves are partly unavoidable), but the DURATION and
  raggedness of the swap varies wildly run to run — sometimes the
  fleet re-coheres in a handful of waves, sometimes it drags for
  dozens. Whether the ragged tail is straggler DEMOTION (barrier
  splitting a full fleet) or structural small-fleet needs the
  straggler/cold-hold counters (unconditional since B4) read per
  run — next probe.
- Gate relevance: this variance is also gate 5 (p99 tail) and gate 4
  (mixed-phase cliff) in miniature. Making the swap deterministic
  attacks three gates at once.

Demotion counters read per run (bench now exports
`straggler_fires`/`cold_hold_fires`; four clean reps `var-1..4`):

| tput | waves | straggler_fires | avg_missing |
|------|-------|-----------------|-------------|
| 15,672 | 566 | 39 | 1.24 |
| 14,499 | 559 | 55 | 1.39 |
| 14,489 | 557 | 55 | 1.45 |
| 14,142 | 567 | 65 | 2.38 |

**Monotonic: each ~13 extra straggler demotions ≈ −500 tok/s.** The
run-to-run variance IS demotion count, and demotions concentrate at
cohort swaps. Mechanism: closes + binds for the swapping cohort
execute synchronously on the scheduler thread (~1–2 ms each ×
~64), submissions queue behind them, new pipelines' first-decode
credits arrive ragged, the barrier holds its 6 ms window and demotes
— each demotion costs the held window plus a narrow wave, and storms
compound. Cold-hold fires are 1/run (bootstrap only) — this is purely
the steady-state demotion path.

Operator insight that reframed the lever (2026-07-16): inferlets
submit their passes upfront, so demotions should be ~ZERO for healthy
fleets — any demotion is the engine's own doing. Re-reading the
dispatch loop with that lens found the true top contributor:
**CloseInstance was not pipe-concurrent** — a front close stalled every
launch queued behind it until the whole run-ahead pipe drained. With
~64 closes per swap, the fleet stop-started; run-to-run variance was
how the closes clustered.

### Iteration 3 — lever: per-instance close gating (`9dcddec4`)

A close dispatches as soon as ITS instance is quiesced (no queued
fires, in_flight == 0) and overlaps other instances' launches; busy
closes rotate behind the queue (bounded, backward-only — never past
their own instance's work). CloseChannel is pipe-concurrent outright
(protocol-ordered after its instance closes; driver rejects live
attachments). Only pool resizes still drain.

- Clean A/B, 4 reps each, same session:
  - tput median **14,494 → 15,983 (+10.3%)**; min 15,693 beats the
    previous MAX 15,672.
  - straggler_fires 39–65 → **28–44**; spread 11% → 6%.
  - request p99 ~2,150 → ~2,030 ms (gate 5 direction).
- Gates: engine suite 306 green (2 new tests; the same-instance
  close-ordering test unchanged); workspace check green. Engine-only
  change.
- Clean ratio vs vLLM (18,765): **85.2%**.

### Iteration 4 — lever refuted and reverted; a methodology finding

Attribution (PIE_SCHED_TRACE per-wave dump, `iter4-trace.log`): the
residual demotions fire in 3–4-wave bursts per swap, including
degenerate 1–3-fire waves immediately after 61-fire waves — the wave
window expires UNOBSERVED while the scheduler thread grinds a control
burst, and PreparationFinished credit publications sit unprocessed in
the channel; the next decide mass-demotes pipelines whose credits were
in the mailbox (missing=61 with 93 launches queued).

Lever tried: lifecycle controls yield to queued launches once per
pass + at most ONE control dispatched per dispatch pass (so the outer
loop drains arrivals between controls). REFUTED: demotions rose to
56–80 (worst of any batch) and median fell ~8%. Mechanism: control
THROUGHPUT at swaps matters more than interleaving granularity —
one-per-pass stretched the swap, deepened the fleet dip, and made
arrivals more ragged. Reverted (never committed); tree back at
`9dcddec4`.

Methodology finding from the reversion check: same-code batches
~30 min apart drift by ~7% (iter3 code measured 15.7–16.7k in its own
batch, 14.85–14.93k in the reversion batch; demotions 28–44 vs
49–53). "Same box, same session" is NOT sufficient for aggregate
lever verdicts — future levers need INTERLEAVED A/B (two prebuilt
venvs, strict alternation, like the harness alternates pie/vLLM) plus
the demotion-counter micro-verdict. Iteration 3's mechanism verdict
stands (per-instance close gating is structurally correct and its
micro-effect was direct); its +10.3% aggregate claim carries the
cross-batch caveat.

### Iteration 5 — lever kept: one synchronous control per pass
(`59888f2d`)

Infra first: interleaved A/B flow — the engine `.so` is an editable
install artifact at `sdk/python-server/python/pie/`, so two builds are
two saved `.so` files swapped (+`touch` for the staleness guard) and
alternated run-for-run in one batch (`ab-engines/`, `ab5-*.json`).

Lever: iteration 4's one-control-per-pass, UNBUNDLED from the harmful
controls-yield rotation. A synchronous control dispatch ends the
dispatch pass; the outer loop drains arrivals between controls, so
credits publish mid-burst and the post-burst decide dense-fires
instead of mass-demoting.

- Interleaved A/B, 4 pairs: **B median 16,000 vs A 15,387 (+4.0%)**,
  3 of 4 paired positions; stragglers 32–49 vs 41–56.
- Engine suite 307 green (new one-per-pass test); workspace green.

Demotions are still 32–49, not the ~0 a healthy fleet should show:
waves still cannot FIRE mid-burst (the queue front is controls while
binds run), so the remaining structural answer is the off-thread bind
design (operator input still welcome) or a yield that does not starve
controls during holds.

### Iteration 6 — the decisive head-to-head, and another lever kept

**vLLM head-to-head under identical nsys graph tracing**
(`VLLM_ENABLE_V1_MULTIPROCESSING=0` to defeat its EngineCore child
evading the profiler — two empty captures first; recorded so it is
never re-derived): vLLM decode graph p50 **2,777 µs** vs pie
**2,795 µs** — the model kernels are at PARITY (0.6%). pie's steady
cycle (3,135 µs) beats vLLM's (3,230 µs); vLLM's inter-graph device
work is LARGER (438 vs 235 µs). The whole gap is occupancy: vLLM
0.987 vs pie 0.816 at iteration 0. At pie's own busy time and vLLM's
occupancy, pie clears ~21.6k tok/s — past the 110% gate with no
kernel work. Gate 1 is an ORCHESTRATION problem only.

**Control-occupancy probe** (`b46c0565`): controls are near-free on
the scheduler thread (register 104 µs, bind 40 µs, close 22 µs p50;
139 ms/run total) — the guest-visible 2–7 ms bind latencies are
QUEUE-WAIT. Device-idle windows (3–11 ms, waves submitting into an
empty GPU) cluster at ramp-tail and swaps where transitioning
pipelines' register→bind round trips each waited a full wave behind
held launches.

**Lever kept** (`940be123`): held/depth-capped waves rotate back to
reach lifecycle controls at ANY pipe depth (the empty-pipe restriction
predated pipe-concurrent lifecycle controls + the per-instance close
gate; copies keep their coupling rules). Interleaved A/B, 4 pairs:
median 15,390 vs 14,869 (+3.5%); straggler demotions **33–39 vs
41–53 with perfect separation**. Engine suite 307 green.

Demotion trajectory across the campaign: 39–65 → 28–49 → 33–39.

### Iteration 7 — pre-instantiation lever refuted; the join frontier

Attribution: instantiations arrive in bursts (128 at run start, 56–64
per swap) exactly aligned with the wave-count dips. The linker service
had an InstancePre cache but `PIE_LINKER_PREINSTANTIATE` defaulted OFF
and the full linker was built before the cache was consulted.

Lever tried: cache-first fast path + pre-instantiation default-ON.
REFUTED twice over (interleaved A/B, 4 pairs): lost ALL four paired
positions (median 15,828 vs 16,066) with demotions consistently higher
(37–44 vs 30–40) — and the mechanism check showed instantiate
round-trips did NOT drop (p50 4.4 ms, p90 22 ms): the serialized
singleton-actor round-trip dominates, not the linker build. Reverted.

Two structural findings from the failure:

1. Instantiation latency is queue-wait through a one-message-at-a-time
   actor; the fix shape is instantiating OUTSIDE the actor with a
   cloned InstancePre (actor only manages the cache) — worth doing for
   its own sake but see (2).
2. The swap currently RELIES on join smearing: any change that makes
   joins arrive more simultaneously (faster instantiation, faster
   binds) worsens demotions. The binding constraint is the barrier's
   absorption of simultaneous joins — the same RV-7-sensitive quorum
   join-semantics question flagged in iterations 5–6. Until that is
   settled, join-latency levers measure NEGATIVE. This is the design
   question for the operator: how should the wait-all barrier treat a
   cohort of pipelines that have joined but never yet fired (today:
   awaited immediately, demoted after one window; alternative: awaited
   only after first participation, riding waves opportunistically
   until then — cold-hold already handles the bootstrap analog).

### Iteration 8 — graph-padding design (attributed, ready to build)

Census at HEAD (`pie-iter6.sqlite`): 54 distinct forward graphs
executed; ONE ran 467× (steady b64), warmup's ran 128×, and ~50 ran
1–6× each — near-single-use captures at ~1 ms apiece on the submit
thread (54 total ≈ 53 ms), clustered at ramp and swaps. Cause: the
prewarm captures the full request lattice (`{R,R}` for R in
1,2,4,8..64) but the runtime graph lookup keys on UNPADDED
`{forward_R, forward_N}` — every off-lattice decode width (46, 53, …)
misses and captures a throwaway graph. The R2 deletion `44492f63` was
right (that gate lived on a dead non-PTIR path, `!has_write_desc` vs
`has_write_desc` — contradictory); padding for the LIVE PTIR path
never existed.

Design (uses in-band validity as the general mechanism, per the
plan's own precedent): for graph-eligible pure-decode waves, pad to
`forward_graph_request_bucket(R)`:

- host arrays for `invoke_prepare` + the persistent-input refill gain
  pad rows: token 0, position 0, one KV page = `graph_pad_page`,
  kvlpl 1, `w_page = graph_pad_page` with distinct `w_off`,
  `slot_ids = graph_pad_slot` (the dead loop at compose.cpp:1229 is
  the vestigial pattern), and **row_valid = 0** so the write path
  treats pad rows as in-band-invalid;
- device-composed waves need the same fill device-side for rows
  R..bucket (extend `enqueue_fixed_decode`'s pad handling, which
  already carries `dummy_page` + `row_valid`);
- MUST verify the KV-write kernels fully gate on row_valid before
  landing (the sacrificial pad page absorbs any residual write);
- key becomes `{bucket, bucket, variant}` — always lattice-resident,
  zero mid-run instantiates; the graph cache SHRINKS (54 → ~10 keys).

Expected: ~53 ms submit-thread stalls gone plus their swap knock-on;
also removes a run-to-run variance source (which shapes miss is
phase-dependent).

**Iteration 8 build attempt — reverted with the constraint named.**
A first implementation (shared eligibility predicate + host-CSR
padding + row_valid pad memset) passed ctest 41/41 but HUNG the GPU at
100% on the first padded wave. Root cause, fully diagnosed: padding
only the HOST arrays leaves the DEVICE CSR rows beyond the real-R
boundary stale, and at the boundary `kvpp[R_real+1](stale) −
kvpp[R_real](real)` can go negative → unsigned wrap → the attention
kernel walks ~2^32 pages. "Stale device rows are bounded garbage" is
FALSE for CSR rows — differences across the pad boundary are
unbounded. The complete lever therefore requires coherent device-side
pad CSRs: re-upload the padded host CSRs for wire-geometry waves
(cheap, they exist) AND a small pad-fill extension in the
fixed-decode compose path for device-composed waves (kvpp continuation
is device-only knowledge there). Both pieces are specified; neither is
landable as a patch on the other. Reverted cleanly (predicate
extraction included — it ships with the complete lever).

### Iteration 9 — lever kept: graph-lattice padding, complete
(`7d2f54f2`)

The complete build per iteration 8's constraint: a pad-fill KERNEL
writes the pad lanes' device CSR rows coherently (page CSR continues
from the device-resident total — host-side copies of it are stale for
device-composed waves), padded host CSR copies feed the flashinfer
plan / TP broadcast / graph key, eligibility is one predicate shared
with the dispatcher, and the persistent inputs carry 16 rows of
structural slack so the kernel is in-bounds by construction.

- Solo padded-wave verification (every wave padded 3→4): completes,
  exact token counts. Padded vs unpadded outputs BITWISE-IDENTICAL.
- ctest 41/41; workspace green.
- Interleaved A/B, 4 pairs: **16,642 vs 16,128 median (+3.2%)**,
  3 of 4 pairs, best clean rep of the campaign (16,780).
- Clean ratio vs vLLM (18,765): **88.7%** (campaign start: ~80%).

Kept levers so far: per-instance close gating (iter 3, `9dcddec4`),
one-control-per-pass (iter 5, `59888f2d`), rotation-reaches-controls
(iter 6, `940be123`), graph-lattice padding (iter 9, `7d2f54f2`).

### Iteration 10 — census after padding, and the gate-1 decomposition

Fresh nsys census at `7d2f54f2` (under profiler load, tput 15,470):

- Distinct forward graphs **54 → 28** (steady 480×, warmup 129×, a
  handful of 6–9× stragglers remain — some shapes still escape
  padding; not yet worth the hunt).
- Device occupancy **0.816 → 0.867** despite profiler overhead;
  inter-graph idle mean 800 → 541 µs.
- Steady terms unchanged: graph p50 2,843 µs, cycle 3,148 µs,
  between-graph device work 234 µs.

**Gate-1 decomposition, now quantitative.** Instantaneous rates:
pie 64/3.148 ms = 20.3k tok/s; vLLM 64/3.230 ms = 19.8k. Harness
efficiency (harness ÷ instantaneous): pie 16.6/20.3 = **82%**, vLLM
18.8/19.8 = **95%**. The 110% gate (20.6k) therefore needs BOTH:

- efficiency 82% → ~95% — entirely the ramp/swap/join story, gated on
  the join-absorption design question (operator input still
  requested); at vLLM-level efficiency pie lands ~19.3k (103%);
- instantaneous headroom: cycle 3.148 → ~2.98 ms, i.e. the tail
  234 → ~85 µs. The tail breakdown at HEAD: the generated fused
  sampler `ptir_fused_86c6…` is **128.5 µs/wave** — a 64-lane greedy
  argmax over the 151k vocab whose memory traffic rooflines at
  ~19 µs (64×151k×2 B at ~1 TB/s), so the generated reduction runs
  ~6.7× off roofline. Settle/pull/commit are 21/17/7 µs — already
  lean. THE steady lever is the generated argmax/selection kernel's
  parallelization (improving the GENERATOR improves every program —
  universal and structural by construction).

Ranking for iteration 11:

1. Generated sampler kernel efficiency (128.5 → ~30 µs/wave, ~+3%
   aggregate and required for the gate-1 instantaneous half).
2. The join-absorption design question (the efficiency half — the
   single biggest unlock, operator input requested).
3. Chase the remaining off-lattice graph stragglers (28 → ~12 keys).
4. Gate-dimension harness work (TTFT fields, prefix-heavy and mixed
   presets, per-token p99).
3. Outside-fire overhead is only 41 ms — not worth a lever yet.

### Iteration 11 — generated argmax launch width (attribution before code)

Root cause of the 128.5 µs sampler wave, located by reading the
generator: the fused body kernel launches at
`fused_runtime.cuh` `cuLaunchKernel(fn, lane_count,1,1, 256,1,1)` —
64 blocks × 256 threads = 16,384 threads on a 128-SM card pulling
19.3 MB of logits. Memory-level parallelism is ~8× short of what the
bus needs; each thread serially strides 151k/256 ≈ 590 loads. The
256 is pinned in two places:

1. The hardcoded launch width (a magic number, never derived).
2. `ptir_fast_argmax` / `ptir_fast_argmax_intrinsic` reduce through
   `__shared__ …[256]` arrays indexed by `threadIdx.x` (blockDim > 256
   would overflow), with a log2(blockDim) `__syncthreads()` tree.

The greedy sampler emits `ptir_fast_argmax_intrinsic` (direct-argmax
analysis reads logits straight from the forward intrinsic), so both
pins sit exactly on the hot path.

Lever (one lever, two halves of the same constant): derive the launch
width per compiled function from
`CU_FUNC_ATTRIBUTE_MAX_THREADS_PER_BLOCK` (register-limited, queried
not tuned; rounded down to a power of two because the generated tree
reductions halve `blockDim.x`), and rewrite the fast-argmax block
reductions as the standard two-stage warp-shuffle form with
`shared[32]` warp slots so no generated code caps blockDim. The
shuffle idiom and the associativity argument are already proven in
`ptir_parallel_argmax`; `m1_argmax_combine` is a strict lexicographic
max with lowest-index tie-break, so any reduction tree shape is
bitwise-identical. Litmus: universal (every program shares the
generator and launcher), structural (no content, no op patterns),
no expressiveness change, nothing bypassed.

Predicted effect: sampler wave 128.5 → ~35 µs (4× more in-flight
loads), tail 234 → ~140 µs, cycle ~3.05 ms. Verdict criteria: the
kernel's own per-call time must drop (nsys solo check), demotions
unchanged, interleaved A/B tput non-negative.

Lesson caught by ctest, recorded so it is never re-derived: any
change to the emitted NVRTC source MUST bump
`kCudaGeneratedEmitterVersion` (17 → 18 here) — it is the disk-PTX
cache's invalidation key. The failure mode is nasty: stale PTX
compiled from the old source loads fine, then runs with the new
host-side launch parameters (old `shared[256]` indexing ×
1024-thread launch) and presents as `Invalid __shared__ write` /
illegal-memory-access under compute-sanitizer, i.e. it looks like a
kernel bug, not a cache bug. The derived launch width itself cannot
go stale: it is queried per loaded function
(`CU_FUNC_ATTRIBUTE_MAX_THREADS_PER_BLOCK`) at module-load time and
never persisted.

**Verdict: KEPT.** Gates:

- Correctness: greedy solo outputs bitwise-identical to E2
  (sha256[:16] `239c2329d59e4645` both engines); ctest 41/41;
  engine lib suite 307/307.
- Micro (attributed cost moved): sampler kernel
  `ptir_fused_86c6…` **128.5 → 35.3 µs/wave** (n=201, predicted
  ~35); the second per-wave fused kernel `f0697a…` now 28.2 µs.
- Macro, interleaved A/B (4 pairs vs E2): avg batch latency —
  the low-variance per-wave signal — F warm 6,154/6,183/6,203 µs
  vs E2 6,408/6,465/6,505/6,659 µs: **faster on every comparable
  run (−3.6 % to −5 %)**. Tput +0.9 % warm mean (F wins 2/3 warm
  pairs; within the ±5 % run variance — the latency signal is the
  verdict). Demotions unchanged (F 35–41 vs E2 32–38).
- A/B protocol note: pair 1's F run (12,380) paid the one-time
  cold NVRTC disk cache caused by the emitter-version bump —
  discarded as warmup, documented here. Future emitter-bump levers:
  do one throwaway warm-the-cache run before the A/B batch.

Solo-shaped nsys artifacts: `v6-campaign/iter11-F.{nsys-rep,sqlite}`;
engines `ab-engines/engine-F-argmax.so` (= new HEAD), A/B jsons
`ab11-{F,E2}-{1..4}.json`.

### Iteration 12 — make gate dimensions 2–5 measurable (attribution before code)

Gate 1 sits at ~89 % with its two remaining levers blocked or thin:
efficiency (82 → 95 %) awaits the operator's join-absorption answer,
and the residual tail (~63 µs fused + ~45 µs settle/pull) is worth
≲0.5 %. Dimensions 2–5 (TTFT, prefix-heavy, mixed-phase, per-token
p99) have NEVER been measured — the highest-information unilateral
move is making them measurable, then reading them.

Measurement design (comparison-hygiene notes inline):

- **TTFT vantage**: pie = client stamp on a `t0` session message the
  inferlet sends when the first sampled token reaches guest code;
  the clock starts at instance launch, so instantiation is included
  (honest — that's pie's weak spot, and it is the thing the
  join-absorption question affects). vLLM = per-request engine
  metrics (first_token_time − arrival_time) from offline generate.
  To kill the client-queueing asymmetry (pie's closed loop holds
  back request 65+, vLLM's scheduler queues them internally), the
  TTFT preset uses num_requests == concurrency == 64: every request
  starts at t=0 on both engines.
- **Per-token p99**: pie = in-guest drain timestamps per accepted
  token (`intertoken_us` vector in the Return envelope) — the guest
  IS the user for an inferlet. vLLM needs streamed tokens for the
  same signal; offline metrics don't carry it.
- **Prefix-heavy**: shared long prefix + short unique tails; pie
  runs with the prefix cache ON (not PIE_KV_CACHE_ROOTS_MAX=0),
  vLLM gets --prefix-caching.
- **Mixed-phase**: half prefill-heavy (long prompt, short output),
  half decode-heavy (short prompt, long output), same aggregate
  budget; the gate is "no cliff" in tput and per-token p99.

Plan: (1) inferlet `report_timing` + `t0` message + intertoken
vector; (2) pie_bench client stamps + TTFT/ITL summaries; (3) vLLM
metrics extraction (streaming fallback if offline metrics are
absent); (4) presets in run_text_compare; (5) first 3-run readings
of all four dimensions, recorded here.

Steps 1–3 landed (`0a583175`). vLLM notes: offline
`RequestOutput.metrics.first_token_latency` exists but per-token
times don't, and the `inter_token_latency_seconds` histogram's first
bucket is 10 ms — useless for a ~3 ms ITL. So --report-timing on
vllm_bench runs the AsyncLLM streaming engine with a closed-loop
client, the exact pie client vantage. Streaming vLLM tput ≈ offline
(18.6–18.7k vs 18.77k) — no material streaming penalty at this size.

**First 3-run readings (2026-07-16, engine F = HEAD 2066d2fa,
timing collection ON for both engines):**

Shape c64-o128 (256 requests, closed loop of 64 — the gate-1 shape):

| run | pie tput | vLLM tput | pie TTFT p50/p95 | vLLM p50/p95 | pie ITL p50/p99 | vLLM p50/p99 |
|-----|---------|-----------|------------------|--------------|-----------------|--------------|
| 1 | 16,981 | 18,607 | 772 / 1,456 ms | 18 / 22 ms | 3.08 / 13.4 ms | 3.19 / 4.8 ms |
| 2 | 17,703 | 18,710 | 722 / 1,427 ms | 17 / 20 ms | 3.01 / 10.5 ms | 3.19 / 4.0 ms |
| 3 | 16,723 | 18,718 | 774 / 1,529 ms | 17 / 21 ms | 3.02 / 13.5 ms | 3.19 / 4.1 ms |

Shape ttft-64 (num_requests == concurrency == 64, all launched at
t=0 — cold-join, no rolling arrivals):

| run | pie TTFT p50/p95 | vLLM TTFT p50/p95 | pie ITL p99 | vLLM ITL p99 |
|-----|------------------|-------------------|-------------|--------------|
| 1 | 70 / 85 ms | 20 / 23 ms | 9.2 ms | 4.2 ms |
| 2 | 67 / 77 ms | 19 / 23 ms | 8.2 ms | 3.8 ms |
| 3 | 59 / 83 ms | 19 / 23 ms | 9.9 ms | 3.9 ms |

Gate scoreboard after these readings:

1. **Decode tput**: pie 16.7–17.7k vs vLLM 18.6–18.7k = 89–95 %,
   gate needs 110 %. (Note: pie median improved to ~17.0k WITH
   timing overhead — iteration 11 is visible here.)
2. **TTFT**: FAILS, and the reading rewrites the attribution. The
   cold-join case (all at t=0) is 3.3× worse (59–70 vs 19–20 ms) —
   instantiation + ramp, bounded. But under ROLLING load the median
   is **722–774 ms vs 17 ms — a ~43× structural gap**: a request
   launched into a busy engine waits ~240 waves before its first
   token. vLLM absorbs a new request into the very next step. This
   is not a tail — it is the p50. It is almost certainly the same
   phenomenon as the 82 % harness efficiency (slots idle while a
   generation-length drains before joins land).
3. **Prefix-heavy**: still unmeasured (preset not built).
4. **Mixed-phase**: still unmeasured.
5. **ITL p99**: FAILS ~3× (10.5–13.5 vs 4.0–4.8 ms rolling;
   8.2–9.9 vs 3.8–4.2 cold) — but pie WINS ITL p50 (2.97–3.08 vs
   3.19 ms): the steady wave cadence is already better than vLLM's
   step time; only the tail (join/hold hiccups) loses.

Iteration-13 ranking (attribution to do BEFORE any lever): decompose
the 750 ms rolling-join TTFT with fire timing
(process_instantiated → forward_pass_bound → first wave containing
the lane → first commit). Whatever splits instantiation vs
barrier-wait vs prefill-scheduling decides both gate 2 and, in all
likelihood, the efficiency half of gate 1. The ITL p99 tail is
plausibly the same mechanism seen from the resident requests' side
(waves stretched while joins/prefills are absorbed). One
decomposition, three gates.

### Iteration 13 — rolling-join decomposition (attribution, in progress)

Fire-timing run at HEAD (`join-decomp.{out,json}`, tput 16,643 with
instrumentation; per-fire lifecycle on one µs clock). Steady-window
joins (processes 120–240 of 256), medians / p95:

| segment (per process) | p50 | p95 |
|---|---|---|
| instantiate | 3.2 ms | 17.5 ms |
| **instantiate→bind gap** | **457.8 ms** | 478.4 ms |
| bind (compile+register+driver) | 5.7 ms | 16.4 ms |
| bind→submit | 0.1 ms | 0.7 ms |
| submit→ready (queue) | 1.0 ms | 7.0 ms |
| ready→native complete (barrier wait) | 9.5 ms (≈3 waves) | 20.1 ms |
| TTFT (engine-side) | 483.9 ms | 501.1 ms |

The wave barrier is NOT the culprit: once the prefill pass is ready
it rides within ~3 waves (9.5 ms). The entire join cost sits in the
gap between instantiation finishing and the forward pass arriving to
bind — i.e., in the guest prologue (configure, tokenize, reserve,
channel setup) or a serialized runtime service it awaits.

Ruled out so far:

- **Control-slot starvation**: control occupancy is µs-scale
  (register_channels p50 0.10 ms, bind_instance 0.04 ms,
  close_channel ~0), control-to-control gaps p50 ≈ 0 — and ~90
  OTHER instances bind inside one victim's 442 ms window. The wait
  is per-process, not a shared-queue backlog.
- **Executor thread starvation**: rerun with --worker-threads 8 →
  gap_bind p50 448 ms, unchanged. Not CPU contention on the wasm
  executor.

Remaining suspects, in order: (a) working-set page-reserve
admission (`ws.reserve`) holding new instances until capacity frees
— endowment/oversubscription arithmetic, not wave mechanics; (b) a
serialized singleton service round-trip in the guest prologue
(tokenizer/chat-template/model-configure — the same actor found
serializing instantiation in iteration 7). Next probe: locate the
reserve/admission wait condition in the runtime and either find its
existing counter or add a fire-timing event for admission wait; a
64-endowment × 64-resident arithmetic check may already answer it.
Cold-join (ttft-64 shape) only pays ~40 ms for the same prologue —
whatever blocks is load-dependent, consistent with admission.

**Resolution — and a correction to the readings above.** Guest
prologue instrumentation (`prologue_us` in the bench inferlet,
segments [main_pre, tokenize, setup, reserve, build_submit]) pinned
the whole gap on ONE call: `ws.reserve` p50 459 ms; every other
segment ≈ 0. Reading the engine: `reserve` awaits
`ensure_execution_admitted` — the strict-admission semaphore
(`max_concurrent_processes`), whose permit releases the moment a
finishing process's main returns. Endowment size is irrelevant
(hence the endow16 null result). Then the real finding: pie_bench's
tput client launches ALL requests at t=0 — concurrency is enforced
ENGINE-side by admission. The 459 ms is FIFO queue wait under
submit-all load, by design, with the TTFT clock (correctly)
running from launch.

The vLLM streaming client I wrote, however, used a client-side
semaphore — it WITHHELD submission, so vLLM's TTFT clock excluded
exactly the queue wait pie's included. **The "43× rolling-join gap"
in the previous entry was my measurement asymmetry, not an engine
defect.** vllm_bench now submits all requests at t=0 (engine
max_num_seqs caps concurrency, mirroring pie). Symmetric rerun,
c64-o128:

- vLLM TTFT p50/p95: 650 / 1,291 ms (tput 18,767).
- pie TTFT p50/p95: 722–774 / 1,427–1,529 ms (from the 3-run table).
- Honest rolling TTFT gap: **~1.11–1.18×, tracking the tput ratio.**
  At matched throughput the queues match; gate 2 reduces to gate 1
  plus the cold-join constant (ttft-64 shape: 59–70 ms vs 19–20 ms,
  ≈ 45 ms absolute — instantiate 3 + bind 6 + queue/wave ~10 +
  spawn/linker ramp for the rest).
- ITL conclusion unchanged: p99 10.5–13.5 vs 4.9 ms (~2.5×), p50
  pie wins.

Iteration-14 ranking (one decomposition first): the ITL p99 tail —
what stretches ~1 % of waves to 10–13 ms? Prime suspect: prefill
absorption (a joining request's N-wide prefill rides a decode wave
→ off-lattice graph bucket / eager path → slow wave), which would
ALSO be the residual gate-1 efficiency loss (wave stretching plus
the ~16 ms per-slot join bubble ≈ the 82 vs 95 % harness-efficiency
gap). `scheduler_wave` events carry batch_size/tokens + phase
timings — correlate slow waves with mixed prefill+decode
composition before touching anything.

### Iteration 14 — ITL-tail attribution (from the join-decomp capture)

Prefill absorption REFUTED: prefill-carrying waves are FASTER than
pure-decode at the median (6.0 vs 7.9 ms dispatch→settle; that span
includes depth-3 pipelining, so cadence must be read as
settle-to-settle). Settle-to-settle: p50 3.03 ms, p95 6.25,
p99 13.96, max 55.9 ms. The slowest gaps split into two causes:

1. **Cohort-turnover churn (dominant).** The worst gaps (56, 21,
   18, 16, 14 ms, at t≈0.9–1.4 s) coincide with instantiation
   BURSTS — 13–51 wasm instantiations inside the gap — plus prefill
   floods (waves of 45–59 lanes carrying 280–510 tokens). During
   bursts the scheduler's own submit time triples (3.0–3.2 ms vs
   0.65 typical): instantiation work (~3 ms CPU each, serialized on
   the linker actor) competes with the submit path. Submit-all +
   admission=64 makes completions cohort-synchronized, so churn
   arrives in spikes; each request crosses ~3 turnovers in its
   lifetime → ~1 % of its tokens see a stretched gap. That IS the
   ITL p99.
2. A smaller population of stretched gaps with ZERO instantiations
   near the run tail (bs 45–59, inflight 5.3–7.5 ms vs ~3 typical)
   — shrinking-cohort waves with prefill catch-up; secondary.

Candidate lever (next iteration, NOT yet implemented): take wasm
instantiation off the scheduler/submit thread's runtime (dedicated
lower-priority pool), so turnover bursts cannot stretch wave
submission — universal, structural, no policy change. The prefill
flood half may need nothing: those waves are already fast; it is
the CPU contention that stretches cadence. Re-measure ITL p99 and
gate-1 tput after isolating instantiation.

**Refinement (cuda_submit section breakdown).** The slow-submit
population is `descriptor_resolve`: 1.4–4.8 ms on
membership-change waves vs 0.02 ms on repeat waves (200×). Cause
located in `resolve_descriptors` (dispatch.cu): the
device-composed TEMPLATE fast path requires (a) lane count exactly
on the graph lattice and (b) EVERY lane DECODE_ENVELOPE — one
prefill lane or an off-lattice count (both guaranteed at cohort
turnover) drops the whole wave to the general path, which
pack-reads every device-geometry lane's descriptor channels back
to host. And that readback rides `staged->stream` — THE MAIN
COMPUTE STREAM — so it serializes behind the previous wave's
forward kernels; the 1.4–4.8 ms is mostly stream wait, not CPU.

The ITL p99 tail therefore decomposes into three causes:
1. Genuinely bigger mixed waves (400–500-token prefill floods ride
   one wave; inflight 5–7.5 ms vs ~1.6). vLLM smooths this with
   chunked prefill (its max_num_batched_tokens caps per-step
   prefill). A per-wave prefill-token cap is a SCHEDULING POLICY
   question — added to the operator list, not landed unilaterally.
2. The descriptor-resolve stream-serialization cliff (engine
   defect, my lever): move the descriptor readback to a dedicated
   side stream ordered by an event on the producing epilogue (the
   prior wave's generated stage wrote those channels), instead of
   whole-stream FIFO. Universal, structural, no policy change.
   A full per-lane template generalization (mixing device-resident
   and host CSRs in one composed batch) is the bigger prize but
   reopens the iter-8 stale-CSR minefield — not attempted yet.
3. Instantiation-burst CPU interference (mixed evidence; the
   isolation lever above stays queued behind 2).

Iteration-15 lever = (2), verdict criteria: descriptor_resolve_us
p95 on membership-change waves must drop toward CPU cost (~0.1 ms),
ITL p99 toward ~7 ms, tput non-negative, ctest 41 green, solo
padded-wave bitwise check before A/B.

### Iteration 15 — delete the template's exact-lattice guard (KEPT)

Reading the side-stream idea further showed the readback wait is
INTRINSIC for loop-carried device state (wave N's geometry is final
only after wave N−1's epilogue — the last kernel), so overlapping
the readback buys nothing; the fast path must be to not read back
at all. The device-composed template already does that — and its
`graph_bucket != n_prog` guard predates iteration 9's graph-lattice
padding, which pads any R to its bucket ON DEVICE
(`k_graph_pad_rows`, device CSR continuation). `enqueue_fixed_decode`
itself accepts any lane count ≤ 512. The guard was stale: DELETED
(one condition in `try_device_composed_template`, dispatch.cu).

Gates: ctest 41/41; solo off-lattice runs at 7 and 47 lanes clean,
first-request sha `239c2329d59e4645` (bitwise-identical to E2/F).
Micro-verdict (instrumented run vs the F-baseline capture):
off-lattice pure-decode waves' descriptor_resolve p50 0.10→0.05 ms,
p95 **4.53 → 2.00 ms**; on-lattice unchanged (0.02/0.06). Residual
2 ms p95 = off-lattice waves still failing OTHER template
preconditions (mixed membership/port shapes) — the per-lane
generalization remains the bigger prize (and the iter-8 minefield).
Macro: tput G 16,794/16,871/15,839 vs F 16,918/16,657/16,345 —
within run variance (G −0.8 % mean, wins 1/3 pairs); ITL p99 noisy
both ways (its dominant causes — prefill floods, instantiation
bursts — are untouched by this lever). Kept as a deletion whose
attributed cost moved; engine variant `engine-G-lattice.so`.
Litmus: deletion-over-bypass by construction; universal (any
all-decode membership); structural; expressiveness unchanged.

Measurement pitfalls found (recorded so they are never re-derived):

- The 3.8k `cudaFreeHost`/3.7k `cudaHostAlloc` "storms" in the nsys
  API table are **CUPTI's own activity-buffer churn** — an LD_PRELOAD
  interposer (scratchpad `v6-campaign/pinshim/`) sees ~zero pinned
  calls in identical un-profiled runs, with or without fire timing.
  Never attribute host-API costs from an nsys capture without
  cross-checking un-profiled.
- Comparison hygiene: `run_text_compare --collect-fire-timing` runs
  pie WITH instrumentation while vLLM runs clean. The gate runs must
  use `--no-collect-fire-timing` for both; attribution runs keep it
  and accept the overhead.

### Iteration 16 — gate-3 (prefix-heavy) first reading: pie loses 43–64 %

Preset built: `--shared-prefix-words 400` (plain single-token filler
— numbered filler tokenized at ~3.7 tok/word and blew the 512-row
prefill limit; lesson recorded) → ~447-token prompts, ~410 shared.
3 interleaved reps, c64-o128, pie root cache ON (no
PIE_KV_CACHE_ROOTS_MAX=0), vLLM --prefix-caching:

| rep | pie tput | vLLM tput | pie ITL p99/max | vLLM ITL p99/max | pie stragglers |
|-----|----------|-----------|-----------------|------------------|----------------|
| 1 | 5,855 | 13,600 | 48.4 / 1,177 ms | 7.1 / 7.6 ms | 139 |
| 2 | 8,695 | 13,604 | 46.2 / 183 ms | 7.1 / 7.2 ms | 115 |
| 3 | 8,403 | 13,543 | 29.6 / 203 ms | 7.1 / 7.4 ms | 129 |

pie = 43–64 % of vLLM with huge cross-rep variance and second-scale
ITL spikes. Diagnosis (to verify next): page-pool thrash. Without
prefix dedupe the shape needs 64 × ⌈(447+129)/16⌉ ≈ 2,304 pages
against the 2,048-page default pool — reserves stall mid-run,
waves shrink, stragglers fire (115–139 vs 30–42 on the standard
shape). Either the RV-1 root cache is not sharing for this
inferlet's fresh-prefill path (engine-side roots may need the
inferlet to import a cached context rather than embed from
scratch), or it is not engaging at all. Next actions: (1) find the
engine's root-cache hit counters and export them through
model_status → bench json; (2) if the cache requires inferlet
cooperation, that is a real product gap for gate 3 — the operating
prompt's "prefix-heavy wins" gate presumes transparent reuse;
raise to the operator with the counter evidence; (3) check pool
sizing fairness (pie --kv-pages 2048 vs vLLM's gpu-mem fraction) —
with working dedupe 2,048 pages suffice (~740 needed), so dedupe is
the crux, not the pool.

Also landed: `--mixed-phase` preset plumbing in the harness
(per-request max_tokens via `request_max_tokens`; long/short
alternation) — pie_bench/vllm_bench wiring still pending, gate-4
readings after gate-3's diagnosis resolves.

**Iteration 16 diagnosis, part 2.** Pool-size theory insufficient:
--kv-pages 8192 (memory-parity with vLLM's fraction) still lands at
7,748 tok/s. Then the sharp discriminator — sequential c1/n8
prefix-heavy, roots ON vs OFF: **ON = 1,387 ms/request, OFF =
361 ms/request (3.8× SLOWER with the cache)**. The graft is not
merely failing to help; the graft/continuation path itself costs
~1 s per request. (Also corrected: match_prefix IS wired into the
prefill path — fire.rs:774 with full pass trim; the kv.rs doc
comment claiming "store tests only" is stale.) Prime suspect: the
trimmed continuation fire (committed=400, new≈47) falls out of the
device envelope class into the Host class (the task-#13 pattern),
or the retained-root release path forces per-request
canonicalization work. Next: fire-timing + class attribution on the
sequential graft run; this is THE gate-3 blocker and an engine bug,
not a harness artifact.

**Iteration 16, part 3 — RETRACTION and the real gate-3 picture.**
The "graft path is 3.8× slower" conclusion in part 2 was WRONG — it
came from a single run, violating the campaign's own 3-run rule.
Repeated alternating discriminators (2× each): roots ON 337–347 ms
per request, OFF 361–370 ms — the graft consistently HELPS
sequentially, saving ≈ the full prefill compute (~25 ms). The
1,387 ms run was a one-off anomaly (unreproduced; suspect transient
box state). Lesson re-recorded: no verdicts from n=1, even for
"obvious" discriminators.

The real c64 picture (instrumented, 8192 pages, warm roots from
warmup): prefill-carrying waves show **52.8k prefill tokens vs 114k
(no graft) / 12.6k (perfect graft)** — ~103 of 256 requests
prefill FULL despite roots existing from warmup, i.e. a ~40 % miss
rate under concurrency (sequential hit rate ≈ 100 %). tput 8.7k vs
vLLM 13.6k. Even at perfect graft, ideal pie ≈ ~11.7k on this
shape: gate 3 stacks the gate-1 decode gap (17k vs 18.7k at c64)
on top of the miss rate and vLLM's chunked prefill scheduling.

Gate-3 lever queue, in order:
1. Attribute the concurrent-miss population (why ~40 % of probes
   miss with warm roots — race on root publication at release vs
   probe time? adoption contention on the store mutex? eligibility
   gate failing under concurrent shapes?). Fire-side counter needed:
   export graft hit/miss/adopted-pages through model_status.
2. The gate-1 decode gap (shared with gate 1's remaining levers).
3. Prefill chunking (operator policy question, already raised).

**Iteration 16, part 4 — the miss population is a reclaim
oscillation.** New `prefix_graft` fire-timing event (fire.rs, emits
outcome/pages/embed per canonical-prefill probe; engine
`engine-H-graftev.so`). c64/8192-page census: 258 probes = 132 hit
(all adopting exactly 27 pages) / 126 miss / 0 unverified / 0
ineligible — eligibility and verification are NOT the problem.
Bucketed by prefill order the outcomes alternate in BLOCKS:
0–31 mostly miss, 32–63 ALL hit, 64–95 ALL miss (29/32), then
alternating hit/miss runs. Mechanism:

- Rung 1 of the contention ladder (`drop_unused_cache_leases`) is
  ALL-OR-NOTHING: any pressure moment drops every unreachable root,
  including the hot shared prefix.
- Pressure is SELF-INFLICTED: each missed prefill computes an
  independent 27-page copy of the prefix, and its release retains
  that copy as another ~36-page root. At 256-root FIFO cap that is
  up to ~9k retained pages against the 8,192 pool → rung 1 fires →
  all roots (hot prefix included) drop → the next cohort misses →
  more independent copies → oscillation. Sequential mode never
  builds pressure, hence 100 % hits.

Lever candidates (design next, ONE at a time):
1. Retention dedupe: releasing a path whose full-page prefix is
   already indexed should not retain duplicate physical pages
   (adopt-on-release, or drop the redundant copy) — removes the
   pressure amplifier at its source.
2. Rung-1 partial reclaim (LRU / recently-adopted protection)
   instead of drop-everything — memory POLICY, flag for operator
   review alongside the join-absorption and chunked-prefill
   questions.
Block 0–31's ~22 misses (warm warmup roots, no pressure yet) remain
unattributed — possibly a publication race at release vs the first
concurrent probe burst; attribute before trusting any lever.

**Iteration 16, part 5 — the misses are PIN rejections, not index
decay.** CAS diagnostics (`cas_prune` / `cas_blocked` events,
engine `engine-H2-casdiag.so`): zero prunes — the split/compaction
hypothesis is refuted, the index stays valid. Instead 3,456
`cas_blocked` events, ALL `(resident=true, pinned=true)` ≈ 27
blocked boundary probes × 130 missed prefills. Mechanism:

- `lookup_cached_page` rejects a valid, RESIDENT page if its
  location is pinned (swap-safety guard).
- Pins come from `pin_working_sets` (suspend/resume swap paths
  only), which pins the terminal and `page_location_pinned` expands
  to the FULL ANCHOR PATH — so suspending ONE working set pins the
  shared 27-page prefix for everyone, even though the swap is
  actually moving only that suspendee's unique tail pages.
- Under this shape the contention orchestrator's swap activity is
  near-continuous (pressure from miss-copies again), so the shared
  prefix is pinned at almost every probe → 50 % miss rate.

Lever candidate (iteration 17): make the pin set PRECISE — pin the
actual swap-target page locations instead of whole anchor paths
(pin_working_sets currently over-approximates by terminal). A
resident page not being moved must stay adoptable. Structural (no
policy change), universal, and it breaks the two-defect interaction
(pin-miss → independent copies → pressure → more swaps → more
pins). Verify with the same census: cas_blocked ≈ 0, hit rate
→ ~100 %, then the 3-run gate-3 reading.

### Iteration 17 — precise swap pins (KEPT): gate 3 flips to a win

Lever: `page_location_pinned` — whose only consumer is prefix
adoption — now consults a PRECISE set of the page locations a
suspend/restore transaction is actually replacing
(`swap_locations`, counted for overlap), instead of expanding every
pinned terminal's full anchor path. Terminal pins keep their
collection-anchor role untouched; all six commit/abort exits unpin
symmetrically. A resident page not being moved stays adoptable even
while a working set sharing its path is mid-swap.

Verification chain:
- Census (instrumented, c64/8192): probes 256 hit / 2 miss (the two
  warmup prefills — correct, no roots yet), cas_blocked 0, prefill
  mass 52.8k → **4.9k tokens**, tput 8,290 → 13,333 (+61 % with
  instrumentation on).
- Correctness: graft-on vs graft-off outputs bitwise-identical
  (sha `28935ae4ee4399e0`, temp 0); engine lib 307/307.
- **Official gate-3 reading (3 interleaved clean runs)**:
  pie 14,157 / 13,154 / 14,060 vs vLLM 13,549 / 13,553 / 13,574 —
  median **103.7 %, pie wins 2/3 runs** (was 43–64 %). ITL p50 pie
  wins (3.53–3.59 vs 4.54–4.56 ms); ITL p99 still loses (15–20 vs
  7 ms — the known tail, shared with gate 5); TTFT p95 within
  4–9 % (tracks the queue/tput ratio).
- Standard-shape regression pair: I 17,518 vs G 16,154 — no
  regression (single pair; the +8 % is within documented
  cross-batch drift, not claimed).

Litmus: universal (any inferlet's adoption benefits); structural
(swap-target locations are wire-level facts, no content); the fix
REPLACES an over-approximation with the exact set (deletion-over-
bypass in spirit — the coarse path-expansion check is gone);
expressiveness unchanged. Engine `engine-I-precisepin.so`.

Gate-3 remaining: the ITL p99 tail (15–20 ms — cohort churn +
prefill floods, same causes as gate 5; chunked-prefill policy
question still with the operator), and turning 2/3 into 3
consecutive wins once the tail narrows.

### Iterations 18–19 — close-leave demotion fix (KEPT) and gate 4 WON

**Operator directive (2026-07-17)**: ordinary text-completion must
see ZERO straggler demotions — inferlets submit passes upfront;
demotions are self-inflicted engine behavior. This resolves the
join-absorption design question in favor of "never await a pipeline
that has nothing coming".

**Iteration 18 — leave the quorum at close declaration** (`55ac1dca`,
engine `engine-J-closeleave.so`). Attribution: single-cohort runs
show 6–7 straggler fires vs rolling 29 ≈ 4 cohorts × 7 — demotions
track request completion. After a request's last fire the process
stayed in the wait-set through its drain/close/teardown tail
(~3 runahead waves + guest epilogue), holding every wave to the 6 ms
window. `pipeline_close`/`pipeline_drop` now broadcast a quorum-only
`LeaveKind::Close` (nothing rejected, not marked departed; implicit
rejoin on next submit). Verdict: straggler_fires 36/41 → **20/24**
(~45 % down), solo sha identical (`239c2329d59e4645`), tput
non-negative (17,429/17,252 vs 17,434/16,926 — standard shape now at
the campaign's best, ~93 % of vLLM). KEPT. The residual ~20 is the
JOIN-side window (first pass behind bind/prepare controls while the
6 ms window runs) — next lever, same directive: do not await a
pipeline until its first pass is dispatchable.

**Gate 4 first official reading — WON 3/3** (mixed-phase preset,
alternating 435-prompt/16-out and 34-prompt/128-out, prefix caching
off both sides; vllm_bench import fix `9dc3b865`):

| rep | pie tput | vLLM tput | pie ITL p50/p99 | vLLM ITL p50/p99 |
|-----|----------|-----------|------------------|-------------------|
| 1 | 11,065 | 10,667 | 3.67 / 18.6 ms | 3.71 / 11.5 ms |
| 2 | 11,074 | 10,670 | 3.59 / 16.2 ms | 3.72 / 11.6 ms |
| 3 | 11,025 | 10,669 | 3.68 / 14.8 ms | 3.71 / 11.5 ms |

pie +3.4–3.8 % on every run with tight spread; ITL p50 won; the p99
tail is ~1.4× worse (not a cliff, but the shared gate-3/4/5 tail).
An earlier rep on engine I (6,749 with a 555 ms stall) did not
reproduce on J across 3 runs — likely the close-window demotion
cascade this iteration removed; noted, not further chased.

Scoreboard after 19 iterations: gate 1 ~93 %, gate 2 ≈ gate 1 +
45 ms cold-join, gate 3 WON (median 103.7 %), gate 4 WON (3/3,
+3.4–3.8 %), gate 5 p50 won / p99 ~1.4–2.5× behind. The p99 tail is
now THE cross-cutting blocker for gates 3/4/5.

### Iteration 20 — delete the early quorum join (KEPT)

The join-side half of the zero-demotions directive: launches needing
prelaunch joined the wait-set at submit (worker.rs Launch receipt),
sitting "missing" through bind/prepare longer than the 6 ms window.
Deleted — a pipeline is awaited only once its first pass is
launch-ready (the readiness credit creates the entry; resident
pipelines' semantics unchanged). Engine `engine-K-nojoin.so`.

Verdict: sha identical; tput K wins both interleaved pairs
(17,644/16,322 vs 17,150/16,217); ITL p99 improves both pairs
(10.9/13.5 vs 14.0/15.7 ms). straggler_fires 15/22 vs 21/23 — down
but NOT ~0: with both structural windows (close tail, join window)
gone, the residual ~15–20 is p99.9 guest-scheduling jitter — a
resident pipeline whose next submit occasionally slips past the
window under 64-way load. That is the demotion mechanism doing its
designed job on a genuinely late guest; pushing it to literal zero
means holding waves longer and trading ITL. Reported to the
operator as the honest end-state of the directive: structural
demotions eliminated, jitter demotions remain (~0.05 % of fires),
demoted pipelines re-promote on next participation.

Standard-shape best now 17,644 (≈94 % of vLLM); ITL p99 at 10.9 ms
best-recorded. The tail continues to narrow with each demotion fix.

### Iteration 21 — demotion census: the demoted are CREDITED (attribution)

Operator challenge: with upfront submission, why any demotions?
The `straggler_demotion` event (engine `engine-L-demoev.so`) answers
with a twist neither hypothesis predicted. Standard c64 run, 25
straggler waves, 474 demoted pids:

| state at demotion | count |
|---|---|
| in_flight=0, ready=1 | 185 |
| in_flight=0, ready=3 | 113 |
| in_flight=0, ready=2 | 104 |
| in_flight=0, ready=0 | 71 |
| in_flight=1, ready=0 | 1 |

**85 % of demoted pipelines HELD readiness credits.** Not guest
lateness (ready≥1 = the fire is prepared and queued), not
settle-gating (in_flight=0). The missing-filter counts any pipeline
outside the CANDIDATE batch as missing regardless of credits (the
deliberate "credits behind a control/preparation barrier cannot
satisfy quorum" rule) — so when the dispatcher cannot build their
queued fires into the current batch, the window expires, the wave
fires at HALF fleet (batch p50 = 32 of 64), and the blocked
pipelines get demoted for the engine's own scheduling backlog.
The inferlet is exonerated.

Next attribution (before any lever): WHY are credited fires absent
from the candidate batch at these moments — control-slot ordering
(closes/binds interleaving at turnover), per-instance ordering
behind a queued control, or batch-builder composition limits. The
candidate set is built in the worker's dispatch pass; instrument or
inspect the exclusion reason for one straggler wave's absentees.
The eventual fix likely either unblocks the fires (scheduling) or
stops punishing credited pipelines (they are not stragglers; they
are backlog). The ready=0 minority (71) is the true jitter tail.

### Iteration 22 — candidate-preview cutoff: lever REFUTED as implemented

The one-line cause of the credited demotions is confirmed —
`peek_launch_batch` breaks at the first non-Launch queue item, so
one control hides every credited launch behind it from the quorum —
but the naive fix (preview skips pipe-concurrent items) DEADLOCKS:
scheduler stalls 70+ s with wave_ready pipelines and nothing firing
(std4-M-1, backstop dumps captured). The preview and the actual
batch BUILDER must agree exactly (the RV-20 mirror rule): letting
the preview see fires the builder still breaks on creates a
decide/dispatch mismatch the wave logic cannot resolve. Reverted
(`git revert`, engine-L restored); solo sha had passed, the
deadlock appeared only under full load — the solo-first protocol
caught nothing here, the 600 s timeout did.

The REAL fix must move BOTH sides: either the batch builder also
reaches launches past pipe-concurrent controls (then the preview
mirror is honest), or the missing-filter stops counting
credited-but-unbuildable pipelines as demotable (they are backlog,
not stragglers — but that alone keeps the half-fleet waves).
Next iteration takes the builder side: make dispatch's launch
gather rotate past queued controls the same way the preview wanted
to, THEN re-apply the preview change so both see the same set.

### Iteration 23 — two-sided gather past non-ordering queue items (KEPT)

The re-attempt after iteration 22's deadlock, moving BOTH sides
together (engine `engine-M3-barrier.so`):

- `lifecycle_control` hoisted to an associated fn: registers, binds,
  closes never order against a QUEUED launch (a fire can only be
  submitted after its own bind returned to the guest).
- `dispatch_launch_batch`'s gather and `peek_launch_batch`'s preview
  now share one rule: skip lifecycle controls outright; skip
  Prepare/PreLaunchCopy items while BARRIERING their
  instance/pipeline (later launches of the same lane defer — the
  mixed prepared/direct-fire ordering hole); stop at pool resizes
  and state copies. Preview mirrors gather exactly (the RV-20 rule
  that iteration 22 violated).

Verdict:
- No deadlock (solo + 3 full-load runs clean); sha
  `239c2329d59e4645` unchanged; engine lib 307/307.
- Demotion census: demoted pids 495 → **126 (−75 %)**; credited
  demotions 321 → 71; straggler-wave batch p50 20 → 50; true-jitter
  (ready=0) 55.
- Interleaved A/B vs L: tput non-negative (16,615/16,211 vs
  16,470/16,180); **ITL p99 10.5/11.4 vs 13.9/14.6 ms** — a
  consistent ~3 ms tail cut, the largest single gate-5 improvement
  so far.

Residual 71 credited demotions, next attribution: (a) grouping
rejections — fires that do not compose with the current batch
(mask-solo, geometry class, capacity) are excluded and their
pipelines demoted; (b) barriered launches behind their own
pipeline's in-progress preparation when the prepare thread backs up
at turnover. Both are engine-schedulable work, so the same
"backlog, not stragglers" argument applies; whether to exempt them
from demotion (vs unblocking) is the next iteration's question.

### Iteration 24 — grace window for credited backlog (KEPT)

A pipeline whose fire is credited-and-queued has ARRIVED; only batch
composition excludes it. Demoting it on first window expiry punished
backlog as if absent. `PipelineWaveState.straggler_grace`: first
expiry while credited → grace (still missing, not demoted); second
consecutive expiry → demote (anti-stall preserved); participation
clears. New policy test `credited_backlog_gets_one_grace_window_
before_demotion` (engine lib 308/308). Verdict: solo sha unchanged;
interleaved A/B vs M3: tput +2.3 %/+1.8 % (16,637/16,036 vs
16,271/15,757), ITL p99 mixed within variance. Engine
`engine-N-grace.so`. The demotion-attribution arc that began with
the operator's challenge closes here: close-tail leave, join-ready
gating, two-sided gather, and backlog grace — demotions now
structural-zero for arrived work, with only composition conflicts
(second expiry) and true jitter remaining.

### Iteration 25 — fresh gate-1 reading at HEAD (honesty correction)

Official 3 interleaved pairs, engine N: pie 16,480/16,280/16,045 vs
vLLM 18,770/18,799/18,805 — **same-batch median ratio 86.6 %**.
Correction to earlier "~94 %" claims: those compared pie's BEST
batch (±5 % cross-batch variance) against vLLM's stable number
(±0.3 %); only same-batch ratios are honest. pie's own variance is
itself a finding — identical code spans 16.0–17.6k across batches.
pie WINS steady ITL p50 (3.01–3.04 vs 3.19–3.21 ms): the per-wave
cadence is faster than vLLM's step, so the whole 13 % deficit is
efficiency (join bubbles ~4 %, turnover stretching + ramp ~8 %,
variance). TTFT p95 1,551–1,588 vs 1,279–1,293 ms tracks the ratio.
Next attribution: the per-join bind cost (forward_pass_bound p50
5.7 ms, dominated by program_register_us ≈ 3.5 ms — per-INSTANCE
registration of an identical program, 256×  per run).

**Iteration 25, part 2 — bind-cost attribution.** Steady-bind
breakdown (n=496): program_register 0.00 ms p50 (the hash cache
works — the earlier 3.5 ms claim was the FIRST bind's real
registration; single-sample error, corrected), channel_register
3.64 ms, driver_bind 3.22 ms. Isolated binds round-trip in ~1.1 ms
(queue 0.97 + occupancy 0.1 + guest-resume ~0); the p50 gap is the
TURNOVER CONVOY: ~50 joining instances × 2 sequential controls
each, serialized through the one-control-per-pass slot. Ranked
levers for the remaining gate-1 efficiency deficit (~13 %):

1. Merge register_channels + bind_instance into one bind control
   (halves the convoy and the per-join round trips; ~+0.5 % tput,
   −3 ms cold-join TTFT). Moderate plumbing, low risk.
2. Turnover wave stretching (~8 % — the dominant term): half is
   prefill floods (CHUNKING — operator policy question, still
   open); half is instantiation-burst CPU competing with the
   submit path under the powersave governor (pie must win without
   box tuning — so the lever is smoothing/isolating instantiation
   work, previously sketched in iteration 14).
3. pie's ±5 % cross-batch variance (vLLM: ±0.3 %) — likely the
   same turnover dynamics; measure after 1–2.

Open operator questions (blocking their halves): prefill chunking;
literal-zero demotions (composition conflicts + jitter remain).

### Iteration 26 — one register+bind control per join (KEPT)

Lever 1 from the iteration-25 queue. The two per-join controls
merge into `RegisterChannelsBind` (registration → program → bind in
ONE dispatch, all-or-nothing rollback). Discovery en route: the
driver REQUIRES the instance's channels registered before the
program (status −5 otherwise), so program registration rides inside
the combined control on cache miss (`Option<ProgramRegistration>`;
the handle keeps the hash cache and passes the cached id in the
bind plan otherwise). Combined control classified lifecycle/
pipe-concurrent everywhere the separates were — critically
including the iteration-23 gather/preview skip sets.

Verdict (interleaved pairs O vs N, fire timing on both): tput
+0.4 %/+1.7 %; bind p50 6.85/6.53 → 5.89/6.33 ms; **bind p95
21.8/18.9 → 13.5/11.5 ms (−38 % — the turnover convoy tail, as
attributed)**; straggler_fires 18/22 → 13/11; sha
`239c2329d59e4645` unchanged; engine lib 308/308. Engine
`engine-O-bindmerge.so`.

### Iteration 27 — turnover-burst re-attribution at HEAD (in progress)

The iteration-14 correlation HOLDS at HEAD (std7-O-1 capture): the
worst settle-to-settle gaps (44/40/37/23 ms) coincide with
instantiation bursts (64/36/43/16 inside the gap); the cadence tail
past p95 is ~7 % of the run — the dominant remaining gate-1 term.
Narrowing done this pass:

- wasmtime POOLING ALLOCATOR is configured (bootstrap.rs
  init_wasmtime) — wasm linear-memory mmap churn acquitted.
- Instantiation already SERIALIZES through the singleton linker
  actor — the burst is not parallel instantiation CPU; it is the
  actor grinding ~40 queued instantiations back-to-back (~150 ms of
  continuous CPU on one tokio worker) PLUS the fresh guest mains
  (tokenize/prologue) fanning out across the runtime while 64
  resident guests drain every wave.
- No custom global allocator (glibc malloc) — allocator contention
  between guest fan-out and the submit path remains a suspect.

Candidate designs (pick after one more instrumented look at WHICH
CPU coincides with the stretched waves): (a) spread the linker
actor's queue — yield between instantiations so the actor never
monopolizes a worker for 150 ms; (b) global allocator swap
(mimalloc) — universal, helps the fan-out and submit path alike;
(c) cap concurrent prewarm below the 64-wide thundering herd
(needs a derivation, weakest). The prefill-chunking half of the
turnover tail remains blocked on the operator.

**Iteration 27 verdict — worker-pool derivation REFUTED (null).**
Five interleaved pairs of 8-vs-32 tokio workers (two via the bench
flag, three via a changed default): 8 wins 3, 32 wins 2; means
16,570 vs 16,446 tok/s (+0.75 %, inside the ±5 % band); ITL p99
means 12.4 vs 12.0 ms (slightly favoring 32). The first batch's
+6.0 % pair was drift — the third time this campaign a 2-pair signal
evaporated at n=5. Default reverted. Negative knowledge banked:
turnover-burst interference is NOT core-count contention; the
remaining suspects are the singleton linker actor's serialized
~150 ms grind (pool size cannot help a single task), the powersave
governor's clock ramp on bursty load (out of scope by operator
rule), and genuinely bigger mixed waves (chunking — operator).
Next: instrument the linker actor's grind windows directly
(instantiate queue depth + per-item time already emitted) and
correlate stretched waves against grind-active vs grind-idle;
if grind-active dominates, the lever is yielding/spreading the
actor's queue, not thread counts.

**Iteration 27 conclusion — the vacuum is real, two levers null.**
The "stretched cadence gaps" are NOT stalls: they are 40–150 ms
windows of SMALL waves (bs 1–31) while a finished cohort's ~50
replacement lanes crawl through the refill chain — a lane VACUUM.
This one mechanism plausibly underlies the efficiency gap
(82 vs 95 % — vLLM's continuous batching has no vacuum), pie's ±5 %
variance (cohort phase alignment), and part of the ITL tail. Two
levers tested against it, both NULL at n≥2 pairs and reverted:
worker-pool size (5 pairs, +0.75 % mean — not core contention) and
contiguous lifecycle-control drain (bind p50 barely moved; the
iteration-26 merge had already thinned the convoy below relevance).
Also corrected: process_instantiated events include ACTOR QUEUE
WAIT (mean 14 ms vs ~1–3 ms work), and the next cohort DOES
pre-instantiate during the previous one (prewarm works; the
turnover instantiation storms are cohort N+2's prewarm, not the
refill path). Remaining refill-chain suspects, in dependency order:
admission release → reserve return → prologue → prefill-wave
FORMATION (a fresh cohort's 50 prefills must gather into waves
through cold-hold/quorum machinery designed for steady state).
The benchmark's cohort synchronization is itself an artifact of
submit-all + uniform max_tokens — real serving arrivals are
staggered; NOTE for the operator: gate-1's shape makes the vacuum
maximally punishing, and chunked-prefill (still open) is also the
standard cure for refill smoothing.

### Iteration 28 — join-control queue priority: REFUTED (revealing)

Lever: join controls (registers/binds) insert ahead of queued
launches at receipt — they never order against a queued launch and
each waits ~3 ms behind a full wave's batch. Micro-verdict was a
3× WIN (bind p50 5.3 → 1.7/2.5 ms, p95 12.2/10.1 → 6.6/8.9) — and
tput REGRESSED both interleaved pairs (16,313/15,730 vs
16,895/16,006; ITL p99 also slightly worse). Cause: every jumped
control preempts the resident wave's launch dispatch by a pass
cycle; at turnover 50 jumps stretch the cadence residents see.
REVERTED. The refill avenue's conclusion: iteration 26's merge was
the win; join latency below ~5 ms trades AGAINST wave cadence —
per-slot refill is already overlapped, so the remaining vacuum cost
is the ADMISSION-RELEASE SPREAD (the previous cohort's finish
stagger), which no queue ordering can compress. That spread is
intrinsic to the closed-cohort benchmark shape; the standard cure
(chunked prefill / staggered admission smoothing) remains the open
operator question. The echo of iteration 4's lesson is recorded:
control-vs-launch priority is a knife's edge in both directions.

### Iteration 29 — demotion measures idleness, not deadline (KEPT): demotions → ~1/run

Operator re-challenge answered with the true root cause. Census
decomposition of the residual (0,0) demotions: ALL 135 mid-run
cases had **gap-since-last-settle = 0.0 ms** — pipelines demoted at
the exact instant their own wave retired, resubmitting 0.08–15 ms
later. The wave window measures age from the wave's GATHER START,
but under depth-3 run-ahead a wave gathers across ~2–3 cadences —
a pipeline whose settle lands late in the gather meets an
already-expired window at its natural replenish moment. Zero grace
by construction; the semantics predate pipelining. The inferlet was
never at fault.

Fix (quorum.rs): `PipelineWaveState.last_activity` stamped on
credit arrival and on each of its fires' retirement; the demotion
branch punishes only pipelines idle a FULL window measured from
their own last activity. The wave still fires on window expiry (no
barrier held longer); a crashed guest still demotes after one
window (anti-stall intact). Counter honesty: `straggler_fires`
counts narrow WAVES; new `straggler_demotions` counts punished
pipelines (exported through model_status → bench json); the
straggler_demotion event now carries per-pid demoted/spared.

Verdict: actual demotions **474 (named era) → 21 (spared
accounting) → 1 per 256-request run** on the final build; tput
16,868 (healthy band), pairs vs O a wash (the punishment was
already rare enough not to move aggregates — the fix is
correctness of the scheduler's behavior surface, exactly what the
operator directive demanded); sha unchanged; engine lib 308/308.
Engine `engine-S4-final.so`. The remaining ~1 is a genuinely idle
pipeline (end-of-request teardown outlier) — the honest floor.

### Iteration 30 — five-gate checkpoint at HEAD (engine S4, post-demotion-arc)

Three interleaved pairs per shape, one batch, timing on both engines:

| gate / shape | pie (3 runs) | vLLM (3 runs) | verdict |
|---|---|---|---|
| 1: standard tput | 16,028 / 16,467 / 16,559 | 18,762 / 18,821 / 18,761 | **87.8 %** median |
| 2: TTFT p95 (std) | 1,524–1,543 ms | 1,284–1,293 ms | 1.19× (tracks tput) |
| 3: prefix tput | 13,436 / 13,694 / 13,254 | 13,557 / 13,562 / 13,546 | **99.1 % — parity**, 1/3 wins |
| 4: mixed tput | 11,376 / 11,419 / 11,348 | 10,673 / 10,688 / 10,681 | **+6.4 %, 3/3 WINS** |
| 5: ITL p50 (std) | 3.01–3.07 ms | 3.19–3.20 ms | pie WINS |
| 5: ITL p99 (std) | 12.3–13.2 ms | 4.9–6.0 ms | ~2.3× behind |

Notes: gate 4 is now 6/6 wins across two checkpoints — solid. Gate 3
oscillates 99–104 % across batches (parity; "wins must show" needs
the tail/efficiency work to stabilize it above 100 — pie wins prefix
ITL p50 by 21 %). The demotion arc did not move gate-1/5 aggregates
(the punished pipelines were re-awaited within a wave anyway — the
arc's value is the scheduler's behavior surface, now honest). The
ITL p99 tail (~12 ms) and the tput gap share the two known blocked
causes: lane-vacuum + prefill floods → the chunked-prefill operator
decision; and the closed-cohort benchmark shape note. Remaining
unilateral engine item: per-lane device-composed generalization
(mixed-wave resolve ~2 ms — worth ~1 ms of tail, small).

### Iteration 31 — cadence-derived idleness threshold (KEPT)

The split counter caught an n=1 overclaim ("1 demotion/run" was one
census): the checkpoint showed 9–54 demotions on standard and
200–220 on prefix-heavy. Cause: the 6 ms window's own rationale is
"must exceed one dense-wave cadence", calibrated at the standard
shape's ~3 ms — the prefix shape runs ~4.5 ms cadence, leaving
1.5 ms margin, so ordinary settle→resubmit cycles demoted en masse.
Fix: the policy tracks a retire-to-retire cadence EWMA (α=1/8,
100 ms clamp) and the idleness threshold becomes
`wave_window + cadence` — a runtime derivation replacing a
shape-dependent constant. Verdict: standard demotions → **1**,
prefix → **39** (−80 %), tput unchanged both shapes
(16,782 / 13,384), sha identical, 308/308. Engine
`engine-T-cadence.so`. Prefix residual 39 = end-of-request
teardown outliers + turnover stalls past window+cadence — next
census decides if further chase is warranted.

**Operator directive received: run-ahead depth 2** ("while one is
being fired, one is queued up") — scheduler DEFAULT_MAX_IN_FLIGHT
3→2 and SDK DEFAULT_RUNAHEAD_DEPTH 3→2, measured as its own lever
next. CUDA pinned staging is sized for depth 3 (> 2, safe).

### Iteration 32 — run-ahead depth 2 (operator directive, KEPT)

"One being fired, one queued up": scheduler DEFAULT_MAX_IN_FLIGHT
3→2 and SDK DEFAULT_RUNAHEAD_DEPTH 3→2 (depth 3 stays reachable via
PIE_SCHED_MAX_IN_FLIGHT; CUDA pinned staging sized for 3 > 2, safe;
the depth-cap policy test now fills to configured depth). A/B
(engine+wasm swapped together per arm, interleaved):

| pair | D2 tput | D3 tput | D2 ITL p99/max | D3 ITL p99/max | D2 narrow waves | D3 |
|---|---|---|---|---|---|---|
| 1 | 16,505 | 16,039 | 10.3 / 32 ms | 14.0 / 51 ms | 9 | 29 |
| 2 | 16,320 | 16,711 | 11.0 / 25 ms | 12.3 / 34 ms | 9 | 19 |

tput a wash; **ITL p99 and max better on BOTH pairs; straggler
(narrow) waves 3× fewer** — with depth 2 each pipeline's replenish
lands within the gather window naturally. Demotions near zero
(10/0). sha identical; 308/308. Engine `engine-U-depth2.so`,
wasm `wasm-depth2.wasm` (both now the installed defaults).

### Iteration 33 — EOS-hold measurement (operator question)

"Can demotions/holds come from the last submission before EOS?"
Measured at current defaults (depth 2 + cadence threshold, fresh
instrumented run): late-fired waves 8/696 = **1.1 %**, each held
~6.1 ms. Of 132 pipeline-holds inside those late waves, **7 (5 %)
were finished pipelines** (the EOS scenario — last submit done,
close not yet landed; iteration 18's close-leave plus depth 2's
at-cap accounting already bound this to ~1 cadence per request);
**125 (95 %) were ACTIVE pipelines mid-refill** — the lane-vacuum
population (chunking decision). EOS-hold aggregate cost ≈ 7 × 6 ms
across 64 lanes ≈ noise; the optional literal-zero refinement
(inferlet closes right after its FINAL submit — natural API idiom)
is recorded but not landed: no gate would move.

### Iteration 34 — checkpoint 2 (engine U: depth 2 + cadence threshold)

| gate / shape | pie (3) | vLLM (3) | verdict | Δ vs ckpt 1 |
|---|---|---|---|---|
| 1: std tput | 16,756 / 16,356 / 17,060 | 18,801 / 18,821 / 18,820 | **89.0 %** | +1.2 pt |
| 2: TTFT p95 | 1,477–1,531 ms | 1,288–1,290 ms | 1.17× | better |
| 3: prefix tput | 13,137 / 12,473 / 12,676 | 13,556 / 13,601 / 13,562 | **93.5 %** | **−5.6 pt REGRESSION** |
| 4: mixed tput | 11,331 / 11,203 / 11,093 | 10,653 / 10,658 / 10,690 | **+5.1 %, 3/3 (9/9 cum.)** | held |
| 5: ITL p50 (std) | 3.01–3.02 ms | 3.19–3.20 ms | WINS | held |
| 5: ITL p99 (std) | **10.1–10.5 ms** | 6.0–6.3 ms | 1.7× | from 2.3× |

Depth 2 is a measured TRADE: standard shape clearly better (ratio
89.0 %, ITL p99 10.1–10.5 all three runs, max 30–35 ms) and mixed
holds its win — but the prefix shape regressed ~5 % (12.5–13.1k vs
13.3–13.7k at depth 3): longer, more variable prefix waves lose
more from the shallower pipeline than they gain from the tighter
gather. OPERATOR TRADE-OFF to rule on: depth 2 (gates 1/5 better,
gate 3 at 93.5 %) vs depth 3 (gate 3 at parity, worse tails), or a
shape-adaptive depth (would need a derivation that avoids
workload-detection). Depth 2 stays default per the standing
directive until ruled otherwise.

### Iteration 35 — zero-straggler gate + chunk budget: PARTIAL, verification open

Operator gates: depth 2 confirmed default; chunked prefill approved;
ZERO stragglers is now a hard gate. Landed in this commit (task
branch only — the verified runtime default remains engine-U):

1. Wave token budget (2048, vLLM-parity default, env
   PIE_SCHED_WAVE_TOKEN_BUDGET) in LaunchGrouping::accepts — prefill
   floods spread across waves; preview/gather share the bound.
2. Composer-deferred pipelines (capacity/budget/dedup) are
   scheduled-not-missing — never awaited, never straggler-counted.
   First attempt also excluded preparation-barriered fires and cost
   20 % tput (eager narrow waves) — narrowed to composition only.
3. Honest clause accounting: a window-expired fire that demotes
   nobody records as Quorum, not Straggler.

Verification state:
- Standard: **straggler_fires 0 / demotions 0 across two censuses**
  — the zero gate MET; sha unchanged; ITL p99 10.5–10.8. BUT tput
  reads low-band (15,942/16,009 vs U's 16,308–17,060) — needs
  interleaved pairs to separate from drift.
- Prefix: REGRESSED — 11,557 tok/s with **356 demotions**: budget-
  deferred pipelines are excluded from waves but their idleness
  clocks still run; queued-behind-budget prefills demote in droves.
  The deferral must also stamp/park the demotion clock (deferred =
  scheduled = active), and the budget likely needs the prefix
  shape's grafted-continuation sizes accounted. OPEN.

Next session: (a) park the idle clock for composer-deferred pids;
(b) proper std pairs W2-vs-U; (c) prefix re-read; keep or revert by
the numbers. Engines: `engine-W2-zerostrag.so` (this code),
`engine-U-depth2.so` (installed default).

### Iteration 36 — pure readiness quorum REFUTED; the synthesis is proven

Tested the operator principle in its purest form: quorum = "every
active pipeline is credited", batch membership irrelevant. Interleaved
pairs vs U: **14,212/13,890 vs 16,566/15,912 (−14 %), ITL p99
16.3/16.8 vs 11.0/11.6 ms**, prefix 10,301 w/ 236 demotions. Cause:
firing the instant credits exist — without the ~1 ms wait for
preparation-pending fires to become BUILDABLE — decoheres the fleet
into narrow alternating wave trains (the same mechanism as the
measured 2 ms-window failure: −35 %). Reverted; the tree returns to
the W2 lineage (e609d672).

What the three-way experiment proves (X vs W2 vs U):
- Batch-membership quorum (U): dense waves, but 6 ms holds for
  composition-deferred work.
- Pure readiness quorum (X): no holds, decohered narrow waves, −14 %.
- The synthesis (W2): quorum waits for BUILDABILITY of everything
  except what the composer itself deferred (capacity/budget) —
  0 stragglers, tput within noise of U. This is not a hack; it is
  the principle with "the batch" defined as what can physically
  co-launch, and composer-deferred work counted as scheduled.

W2's one real bug, now understood: the preview STOPS scanning at
the structurally-full/budget break, so queued launches BEYOND the
break never enter the deferred set → on the prefix shape dozens of
budget-queued prefills count missing → idle-clock → 356 demotions.
Fix for next session: after the batch fills, continue scanning
launches solely to classify their pids as deferred (cheap id sweep,
no composition work). Then re-verify all three shapes; expected:
zero stragglers everywhere with U-level tput.

### Iteration 37 — the synthesis verified (engine Y): standard & mixed at ZERO

The deferred-classification sweep completes W2's design (every queued
launch beyond the batch-full break is classified composer-deferred;
preparation-barriered lanes stay awaited). Three-shape verdict:

- Standard: **0 fires / 0 demotions on BOTH interleaved runs** at
  full tput (16,925/16,615 vs U 16,159/17,111 — dead even; X's pure
  readiness was −14 %, W2 read low-band). ITL p99 10.9/12.4.
- Mixed: **0 / 0**, tput 10,833 (still ahead of vLLM ~10,670).
- Prefix: 128 demotions (was 356; U-lineage 39). Remaining cause:
  fires sitting in PREPARATION (graft probe + KV prepare convoys at
  turnover) past the idle threshold — the clock counts engine
  prepare latency as inferlet idleness. Scoped fix: stamp
  last_activity at SUBMISSION (the inferlet proved timeliness by
  submitting; the idle clock should measure inferlet responsiveness
  only). One small policy hook + worker call; verify prefix → 0.

Answer to the operator's foundational question recorded above the
code: cohort ≠ buildable batch only through (1) the ~1 ms temporal
convergence the window exists to absorb, (2) composer-declared
policy deferrals (chunk budget), (3) rare physical geometry
conflicts absent from this workload. sha unchanged; 308/308.
Engine `engine-Y-synthesis.so` (installed).

### Iteration 38 — operator design review: the final scheduler model

Three rulings, each simplifying the design further:

1. **Submission = presence.** A pipeline that has SUBMITTED its pass
   is present — even mid-preparation. The barrier never leaves it
   behind; engine-side prepare slowness must surface as wave latency
   (pressure to fix convoys), never as someone else's "straggling".
   The wave window + idle demotion apply to exactly ONE class:
   silent guests (could submit, haven't, for a full window) — the
   malicious/dead-inferlet fallback, not a scheduling feature.
   Standard/mixed already behave this way (0/0); prefix's 128
   residual demotions are the violation (engine punishing pipelines
   for its own prepare convoy).
2. **Real chunked prefill: split the PASS, not the schedule.** One
   large prefill becomes consecutive continuation sub-passes at the
   fire layer (graft-trim machinery + same-instance ordering already
   exist; intermediate chunks sample nothing, final chunk samples).
   The quorum is untouched — no deferred class, no budget coupling;
   the deferral machinery deletes itself. Budget survives only as
   chunk size.
3. **Dense device masks are co-batchable.** Wire-geometry masked
   fires already co-batch (per-row predication); the composed path's
   solo rule is a v1 plumbing gap, not physics. Per-lane mask
   references through composition remove it (same frontier as the
   iteration-15 per-lane generalization).

Work items in dependency order: (a) submission-stamped presence
(small; prefix → 0 expected); (b) pass-splitting chunking replacing
budget-deferral (medium; deletes iteration-35/37 machinery);
(c) per-lane mask composition (larger, driver). End-state: cohort =
batch always, window = anti-hang fallback only, zero stragglers by
construction on every shape.

### Iteration 39 — pipelining audit (operator question)

Is the next wave fully enqueued before the previous completes?
Measured (launch_returned(N+1) vs native_complete(N), steady pairs):

| build | pipelined | margin p50 | total GPU idle/run |
|---|---|---|---|
| depth 3 (N) | 82.8 % | 3.91 ms | 321 ms |
| depth 3 (M3) | 82.9 % | 3.68 ms | 286 ms |
| depth 2 (U) | 81.1 % | 0.39 ms | 358 ms |

Verdict: steady-state pipelining WORKS at both depths (depth 2's
margin is thin but does not starve more — the depth-2 directive
stands). The ~18 % starved transitions are DEPTH-INDEPENDENT: they
are the cohort-turnover vacuum, where the GPU idles because the
BARRIER holds waves while the refilling cohort converges —
286–358 ms/run ≈ the entire remaining gate-1 deficit (~15 %),
now expressed as one number. Pipelining cannot enqueue work the
quorum has not released. The cure is exactly the ratified model:
submission=presence composes refill prefills immediately;
pass-splitting chunking bounds those waves. The ~350 ms is the
measured prize for work items (a)+(b).

## North star (operator-reviewed, 2026-07-17)

1. **Submission = presence** (S): prefix demotions → 0; refill waves
   compose immediately. Missing-filter becomes one line.
2. **Pass-splitting chunked prefill** (M): with (1), attacks the
   350 ms/run turnover GPU idle = the gate-1 deficit; deletes the
   budget-deferral + classification machinery.
3. **Per-lane driver composition** (L): one path for mixed
   decode/prefill/masked lanes; deletes the template-vs-general fork
   and the solo-mask rule.
4. Epilogue-in-graph (+2–3 %) — **operator constraint (2026-07-17):
   only if it does not hurt graph reusability.** If folding the
   epilogue in adds per-wave-varying state to the capture key
   (sampling params, output counts, batch composition) and would
   fragment the graph cache into more variants / force recaptures,
   skip it — the 2–3 % launch saving is not worth losing reuse.
5. argmax to roofline; 6. cold-join
   constant rides gate 1. Arithmetic: pie's steady instantaneous
   rate already exceeds vLLM's (ITL p50 3.01 vs 3.19) — (1)+(2)
   ≈ 103–106 %, (3)+(4)+(5) carry past 110 %.
7. Green tree: #16 (9 red e2e), C1, C4, C5, polish batch.
8. Scheduler collapse: quorum over submitted cohort + compose one
   sub-pass per pipeline + silent-guest fallback — three sentences,
   scaffolding deleted.

Done = five gates × three consecutive checkpoints, zero stragglers
by construction, one composition path, one predicate.

### Iteration 40 — submission = presence (KEPT): best-ever standard numbers

North-star item 1. The preview classifies every pipeline with ANY
work in the engine (queued launch, preparation, pre-launch copy) as
SUBMITTED; the quorum may still hold the gathering wave for them
(density preserved — the X experiment's lesson), but they can never
be demoted or counted as stragglers. The window punishes only
silent guests. Three-shape verdict (vs engine Y, interleaved):

- Standard: **0/0 stragglers both runs; tput 17,625/16,614 vs
  16,977/16,468 (best-ever run); ITL p99 8.7/10.0 vs 10.8/13.4 ms
  (best-ever tail)**.
- Mixed: 0/0, 11,069 (ahead of vLLM).
- Prefix: demotions 128 → 52 (arc: 356 → 128 → 52). The residual
  52 are pids with NO visible work at demotion — genuinely silent
  by the classifier; next attribution: what a prefix-shape guest
  awaits >10 ms mid-request (suspect: the guest blocks on the
  grafted prefill's g0 before submitting its decode fires, and
  prefill waves at 4.5 ms cadence × pipelining make that gap
  legitimately long — if so, the cadence-derived threshold needs
  the PREFILL cadence, or the g0-await is engine-visible work).
sha unchanged; 308/308. Engine `engine-Z-presence.so` (installed).

### Iteration 41 — checkpoint 3 (engine Z: submission = presence)

| gate / shape | pie (3) | vLLM (3) | verdict |
|---|---|---|---|
| 1: std tput | 16,203 / 17,484 / 16,314 | 18,798 / 18,791 / 18,803 | 86.8 % median (band 86–93 across runs) |
| 3: prefix | 12,606 / 11,912 / 12,304 | 13,568 / 13,547 / 13,578 | 90.8 % |
| 4: mixed | 10,866 / 11,325 / 10,873 | 10,669 / 10,685 / 10,685 | **WON 3/3 (12/12 cumulative)** |
| 5: ITL p50 std | 2.98–3.06 | 3.19–3.21 | WON |
| 5: ITL p99 std | 11.2–13.0 ms | 4.1–5.4 ms | ~2.5× |

Zero-straggler state: standard/mixed 0/0 (three consecutive
verifications); prefix residual ~52. Gate-1 sits in an 86–93 % band
dominated by pie's own run variance; the structural remainder is
the turnover idle (refill latency + the barrier's dense-keeping
holds for preparing pipelines — retained deliberately after the X
experiment). Next session: idle re-audit on Z (how much of the
350 ms remains), then feed-the-refill design WITHIN the ratified
model (submitted work composes immediately; the open question is
whether refill sub-waves should fire before the full cohort
converges at turnover — an operator question, since it trades
momentary density for continuity). Note: pass-splitting chunking
never triggers on these shapes (prompts ≤ 450 < 2048) — item 2's
value is general-workload correctness, not these gates.

### Iteration 42 — idle re-audit on Z + demotion attribution: the host, not the guests

Instrumented std+pfx runs on engine Z, then gap/demotion forensics
(fire-level `submitted/ready/settled_us` vs wave-level
`native_complete/dispatch_started/launch_returned_us`).

**Std idle re-audit (gate 1).** 81 % of wave transitions still fully
pipelined. Post-warmup gaps total ~413 ms (instrumented; inflated by
the 75k-line stderr stream itself). Decomposition kills two
hypotheses and convicts two mechanisms:

- Guests are prompt: across all gaps > 3 ms, only 38 ms was spent
  waiting for the last fire; in the worst gaps the full 64-fire wave
  was in hand BEFORE the previous wave completed, yet
  `dispatch_started` lagged 4–7 ms (157 ms total
  scheduler-lag-after-full-quorum). Settle is cheap (p50 0.15 ms,
  p99 0.68 ms) — the retire path is NOT the cost.
- Mechanism 1 — synchronous lifecycle controls occupy the worker:
  `register_channels_bind` executes inline in `dispatch_ordered_item`
  (~3 ms per join: driver `bind_instance` FFI does the work on the
  scheduler thread). Gap∩control-settle overlap: 66 ms/run std,
  88 ms/run pfx (binds 53/73 ms). The worker's own doc comment
  (worker.rs "Lifecycle controls never order against a launch") is
  sound, but the ordering isn't the issue — thread OCCUPANCY is.
  Fix direction (north-star, refines "cold-join constant"): move the
  synchronous lifecycle driver calls off the worker thread (needs a
  driver-concurrency audit; the reverted "unsafe lifecycle prewarm"
  is the cautionary tale). NOT a one-iteration lever.
- Mechanism 2 — CPython GC in the shared interpreter (see below).

**Prefix demotion attribution.** Per-event forensics on 40
demotion-clause events (only 4 actually demoted anyone: 6+28+45+22
= 101; `straggler_fires`=4 ✓). All victims mid-request, all healthy
by construction: identical dense sub→settle rhythm right up to a
SYNCHRONIZED pause (28–45 of 64 pipelines at once, 6–16 ms), then a
thundering-herd resubmit whose preparations lag ~7 ms
(`sub→ready` 7 ms vs the normal < 0.5 ms), compounding past the
idleness threshold (window 6 ms + cadence EWMA ≈ 10 ms). Bench-side
`intertoken_us` vectors confirm: clusters of 30–43 requests spike
10–16 ms at the same wall instant, at scattered token indices (rules
out page-boundary/trie synchronization; graft lookups are once per
request — 32,766 of 33,024 `prefix_graft` events are the cheap
"ineligible" bail). A pause that takes down half the fleet at once
is a host-global event, not individual straggling.

**GC diagnostic (falsifiable, sitecustomize `gc.disable`).** The
bench hosts the server IN-PROCESS (`python_pie_client` for
cuda_native): the client's growing token heap and the engine's
delivery path share one interpreter — vLLM's server never carries
its client's GC load (separate process). Result: std tput
14,989 → 16,160 instrumented (+7.8 %), intertoken p90 6.05 → 4.27 ms
(−29 %), p99 13.7 → 12.6, 0/0 stragglers. Prefix demotions
UNCHANGED (126 vs 101) — GC is one global-pause source (std tail),
but not the only one (pfx pauses persist with GC off; the remaining
source is event-loop/host scheduling, unattributed).

**Lever (iteration 42): `gc.collect()+gc.freeze()` after engine
bootstrap in `pie.server.Server`** (env override). Verdict: **NULL —
REVERTED**, and the GC hypothesis itself is RETRACTED at bench
scale. Interleaved freeze-vs-stock (4 std pairs): 16,255 vs 16,749
median, overlapping p90/p99. Tiebreaker interleaved
`gc.disable`-vs-stock (4 pairs): 16,308 vs 15,991 median, pairs
split 2–2, p99 11.06 vs 11.72 — all inside pie's ±5 % band. The
diagnostic's "+7.8 %, p90 −29 %" was two single runs ~40 min apart —
cross-session drift, the exact n=1 pitfall this file already
documents. GC pauses exist but do not move medians beyond noise;
the synchronized guest pauses persist with GC fully off, so their
source remains host scheduling / event-loop, still unattributed.
What SURVIVES from iteration 42: the audit facts (guests prompt,
settle cheap, 66–88 ms/run of gap directly under synchronous
lifecycle-control occupancy of the worker thread, demotion victims
healthy-by-construction taken down in synchronized cohorts).
Prefix demotion count is wildly run-variant (52 / 101 / 126 / 242
across four runs) — any demotion lever must verify on ≥5 runs.

### Iteration 43 — universal grace window + the presence skip that was never wired

Two composed changes in `quorum.rs`, both completing ratified
designs rather than adding policy:

1. **Universal one-window grace before demotion.** The credited-only
   `straggler_grace` generalizes to EVERY absentee: first expiry
   marks grace and the wave fires narrow around it (unpunished);
   only a second consecutive expiry with the pipeline still
   absent-and-idle demotes; any fresh submission ends the episode
   (grace clears in `on_pipeline_request`). Rationale from the
   iteration-42 forensics: demotion victims arrive in synchronized
   cohorts of 28–45/64 — host-global pauses — and every victim
   resumed within ~3–10 ms of the demote decision. A global pause
   shorter than two windows now demotes nobody, because every
   healthy pipeline is back during its grace window. The
   malicious-guest fallback survives, one window later (~12 ms of
   true silence). No new constants; the credited-backlog branch
   MERGED into the universal rule (deletion, not bypass).
2. **The presence skip (`submitted_pipelines`) actually consumed.**
   Commit b61297af (iteration 40) ratified "submission = presence:
   never demoted" but only plumbed the parameter into
   `decide_wave_inner` — it was never read (compiler-warning
   evidence); the measured 128→52 demotion drop came from the
   worker-side deferred-set widening in the same commit. Now the
   demote loop skips submitted pids explicitly: they stay in
   `missing` (the barrier may hold for them — density, the
   X-experiment lesson) but can never be punished, even when a long
   preparation outlasts one grace window.

Tests: `straggler_demotes_to_a_narrower_wave_after_the_window`
rewritten to the two-expiry contract; new
`pause_survivor_is_regraced_not_demoted` and
`submitted_pipeline_is_awaited_but_never_demoted`; 350/350 engine
tests green. Demotion fire-timing detail gains a `grace` field.

**Verdict: KEPT (engine AA).** Solo sha 239c2329d59e4645 ✓
(scheduler-only, outputs bit-identical). Prefix demotions across 5
runs: **31 / 48 / 6 / 19 / 40 (median 31)** vs baseline
52 / 101 / 126 / 242 (median ~113) — the lever moved its attributed
cost ~4×. Std interleaved ×3: AA 16,814/16,878/16,330 vs Z
16,241/15,610/16,546 (AA median +3.5 %, favorable-or-neutral).
Mixed: first AA run read 9,522 (12 % below band) — two interleaved
pairs settled it as a variance outlier (AA 10,834/10,939 vs Z
10,741/11,024, dead even, 0/0 counters both). CUDA structure gate
passed; driver code untouched.

Residual prefix demotions = the pause tail beyond two windows:
intertoken > 16 ms hits 0.9 % of tokens, > 20 ms 0.45 % (pfx-AA-5).
The quorum now forgives everything the ratified model says it
should — the remaining work is the PAUSE SOURCE itself
(synchronized 10–40 ms host stalls; GC refuted, event-loop backlog
in the shared in-process interpreter is the standing suspect), plus
one observability gap: a graced past-window narrow fire records as
Quorum clause, indistinguishable from a dense fire in counters —
worth a `grace_fires` counter next time the file is open.

### Iteration 44 — the join cost was never the bind: allocator tails on the scheduler thread

Three instrumentation layers, two exonerations, one conviction.

- Layer 1 (`cuda_bind` sections inside `Dispatch::bind_instance`):
  the driver bind is p50 **0.05 ms** — NOT the 5.7 ms the engine-side
  `driver_bind_us` reports. That stage spans the full control round
  trip, so ~5.6 ms of "bind latency" is scheduler QUEUE WAIT, not
  driver work. (Also exonerates `Tier0Runner`'s 4-byte cudaMalloc —
  suspected, measured, innocent.)
- Layer 2 (occupancy distribution, not the one 3 ms sample):
  `register_channels_bind` p50 0.16 ms / p90 1.9 / p99 7.4 / max
  10.5 ms — 287 ms/run total, ALL TAIL. `close_instance` same shape
  (p50 0.02, p99 3.3). The cost is not a steady per-join constant;
  it is occasional multi-ms stalls.
- Layer 3 (`cuda_channel_register` sections): registrations total
  0.32 ms/join (pinned host-words alloc amortized by slot reuse —
  also innocent) — BUT **50 % of registrations (2,308/4,644) pay a
  cudaMalloc+cudaFree ring realloc**, because `alloc_slot` recycles
  LIFO with no size awareness while the workload cycles ~8 distinct
  channel shapes through the pool: a slot sized for a small channel
  keeps getting handed the big one. Those allocator calls are what
  stall 2–10 ms behind device activity (matching every tail above),
  and `release_slot_storage` on budget-evicted retires adds
  cudaFree×2+cudaFreeHost×2 on the close path — all ON the
  scheduler worker thread, exactly the occupancy that gaps waves at
  turnover (iteration 42: 66–88 ms/run of gap∩control overlap).

**Lever (iteration 44): size-aware slot recycling.** `alloc_slot`
takes the required ring bytes and picks, in order: the smallest
retained ring that already fits (no allocator call), else a
storage-released slot (cudaMalloc only, nothing to free), else the
smallest ring (cheapest realloc). No new state, no constants, no
program identity — byte size is structure. At steady state the free
pool converges on the workload's shape classes and registration
becomes allocation-free.

**Verdict: KEPT (engine AD) on the attributed metric; tput null.**
(See iteration 45 for the checkpoint that followed.)
Instrumented pfx: cell_grew by run-quintile **98 % → 32 % → 27 % →
5 % → 0 %** (the pool converges exactly as designed; the whole-run
32 % average is warm-up minting, and fresh_words hits 0 from
mid-run — the 64 MB inactive budget never binds). Registration work
0.32 → 0.14 ms/join; `register_channels_bind` occupancy p90
1.93 → 0.77 ms, total 287 → 237 ms/run. Solo sha 239c2329d59e4645 ✓
(choice of slot cannot change outputs). Uninstrumented A/B
(3 std + 3 pfx pairs vs AC): NULL — pairs split both ways inside an
unusually noisy box (±9 % today, all readings depressed vs the
16.2–17.5k band; expected lever effect ~1–2 % is below that floor).
Kept because the attributed cost demonstrably moved, the engine
does strictly less work (allocation-free steady state), and the
change is a pure choice among free slots. `close_instance`'s own
p99 3.3 ms tail (instance-close frees) is untouched — a separate
site for a later lever if the worker-occupancy theme continues.

### Iteration 45 — checkpoint 4 (engine AD: grace + presence + slot-fit)

| gate / shape | pie (3) | vLLM (3) | verdict |
|---|---|---|---|
| 1: std tput | 16,892 / 16,973 / 16,836 | 18,642 / 18,756 / 18,693 | **90.4 % median, band 90.1–90.5** |
| 2: TTFT p95 std | 1,510–1,533 ms | 1,291–1,303 ms | 1.17× (tracks tput) |
| 3: prefix | 12,597 / 12,979 / 11,778 | 13,671 / 13,629 / 13,548 | 92.4 % median |
| 4: mixed | 11,153 / 11,125 / 11,266 | 10,626 / 10,691 / 10,686 | **WON 3/3 (15/15 cumulative)** |
| 5: ITL p50 std | 3.00–3.04 | 3.18–3.19 | **WON** |
| 5: ITL p99 std | 10.6–11.4 ms | 3.9–5.9 ms | ~2.3× |

Stragglers: std 0/0/0, mixed 0/0/0 (grace holding); prefix 22/1/25
(one run hit a SINGLE demotion — the pause tail is now borderline).

### Iteration 46 — the pause source: run-queue contention from synchronized wake bursts

Chasing the 10–40 ms synchronized guest pauses (gate-5 p99, prefix
demotion residual). Three eliminations and a conviction:

- **Process isolation refuted** (new harness modes
  `PIE_BENCH_SERVE_ONLY=1` host + `PIE_BENCH_SERVER_URL` client —
  the python Server in its own process, vLLM's topology): pfx ITL
  p99 ~16–17 ms in BOTH arms; demotions overlap the variance band
  (sep 1/14 vs inp 38/9). The tail is NOT client-interpreter
  interference — it is pie's own. (The `pie serve` subprocess route
  is architecturally unavailable for this bench: the standalone's
  client edge speaks a turn-based session API at /v1/ws
  (gateway/src/ingress/ws.rs), not the full pie-client protocol —
  config adapter written and discarded; finding logged.)
- **CPU contention measured directly** (pidstat -t on the bench+
  server process): 75 threads on 32 cores; steady-state decode
  shows **3–4 core-seconds/second of aggregate run-queue wait**
  with individual threads waiting 58–67 % of a second — while total
  CPU is only ~11 cores. Not saturation: WAKE BURSTS. Every wave
  retire makes ~64 guest tasks + workers runnable simultaneously;
  the herd piles onto the run queues faster than it drains, and a
  guest that loses enough consecutive races goes silent past the
  quorum window. Fits every prior observation: synchronized cohorts,
  no engine events during the pause, GC/process-layout independent.
- Guests are async tasks (only component COMPILATION uses
  spawn_blocking) — the thread count is the tokio pool (32 workers)
  plus driver/client threads. The iteration-30 "worker-pool sizing"
  null was judged on TPUT; the tail metric was never measured.

**Worker-count verdict: NULL — and the real finding is the box.**
The first probe (worker_threads 8) looked like a winner (+8 % pfx
tput, max ITL halved, fewer demotions) — on a box that had been
benching for ~6 hours. The 3-pair verification on a RECOVERED box:
pfx dead even (w8 13,302 med vs w32 13,462), w32's demotions
BETTER (0/0/2 vs 7/10/14), std w8 medians +3.4 % but with
demotions appearing (1/0/1 vs 0/0/0) — fewer workers slightly
starve guests at the margin, as theory predicts cuts both ways.
No default change; the knob stays a knob.

What the verification run APPEARED to reveal — and what two
follow-up experiments made of it:

1. First reading: "the pause tail scales with box stress" (the
   same engine showed 22–80 demotions stressed, 0/0/2 recovered,
   and pfx 13.4–13.6k ≈ 98.5–99.5 % of vLLM — the campaign's best
   readings). A formal interleaved gate-3 round immediately after:
   **98.5 % → 84.7 % → 86.5 %** while vLLM held ±0.9 % — pie
   collapsed run-over-run on the same box. Box-stress reading dead.
2. Second reading: "a vLLM run degrades the NEXT pie run" (all six
   consecutive pie-only w8v runs were fast; the slow g3f runs each
   followed a vLLM run; checkpoints — which interleave — always
   underread the pie-only sequences). Ordering test
   (vllm→pie→pie ×2): **REFUTED** — pie-after-vllm 12,820/12,788
   vs pie-after-pie 12,630/12,273; no ordering effect, and all
   four runs landed in the middle of the band anyway.
3. Final state of knowledge: **pie's prefix-shape throughput
   wanders 11.5k–13.6k (±8 %) run to run with no external
   correlate — box state, ordering, and engine version all
   eliminated — while vLLM's band is ±0.5 % all day.** Demotion
   counts co-vary (fast runs 0–2, slow runs 12–80): whatever mode
   a run settles into at boot (thread placement? allocation
   layout? graft/trie geometry?) persists for the run. Today's
   full pfx distribution: median ≈ 12.7k ≈ 93 % of vLLM, band
   85–100 %. The VARIANCE is now the named phenomenon — pie's
   determinism deficit vs vLLM is itself a gate-3/gate-5 blocker,
   and the next attribution should instrument what differs at BOOT
   between a fast run and a slow run (first-wave layout, thread/
   NUMA placement, trie insertion order), not chase per-wave
   effects mid-run. Two near-misses in one hour are the lesson:
   a pattern over 3–6 runs of an ±8 %-variance system is a story,
   not a finding.

### Iteration 47 — the boot mode is scheduler-thread luck; the cure is jitter immunity

8 instrumented pfx runs back-to-back (tput 11,497–12,732) + GPU
dmon. Per-run diff eliminates everything except one variable:

- Decode kernel time (GPU clocks): 4.42–4.90 ms, UNCORRELATED with
  tput — the slowest run had the fastest kernels. GPU exonerated.
- Instantiate cost (5.9–17.2 ms p50): uncorrelated.
- Demotions (0–29): uncorrelated with tput — grace decoupled
  punishment from throughput; the slowest run had ZERO demotions.
- **Total GPU gap time: rank-correlates with tput almost perfectly**
  (fast 543 ms → slow 732 ms). Gap anatomy diff (mode-5 vs mode-2):
  waiting-for-fires equal (102 vs 82 ms); the whole difference is
  **sched-lag-after-quorum — 283 vs 437 ms** — the worker sitting on
  a complete, buildable wave, concentrated in 5–10 ms gaps (230 vs
  398 ms). The slow mode is the scheduler thread MISSING THE
  PIPELINING WINDOW more often, all run long.

Reading: the run's mode is set by thread/core placement luck at
boot (which core the scheduler worker lands on and what shares it)
— consistent with the wake-burst contention finding (iteration 46)
and invisible to every engine-event forensic. The engine-side cure
is not to fight the OS but to make dispatch jitter-immune. Two
candidate levers, both operator-gated or multi-session:

1. **Run-ahead depth 3** ("two queued behind the executing wave"):
   directly buys one wave-time (~3.5–6 ms) of slack against worker
   jitter — the measured 5–10 ms misses would mostly vanish. The
   operator explicitly chose depth 2 ("one fired, one queued"), so
   this is THEIR call; the data above is the case for revisiting.
   (Requires guest runahead 3 — SDK constant — plus engine cap.)
2. **Decouple driver submit from the worker loop** (a dedicated
   submit lane consuming built waves): converts the 1.2–2.5 ms
   submit occupancy into overlap, shrinking the per-pass work that
   must fit in the pipelining window. Multi-session (driver-call
   threading contract).

Also standing: the per-wave sched-lag even in FAST runs (~283 ms
across 132 gaps) is the incompressible retire→gather→build→submit
work straddling wave boundaries — the same two levers address it.

**Driver-lane design (queued for implementation — the submit-decoupling lever, fully specified):**

Move the `DriverBackend` onto a dedicated lane thread fed by a FIFO
channel; the worker loop keeps ALL policy (quorum, gather, retire
bookkeeping, in_flight accounting) and stops calling the driver
directly. The load-bearing insight: a single lane thread consuming
a FIFO **preserves the driver's exact single-threaded serialization
contract** — the driver sees the same call order it would have seen
from the worker, so no driver-side concurrency is introduced at
all. What changes is only WHO blocks: launch submit (1.2–2.5 ms)
and synchronous lifecycle controls (0.16 ms p50, 7.4 ms p99
allocator tails) leave the worker's critical path, which shrinks
the per-pass work that must fit inside the pipelining window —
directly attacking the 283–437 ms/run sched-lag AND iteration 42's
66–88 ms control-occupancy overlap with one change.

Surgery map (worker.rs): (1) `dispatch_launch_batch` builds the
`LaunchSubmission` and posts it; the lane calls `driver.launch` and
forwards the `SubmissionCompletion` back — `in_flight_launches`
gains a "posted, completion pending" head state. (2) The Launch-arm
depth check counts posted+accepted. (3) `dispatch_ordered_item`'s
lifecycle arms split into execute-on-lane (driver FFI) +
commit-on-worker (the `instances`/`channels` map mutations +
`response.send`, moved into `retire_ready_control`-style completion
processing, preserving today's rollback semantics: rollback plans
travel WITH the posted control). (4) Pool resizes and PreLaunchCopy
keep their drain/coupling semantics — they are ordering barriers in
the FIFO, which the lane honors for free. Verification: solo sha
must be bit-identical (pure re-threading), engine suite, then the
std/pfx A/B where the win should show as sched-lag-after-quorum
collapsing and the fast/slow boot-mode spread narrowing.

### Iteration 48 — the driver lane, implemented

Operator-authorized ("Do the driver lane decoupling"). The design
from iteration 47's spec, built:

- `DriverLane`: a dedicated thread (`pie-driver-N`) owns the
  `DriverBackend` and the `channels` registry set (only control
  execution ever touched it), consuming a FIFO of
  `LaneRequest::{Launch, Control, Shutdown}`. The FIFO preserves
  the driver's exact single-threaded call order — no driver-side
  concurrency exists anywhere.
- Launches POST: the batch enters `in_flight_launches` (state
  `Posted{token}`) and the run-ahead depth immediately; the
  driver's verdict returns as `SchedulerItem::Lane(LaunchDone)`
  (riding the scheduler's own channel, so a reply wakes the worker
  like any event) and upgrades the state to `Accepted(completion)`
  or `Failed`, which retires through the normal path.
- **Target epochs commit at ACCEPT, not post**: the epoch ledger
  must match the driver's launch-acceptance order exactly — a
  completion settles when the instance slot's published count
  reaches its target, so a gap from a rejected launch would hang
  every later fire on that instance. Lane replies arrive in post
  order (= acceptance order), so committing on the Ok reply keeps
  the ledger gapless. (Caught by the pinned test
  `synchronous_launch_rejection_has_no_callback_or_epoch_gap` —
  the first post-time design committed at post and broke it.)
  `instance.in_flight` still counts from POST (close gating must
  see posted work).
- Controls split: worker-side pre-checks (close quiescence/pacing,
  requested-id collisions) stay on the worker; the driver half runs
  lane-side (`execute_control`, the old `dispatch_ordered_item`
  body); worker-map commits (bind → `instances.insert` → THEN
  respond, preserving launch-admission ordering; close → remove +
  wait-slot teardown) return as `LaneCommit`s. Failures respond
  lane-side after lane-side rollback. Async copies/resizes occupy
  the single control slot from POST (`ControlSlotState`), keeping
  every copy-coupling and resize-drain rule byte-for-byte.
- The launch-vs-control hold narrows AS A SIDE EFFECT: the slot now
  only ever holds copies/resizes, so `in_flight_control.is_some()`
  means exactly "a coupling control is settling" — iteration 42's
  doc-vs-code finding resolves without a separate rule.
- `control_dispatched` occupancy now measures LANE occupancy (the
  worker's cost per control is one channel post).

350/350 engine tests green (the epoch-gap test unmodified); solo
sha 239c2329d59e4645 — outputs bit-identical, pure re-threading.

**Three verification cycles, each teaching one mechanism:**

1. **AE (single FIFO)**: sched-lag-after-quorum collapsed
   (283–437 → 236 ms ✓ the attributed cost) but pfx regressed −7 %:
   control bursts head-of-line blocked launches in the FIFO — the
   worker now posts controls instantly instead of being paced by
   inline execution, so a turnover's hundreds of closes/binds queue
   AHEAD of the wave train. Fix: two queues, launches preferred
   (safe because a queued launch and a queued control are ALWAYS
   mutually independent — closes gate on posted-launch counts, and
   fires can only exist after their bind committed).
2. **AF (two queues, parked lane)**: waiting-for-fires 25 ms,
   sched-lag 134 ms — both best-ever — but the lane hop landed on
   the enqueue-ahead path: a parked lane pays a thread wake per
   submit under the box's wake-burst contention, and pipelining
   collapsed 81 % → 30 % (std −9 %). Fix: the lane stays HOT for
   one wave window (the scheduler's own derived constant) after its
   last request before parking.
3. **AH (hot lane + drain-first)**: the worker's pass order was
   retire → dispatch → drain, so a lane reply waited a full pass
   before the wave it accepted could retire and free its depth
   slot; the drain moved to the pass head.

**AH verdict (interleaved ×3 vs AD): a genuine shape trade.**

| | AH | AD |
|---|---|---|
| pfx tput | **13,106 med (+9.1 %, won 3/3)** | 12,013 |
| pfx demotions | **0 / 0 / 0** | 39 / 77 / 56 |
| pfx ITL p99 | **8.5–10.2 ms** | 16.5–18.2 |
| std tput | 15,760 med (−3.4 %, lost 3/3) | 16,315 |
| std ITL p99 | **5.5–6.7 ms** | 10.4–12.3 |

The lane wins wherever the worker was congested (turnover storms,
prefix cadence) and costs a fixed per-wave overhead that only tight
pure-decode cadence notices. Against the gates: **the operator's
zero-straggler mandate is MET on prefix (0/0/0, with a tput win)**,
gate 3 ≈ 96.7 %, gate-5 p99 goes from ~2.5× to ~1.2× of vLLM on
std — while gate 1 gives back ~3 points (≈ 84–85 % vs 87–90 %).
Residual: pipelining is still 42 % (the reply→retire→gather cycle
gates it); the remaining std deficit is the lane's per-wave reply
processing at 3.5 ms cadence — candidate next steps are batching
lane replies or committing epochs lane-side, both larger changes.

Mixed-phase (2 interleaved pairs): DEAD EVEN — AH 10,913/10,861 vs
AD 10,918/10,944, both above vLLM's ~10,680 band; gate 4 unaffected.

### Iteration 49 — depth-3 refuted; the remaining gate-1 ground is GPU-side

Operator autopilot directive: beat vLLM on all aspects, principled
profile-based only. Two findings:

1. **The leg profile on AH-std** (fires_wait ≈ 0 — guests perfect;
   per-leg p50s tiny; 57 % of transitions gap by ~0.6 ms): the
   enqueue-ahead chain fits at p50 and slips at p90 — compounding
   tails, not a single villain. And the saturated-cadence
   arithmetic: pie's best cadence ≈ 3.68 ms vs vLLM 3.40 ms — a
   GAP-FREE pie caps near ~95 %, so gate 1's ≥110 % ultimately
   requires shaving per-wave GPU time (epilogue, argmax, kernels),
   not just scheduling. (Also corrected: driver `finish_to_settle`
   clocks from ENQUEUE — its 3.9 ms is the wave's own execution;
   settlement is sound.)
2. **Depth-3 run-ahead: REFUTED** (env+wasm-gated experiment, no
   defaults touched; staging verified at kSchedulerMaxInFlight+1=4
   so the run was valid): std −9.9 % (13,839 vs 15,364 med ×3),
   pfx −10.1 % (12,010 vs 13,363 ×2), consistent. The third
   outstanding fire per pipeline hurts rather than adding slack —
   most plausibly the page-grant/contention machinery stalls
   preparations at 3×64 concurrent fires. The operator's depth-2
   choice stands, now with data; depth-3 would need its own
   preparation-path investigation to ever pay.

Next: nsys kernel-level split (main pass / epilogue / argmax /
inter-kernel gaps) to pick the first GPU-side lever under the
operator's epilogue-reusability constraint.

### Iteration 50 — the nsys ledger: pie's graph already beats vLLM's step; the war is the inter-graph gap

nsys (CUDA trace) on an AH std run, steady-state (475 decode waves,
model-load excluded — the "88 % of H2D is 2 MiB copies" first read
was the WEIGHT LOAD on streams 21–24; steady-state H2D is only
27 µs/wave in 28 tiny copies):

| per decode wave | measured |
|---|---|
| transformer CUDA graph | **p50 2,370 µs** (vLLM's whole step: ~3,400 µs) |
| inter-graph gap on the compute stream | p50 214 µs, mean 525 µs (total 249 ms/run) |
| non-graph kernels in the gap | ~147 µs across ~12.8 launches (epilogue fused ×2 = 68 µs; k_pull_validate 15.6 + k_settle 12.9 + k_commit_bump 5.7 + readiness/compose ~11 µs) |
| H2D / D2H | 27 µs / 2.5 µs |

Reading: **pie's model compute is 30 % faster than vLLM's step**;
the entire deficit is the inter-graph gap. At p50 the gap ≈ the
in-stream non-graph work (enqueue-ahead is working); the mean is
dragged by tail pipelining misses (the wake-burst jitter, again).
Floor arithmetic: graph 2,370 + gap-work ~180 → cadence ~2.55 ms →
**~25k tok/s ≈ 134 % of vLLM is the structural ceiling** if the gap
work folds away and pipelining holds. Gate 1 is winnable on this
architecture.

Derived roadmap (expected value order), REFINED after reading the
graph-capture architecture (forward_graph.hpp constraints 1–3):
1. **Fold the channel-machinery kernels into the decode graph via
   graph-exec param updates** (~45 µs kernel + ~50 µs launch
   overhead ≈ 3.7 % of cadence). Implementation-ready map
   (ground-truthed call sites): stream order per wave is
   [k_pull_validate — dispatch.cu:3204, launched in the pre-pass
   prepare] → [forward GRAPH — capture/instantiate/launch in
   batch/forward.cpp:189/286/535] → [epilogue fused ×2, stays out]
   → [k_settle — dispatch.cu:3664] + [k_commit_bump —
   dispatch.cu:3559, both in the finish/notify path] → host-func
   callback. So the fold is TWO pieces: pull_validate joins the
   FRONT of the forward capture (it precedes the transformer on
   the stream), and settle+commit_bump form a small trailing
   "publication graph" (2 nodes) — both with per-replay
   `cudaGraphExecKernelNodeSetParams` pointer updates for the
   rotating lane arenas, device-read counts, lattice-padded grids.
   Two constraints discovered and their principled resolutions:
   - The lane tables live in ROTATING pinned staging arenas
     (kUploadStagingDepth slots — the rotation IS the
     enqueue-ahead correctness mechanism), so fixed-pointer capture
     is out. Resolution: capture the machinery kernels as graph
     nodes once, then per replay update their pointer params with
     `cudaGraphExecKernelNodeSetParams` (µs-cheap, no recapture) —
     rotation preserved, ~13 launches collapse into the graph
     launch plus 4–5 param updates.
   - Launch grids vary with lane count. Resolution: device-read
     counts + lattice-padded grids (the padding discipline the
     decode graph already uses).
2. **The EPILOGUE fused kernels stay OUT of the graph**: folding
   them would key the graph on the wave's fused-region set =
   program identity in a cache key — a forbidden pattern (and
   exactly the reuse fragmentation the operator's constraint
   names). The argmax roofline (35 → 19 µs) proceeds as plain
   kernel work instead. Scoped for next session:
   `ptir_parallel_argmax` (fused_codegen.hpp:923) loops rows
   SEQUENTIALLY inside one block (warp-shuffle chunks + log
   reduce); whether the region launches one block or partitions
   rows decides the fix shape (row-parallel blocks with a
   two-stage segmented reduce, ties broken by lowest index to keep
   outputs bit-identical). First step: dump the emitted source +
   launch config for the two hot fused regions (38.3 µs and
   29.7 µs, 496 instances each) and identify which contains the
   argmax; any emitted-source change bumps
   kCudaGeneratedEmitterVersion (→19).
   DECODED AND GROUND-TRUTHED (PIE_STAGE_OP_DUMP, new env-gated
   diagnostic; note the module DISK cache suppresses emission — set
   ~/.cache/pie/ptir-cuda aside to force a dump): the hot 38.3 µs
   kernel ptir_fused_7b5681… IS the decode epilogue
   [LOGITS → RESHAPE → ARGMAX → RESHAPE → PUT ×2], the
   direct-argmax pattern MATCHES (runtime_single_row leg), and the
   kernel already reads bf16. The f32-detour theory is RETRACTED.
   38 µs = bf16 roofline × 2 because the fused execution model runs
   ONE BLOCK PER LANE: 64 blocks on 128 SMs = half the GPU idle on
   a memory-bound scan. Correct fix shape: a two-stage argmax
   emission for argmax-dominant regions — stage 1 segments each
   lane's vocab across many blocks writing (value, index) partials,
   stage 2 reduces the partials (ties broken by lowest index to
   keep outputs bit-identical); bump kCudaGeneratedEmitterVersion.
   Worth ~19 µs/wave (~0.7 %); the machinery fold (~3.7 %) remains
   the larger item. The 29.7 µs sibling (3d9582…) did not appear in
   the solo dump (different lattice variant or the merged
   prologue/cursor region f0697a6c… at c64) — identify it during
   the fold work.
3. Tail pipelining (mean-gap − p50-gap ≈ 300 µs/wave): the
   wake-burst contention item — lane reply batching or a
   graph-side wait primitive (enqueue N+1's graph gated on a device
   flag rather than a host round trip) as the eventual deep fix.

### Iteration 52 — checkpoint 5 (engine AH): pie wins the majority of the board

| gate / shape | pie (3) | vLLM (3) | verdict |
|---|---|---|---|
| 1: std tput | 15,245 / 15,293 / 15,475 | 18,809 / 18,841 / 18,821 | 81.3 % — the one deficit |
| 3: prefix | 12,980 / 13,273 / 13,642 | 13,596 / 13,545 / 13,573 | **97.8 % — run 3 BEAT vLLM** |
| 4: mixed | 10,832 / 11,239 / 11,168 | 10,692 / 10,677 / 10,691 | **WON 3/3 (18/18 cumulative)** |
| 5: ITL p50 | won on ALL THREE shapes (3.00/3.55/3.27 vs 3.19/4.55/3.71) | | **WON** |
| 5: ITL p99 std | **5.3 / 6.9 / 5.5 vs 6.2 / 6.0 / 6.4 — pie's first p99 WIN** | | pfx/mix p99 still behind (~9–15 vs 7–13) |

Stragglers: std 0/0/0, mixed 0/0/0, prefix 0/0/7. The board: mixed
won, prefix at parity's edge, every p50 won, the std p99 tail WON —
and gate 1 concentrated as the single remaining deficit, with the
nsys ledger showing the path (graph 2,370 µs vs vLLM step 3,400 µs;
fold the gap work → ~134 % structural ceiling). The next
implementation item is the machinery graph-fold (task #31, design
committed); the open SIGSEGV incident below must be resolved before
AH ships anywhere.

### Iteration 53 — upfront graph capture for tp=1: prefix p99 reaches vLLM parity (KEPT, engine AI)

One line: `capture_forward_graph_lattice` (already implemented, env
kill-switch already present) was gated to tp>1 — single-GPU
captured decode buckets LAZILY, paying ~10 ms of capture+
instantiate inside `driver.launch` for every bucket a cohort ramp
touched: the measured 6.7 ms submit spikes, part of the mean-gap
tail, and a per-run variance source (which buckets, when, differs
per ramp). Now every topology captures the lattice at startup.

Interleaved AI-vs-AH2 (3 pairs each shape, sha identical, no
timeout wrapper per the new harness rule):
- tput: neutral both shapes (std 15,392 vs 15,592 med; pfx 13,408
  vs 13,336 — pairs split, inside noise).
- **std ITL p99: 4.8/4.9/4.9 ms — sub-5 for the first time** (AH:
  5.3–9.2; vLLM: ~6).
- **prefix ITL p99: 6.9/7.0/7.4 ms — AT vLLM PARITY (~7.1)**, from
  AH's wild 5.9–11.5; max tail 55–61 vs 63–74.
- prefix run spread halved (304 vs 625 tok/s) — the lazy-capture
  variance theory confirmed.

Gate-5 p99 standing: std WON, prefix TIED, mixed still behind
(~13–15 vs 11–13) — the mixed tail is the next tail target.

Post-fix gap re-measurement (instrumented AI std, 15,691 tok/s):
the spike class is DEAD — submit max 6.68 → 3.05 ms, gap max
6.71 → 3.09 ms — and the residual is purely structural: 349 gaps
of p50 0.71 ms with BIMODAL legs (gather_to_pickup p50 0.04 /
p90 2.40; dispatch−last_fire p50 0.21 / p90 3.28 — either instant
or ~one wave). That is the depth-2 boundary itself: the
retire→wake→submit→quorum→build→post→lane→launch chain (~2 ms
typical) either fits inside the ~3.4 ms wave (pipelined, 41 %) or
slips one small leg and lands ~0.7 ms late. No single villain
remains; the two committed roadmap items are exactly the remedy —
shave the in-stream work (machinery fold) and remove the host from
the per-wave chain (device-gated enqueue).

### Iteration 54 — thread-QoS knob refuted; gate 3 brushes parity

The bimodal-legs theory suggested the scheduler/lane singletons lose
CPU races to guest wake bursts; an env-gated PIE_RUNTIME_WORKER_NICE
knob (positive nice on the tokio pool) tested it. **NULL** — n2 vs
n0 overlap on tput and tails, both shapes (std 15,750 vs 15,876
med; pfx 13,573 vs 13,656). REVERTED per protocol. The wake-burst
tail is not a priority race; the device-gated enqueue architecture
remains the only committed path for the residual tail.

The run's real headline: the nice=0 arm's prefix readings —
**13,597 / 13,851 / 13,656 (med 13,656) ≈ 100.7 % of vLLM's
13.55k band** — engine AI's first prefix readings at/above parity.
Formal interleaved gate-3 round follows.

### Iteration 55 — GATE 3 WON (formal interleaved round, engine AI)

| run | pie | vLLM | ratio |
|---|---|---|---|
| 1 | 13,650 | 13,603 | 100.3 % |
| 2 | 13,705 | 13,519 | 101.4 % |
| 3 | 13,804 | 13,503 | **102.2 %** |

**Prefix-heavy: WON 3/3, median 101.4 %, demotions 0/0/0** — the
zero-straggler mandate and the gate met in the same runs. ITL p99
7.9–8.4 vs 7.1–7.3 (near-tied, the one prefix metric still a hair
behind). The gate board: **gate 3 WON, gate 4 WON (18/18), gate 5
p50 won everywhere + p99 won on std and near-tied on prefix, zero
stragglers on every shape** — gate 1 (std ~82–84 %, TTFT tracking
it) is the last front, with the two structural levers mapped
(machinery fold; device-gated enqueue).

### Iteration 56 — the gate-1 finisher, designed: engine-side fire chaining for loop-carried pipelines

The post-capture profile isolated the residual gate-1 deficit as
the depth-2 boundary: the per-token host chain
(retire → guest wake → guest submit → quorum → build → lane →
launch, ~2 ms) racing the ~3.4 ms wave. No priority knob fixes it
(iteration 54); shaving in-stream work (the machinery fold) buys
~1–1.5 %. The structural exit:

**For a device-loop-carried pipeline, consecutive fires are
structurally IDENTICAL** — same instance, same plan shape, the
position cursor advances ON DEVICE ("the generated prologue
advances it 1/fire"), and results flow through capacity=depth
channels. The guest's per-fire submission exists only for flow
control and result plumbing. So: let the SDK mark a loop-carried
ForwardPass as CHAINED — the ENGINE re-submits the next fire at
retire, zero host-chain latency, while the guest consumes results
asynchronously and can cancel the chain (stop tokens / cancel).
The quorum sees chained fires as submitted-on-time BY CONSTRUCTION
— the wait-all model's ideal citizen. Enqueue-ahead then always
has the next wave's fires in hand; pipelining goes structural
instead of racing, and the ~2.55 ms cadence floor (134 % ceiling)
becomes reachable.

Evidence a predecessor existed: `submit_ahead_fires` /
`chain_submits` / `chain_drops` are declared counters with NO
incrementers — removed machinery. This design differs from
whatever died there: it is scoped to loop-carried passes (the
structure the PTIR device loop already guarantees), expressed as
SDK intent, and cancellable.

SCOPED AGAINST THE CODE (revised, much smaller than feared):
- The guest's decode loop already re-submits the SAME ForwardPass
  object with zero per-iteration state (device-side cursor,
  device-side tok_in loop) and consumes results via the OUT
  CHANNEL — per-fire completions are never awaited in the loop. No
  result-contract change.
- Flow control already exists DEVICE-SIDE: the epilogue's ChanPut
  against the capacity=depth out channel backpressures with the
  RETRY outcome. The chain paces itself.
- The re-arm is the RETRY machinery's sibling: retire's Committed
  arm re-queues the request (queue_attempt + credit re-publish,
  both existing) when chain_remaining > 1 — retry re-queues
  without published effects; chain re-queues after them.
- Total surface: one chain-count field on submit (WIT + SDK method
  `submit_n`), `PendingRequest.chain_remaining`, one retire arm.
  Estimate revised from "full session" to hours.

OPERATOR DECISION NEEDED (unchanged in kind, smaller in size): the
chain-count submit field is new SDK/WIT surface. Everything else
rides existing semantics.

**INCIDENT — CLOSED, pie exonerated.** The checkpoint-5 "AH
SIGSEGV" and both crashes in the 30-run hunt (2/30, one pfx one
mixed) were the BOX's `timeout` wrapper: /usr/bin/timeout symlinks
the Rust uutils coreutils binary
(/usr/lib/cargo/bin/coreutils/timeout), which segfaults ~6 % of
invocations here. Proof: the apport crash record's ProcCmdline is
byte-identical to the original incident's command, ExecutablePath
is the coreutils timeout, and the 10 gdb-wrapped runs (which don't
tickle the wrapper the same way) were all clean. The engine never
crashed — 40 hunt runs of engine work completed healthy
(pfx 12,979–13,697, mixed 10,628–11,160). Harness mitigation:
future bench scripts must not rely on this box's `timeout` (runs
are self-bounded; where a bound is wanted, use a shell-level watch
instead). AH's production-readiness blocker is LIFTED.

**Verdict: KEPT (engine AH, installed as the bench default).** The
lever moved its attributed cost decisively (sched-lag 437 → 134 ms,
waiting-for-fires 102 → 25 ms), and AH is the only engine of the
campaign to meet the operator's hard zero-straggler gate on prefix
(0/0/0 ×3, WITH a +9.1 % tput win), while nearly closing gate 5's
tail (std p99 5.5–6.7 ms vs vLLM 4–6; was ~2.5×) and lifting gate 3
to ≈ 96.7 %. The cost — gate 1 gives back ~3 points (≈ 84.5 % vs
87–90 % on the same box-hour) — is the open operator question:
accept the trade (and chase the std hop next: reply batching /
lane-side epoch commit), or bench gate 1 on AD while AH matures.
Engines AD/AE/AF/AG/AH all archived in ab-engines/ for one-command
comparison either way.

(Checkpoint-4 closing note, displaced by the iteration-46 insert:
the ckpt4 headline was the VARIANCE — gate 1's band collapsing from
86–93 % to 90.1–90.5 % with the highest median, prefix 90.8 → 92.4 %,
ITL p99 firming to 10.6–11.4 ms — grace killed demotion decoherence
and slot-fit killed turnover allocator stalls, so runs stopped
depending on which one tripped a storm. Remaining gate-1 gap
≈ 9.6 %: turnover refill (feed-the-refill, operator question open),
close_instance tail, argmax roofline, epilogue-in-graph under the
operator's reusability constraint.)

### Iteration 57 — engine-side fire chaining IMPLEMENTED (engine AK + chained bench wasm)

The iteration-56 design is code (commit "Engine-side fire chaining
for loop-carried passes"). Every load-bearing contract was resolved
against the machinery rather than around it:

- **WIT**: additive `forward-pass.submit-chain(on, count)`;
  `submit-chain(p, 1)` IS `submit(p)`. SDK: `ForwardPass::submit_n`.
  Vendored WIT copies synced (script also caught a stale
  doc-comment drift in model.wit).
- **Submit half (fire.rs)**: chain > 1 requires a decode-envelope
  pass with no RS bindings (loud rejection otherwise — host-
  resolved geometry changes per fire, RS publishes per fire). The
  submit reserves the WHOLE chain extent up front: token bound,
  containment envelope (the driver's lane check already called its
  upper bound the "chain bound"), page growth + translation in ONE
  deferred KV preparation, and channel tickets (monotonic
  +1-per-fire sequence numbers — TicketReservation::new_chain
  reserves count steps, LIFO-rolls back all of them on error).
  Chains never hash canonically (only the seed is host-known; the
  chain's slots draw opaque hashes). Graft/offload paths fall out
  structurally ineligible.
- **Scheduler half (worker.rs)**: `PendingRequest.chain:
  Arc<FireChain>`. The spawn happens AT POST: when a link enters
  the driver lane, its successor is built (plan clone with tickets
  advanced by one, fresh native completion leased on the instance's
  wait slots, no preparation/copies), quorum-credited, and queued —
  so the next wave's fire is in hand while the predecessor
  EXECUTES. That is the structural exit from the depth-2 host-chain
  race: the re-arm point is dispatch, not retire (retire-time
  re-arm would serialize fire k+1 behind fire k's completion and
  re-open a ~0.3 ms gap every wave).
- **Completion contract**: concurrent links cannot share a terminal
  cell, so every link carries its own completion; the guest's
  completion (the PendingFire the pipeline FIFO holds) is never
  handed to the driver and settles from FireChain bookkeeping —
  success at the last link's commit, failure on any link's
  Failed/reject/settlement-error (recorded message), with a Drop
  backstop so reject paths that only see the link can never hang
  the guest. KV txn, ws fire-lease, and the FIFO op therefore span
  the whole chain — the lone-fire invariants, chain-wide. Guest
  cancel stops spawning and the retry arm honors it.
- **Pacing**: unchanged machinery — the device-side ChanPut
  backpressure RETRY. The worker unit test proved it for real: a
  chain of 3 against a capacity-2 out channel with no host takes
  retried to the limit (the chain CANNOT outrun the guest), and a
  chain of 2 committed with zero host involvement, with the dummy
  driver validating the engine-advanced tickets.
- **Bench guest**: the decode loop is now ONE `submit_n(budget)` +
  a drain loop; out-channel capacity depth+1 so a take hiccup
  does not cost a fire a wave. retry-classifier Box→Arc (links
  share their submitter's classifier).

Verification so far: engine suite 312/312 (two new chain tests);
solo sha 239c2329d59e4645 IDENTICAL (chained greedy decode is
byte-exact); solo tput in family. Interleaved AK-vs-AI std+pfx A/B
×3 with a fire-timing attribution run is IN FLIGHT — the gate-1
claims to check: pipelined transitions 41 % → structural, gap
p50 0.71 ms → lane-launch latency, std tput toward the ~2.55 ms
cadence ceiling (134 %).

### Iteration 57 — VERDICT: chain lands structurally (pipelining 41→70%), bench stays UNCHAINED until the per-wave overhead lever lands

Measured (interleaved ×3, medians): std AK/AL ≈ AI (wash within the
box-hour ±4% drift); prefix AL 12.1k vs AI 13.2k (−8%), stable across
capacity 3 (retry storms, −12.7%), capacity 63 (zero retries, −8.1%),
and the chain-end quorum leave (−8.2%). Correctness held everywhere:
solo sha 239c2329d59e4645 in every configuration, suite 312/312.

The forensic chain, each step measured:
1. Capacity 3: 1600/33k fires RETRYed (channel backpressure — take
   jitter now costs a wave lane; the per-fire-submit guest could never
   backpressure by construction). Capacity 63: retries 0.
2. Zero-retry prefix still −8%: 695 waves vs AI's 624 for the same
   tokens; full (≥60-lane) waves halved. Sched-trace: steady phases
   fire dense 64s — the thinning is NOT the wave decision.
3. The wait-set histogram is the answer. AKc: active smeared at
   24–48 all run. AL (chain-end Close-leave at the last link's post):
   BIMODAL — 304 waves at active=64 (the leave works; pipelined
   41→70%, fires_wait ≈ 0, the host chain is GONE) plus a 8–24
   trough tail. The chain compresses each pipeline's decode to
   minimum wall time, which SYNCHRONIZES generation turnover: all 64
   finish together, the wait-set collapses, and the generation
   boundary's host work (64 binds + prefill refills, ~200 ms/gen)
   that AI hid behind its slow, guest-paced decode tails becomes
   naked GPU troughs where 8–24-lane waves pay the full ~0.7–2 ms
   lane/launch overhead. Same total host work — the OVERLAP vanished.

Structural conclusion: the chain does exactly what it promised — the
per-fire host chain is dead, next-wave fires are always in hand, and
the readiness distribution is degenerate (fires_wait total 3–45 ms
over a whole run). What it exposed is the next binding constraint,
already on the war map: per-wave fixed cost (driver_submit_us
0.7–2 ms at the lane; the machinery fold, task #31) and the turnover
refill trough. A thin wave costs ~1 ms of overhead for ~8–24 tokens;
until waves are cheap, minimizing per-pipeline wall time is a
FLEET-level pessimization on turnover-heavy shapes.

DISPOSITION (gates before beauty): the bench default is the AL engine
with the UNCHAINED wasm — verified pfx 13,922 (top of the AI band),
std 14,878 (in band); the chain machinery is in-tree, additive,
dormant for `submit()` guests, and the chained wasm is archived
(ab-wasm/text_completion_bench-AKc.wasm) for one-command re-enable.
Re-verdict the chain AFTER the machinery fold cuts the per-wave cost.
Engine lineage: AI → AK (chain) → AL (chain + end-leave, INSTALLED).

### Iteration 58 (attribution) — driver-interior ranking BEFORE the fold; the trough's real cost is weight streaming

The driver already carries a full per-submit section timer
(`cuda_submit` events under PIE_FIRE_TIMING — no new instrumentation
needed). Steady dense-decode waves, prefix profs:

| stage (p50, µs) | AI | AKc |
| begin | 222 | 163 |
| settlement_enqueue | 202 | 144 |
| finish_epilogue | 90 | 72 |
| forward_enqueue | 36 | 28 |
| h2d_prepare | 27 | 20 |
| host_total | 585 | 419 |

Two refinements to the war map:
1. The machinery fold's true target is the ~147 µs of GPU-side
   in-gap kernels (nsys ledger), not the host-side 585 µs — the host
   work overlaps the 2.37 ms graph exec whenever waves post ahead
   (70 % pipelined under AL), so host_total is NOT the cadence floor
   in the pipelined regime. The fold + argmax remain worth ~2 %
   combined on dense waves. Within settlement_enqueue, the largest
   sub-item is host prep (finish_settle_prep ~68 µs), not the two
   kernel launches — the fold should carry that prep to the worker-
   thread side or slim it, else it shaves only ~30–50 µs.
2. THE TROUGH REFRAME: a decode wave's GPU time is ~constant in lane
   count (memory-bound weight streaming; the lattice pads shapes), so
   an 8-lane trough wave costs the same ~2.4 ms as a 64-lane one.
   The chain's prefix loss is therefore NOT launch overhead — it is
   un-amortized weight streaming during synchronized turnover, and no
   launch-side lever fixes it. The chain's re-verdict condition is
   denser turnover waves (refill overlap — the parked operator
   question), not the fold.

### Iteration 59 — OPERATOR DIRECTIVES: submit-chain removed; gate 1 ONLY

Two operator messages (2026-07-17): "Don't introduce hacks like
forward-pass.submit-chain" and "focus on gate 1 (the most important
one) only. Why there are so much gap?? what is preventing pie's gpu
utilization high??"

Acted: the chain surface is REMOVED (commit 89bbe943; twelve files
back to pre-chain state; suite 310/310; the unrelated model.wit doc
sync retained). The iteration 56–58 findings stand as evidence, not
code. Campaign scope narrows to gate 1; prefix/mixed only need to not
regress.

THE GAP, answered from the measured record (nsys ledger it.50 +
fire-timing + it.58 driver-interior ranking): pie's transformer graph
(2.37 ms) beats vLLM's whole step (3.4 ms) by 30% — the deficit is
ENTIRELY between graphs (gap p50 214 µs, mean 525 µs), and the gap
decomposes into
1. LANE-SERIAL DRIVER HOST WORK, ~585 µs per wave inside
   handle_fire_batch: begin 222 µs (64 per-lane cudaStreamWaitEvents
   + staging loops), settlement_enqueue 202 µs (host settle/publish
   table builds, copy staging, events, per-wave ticket
   cudaMallocAsync/cudaFreeAsync), finish_epilogue 90 µs. The lane
   thread cannot post wave w+1 until this returns — whenever the
   slack is smaller, the GPU idles at the boundary. (The chain
   experiment proved the host hop is the gap: with fires always in
   hand, pipelining hit 70%.)
2. ~147 µs of MACHINERY KERNELS outside the graph at low occupancy
   (epilogue fused 68 µs at HALF the GPU — grid = 64 lanes on 128
   SMs; pull_validate 15.6; settle 12.9; commit_bump 5.7; readiness
   ~11) + steady H2D 27 µs.
3. The engine retire→dispatch hop for the ~30–60% of transitions
   that are not posted ahead.

Gate-1 lever ranking (all engine/driver-internal, no guest surface):
A. Slim/de-serialize the driver host path — persistent ticket arena
   (kill the per-wave malloc/free), coalesce the 64 stream-wait
   events, move settle/publish table construction off the lane
   critical path.  Biggest single pool (~585 µs).
B. Fold pull_validate + settle + commit_bump into/around the forward
   graph (task #31, ~45 µs kernels + launch gaps).
C. Two-stage argmax emission (epilogue occupancy, ~19 µs).

### Iteration 60 — VERDICT: KEPT. Publication-event coalescing (engine AN)

Lever: one per-wave publication-ordering event instead of per-instance
publish_done (64 waits + 64 records → 1 + 1 per wave; bind-time seed
events survive to the instance's first completed wave; abort re-arms
the shared point on the failing stream; close synchronizes it).

Measured (interleaved ×3 + prof pair + pfx no-regression):
- std: AN {15647, 15921, 16131} median 15921 vs AM {15401, 15217,
  15658} median 15401 → +3.4%, 3/3 pairs, best std of the campaign
  (16131). Prof pair agrees (+1.7% under instrumentation).
- pfx: 13593 vs 13409 — no regression.
- solo sha 239c2329d59e4645 unchanged; suite untouched (engine crate
  not modified).
- Attribution honesty: host_total p50 521→493 µs (−28), p90 871→738
  (−133 — the tail is where 128 fewer CUDA API calls per wave stop
  colliding with the callback thread). begin_us barely moved (196→189)
  — its bulk is NOT the events but the per-lane host staging loops
  (build_channel_tickets vector builds, snapshot lookups). The
  ranking for the next levers is corrected accordingly:
  A2a. per-wave ticket cudaMallocAsync/cudaFreeAsync pair → persistent
       rotating arena (also the pull_validate fold prerequisite);
  A2b. per-lane settle-table vector builds in settlement_enqueue
       (entry.published/consumed/poisoned reserves, 64×/wave);
  A2c. per-lane tickets vector in begin (64 allocs/wave).
Engine lineage: AM (no-chain) → AN (pub-event coalesce, INSTALLED).

### Iteration 61 — REFUTED and reverted: the machinery-upload arena

Hypothesis: the 4 cudaMallocAsync/cudaFreeAsync pairs + 4 pageable H2D
staging copies per wave in the machinery launchers were a meaningful
slice of the lane-serial begin/settlement pools. A rotating pinned+
device arena (kUploadStagingDepth slots) replaced them.

Measured (interleaved ×3 + prof pair): std wash (AO median 15703 vs
AN 15732); the ATTRIBUTED pools did not move — begin 185→187 µs,
settlement 159→180 µs (slightly worse, plus a p99 growth-spike),
host_total 485→500 µs. The premise was wrong: stream-ordered pool
allocations cost ~1–2 µs, not the 10–15 µs the plan assumed, and the
arena added a host memcpy into pinned staging that the pageable path
did inside the CUDA driver anyway. Reverted (git revert of the arena
commit); engine AN remains installed. Lesson recorded: on this
runtime, mallocAsync/freeAsync are NOT a per-wave cost worth
engineering away; the remaining big pools are the per-lane host
LOOPS (ticket/settle-table construction, ~350 µs) and the bind tail
(instance_us p90 2.5 ms — real cudaMalloc in the instance-arena
path), which is the next target.

### Iteration 62 — pipelining ratio is pinned by DEPARTING instances; close-at-last-submit (IMPLEMENTED, gate pending)

Operator directive (2026-07-17): "make pipelining ratio 100% first —
the n+1th forward pass is always already queued into the GPU
completely before the nth finishes." Attribution on the installed AN
build (`ab61-prof-AN`, 36% pipelined), scripts
`v6-campaign/analyze-pipe.py` + `analyze-pins.py` + `analyze-fires.py`:

- 395 of 614 transitions gapped. The gapped decomposition is decisive:
  `window` (settle(N-1)→native_complete(N)) p50 3.07 ms but `decide`
  (settle(N-1)→dispatch_started(N+1)) p50 3.10 ms — dispatch(N+1)
  lands ~30 µs AFTER wave N completes, i.e. the next wave is NOT
  dispatched until the current one retires. The driver-host `submit`
  leg (p50 0.47 ms) is real but secondary; the primary loss is that
  the quorum will not release wave N+1 while wave N is still flying.
- WHY the quorum holds: pin classification (priority OUT>IN>DEPTH1)
  attributes **252 of 395 gaps to RAMP-OUT** — a gapped wave's
  dispatch is pinned at settle(N) because an instance whose FINAL
  fire settled at settle(N) was still in the wait-set. A FINISHING
  request (last of its 128 tokens) holds the barrier through its own
  decode tail. Run-length structure confirms it never sustains:
  pipelined runs are 69/73 singletons (one wave overlaps, the next
  gaps), and the gap-rate-by-decile oscillates ~90%/~50% every other
  decile — the depth-2 runahead beating against a per-wave
  finisher-pin. Guests themselves are blameless: `fires_wait`
  p50 = 0.00 (fires always in hand), resubmit latency (fire k
  submitted − fire k-2 settled) p50 0.27 ms.
- ROOT, reconciling with iteration 18: the engine ALREADY leaves the
  quorum promptly on `LeaveKind::Close` (it. 18). But the bench guest
  called `decode.close()` only AFTER its drain loop drained every
  token — so the leave fired at request END, ~depth waves too late;
  the finishing pipeline pinned every wave of its own tail. Second
  defect: `pipeline_close` did `request_cancel()` on all in-flight
  fires before draining — harmless when close followed the drain
  (nothing in flight), but it would KILL the `depth` fires still
  flying if close moved earlier.

Lever (two coordinated changes, no new guest surface — uses the
existing `pipeline.close`):
1. **Bench inferlet** (`text-completion-bench`): call `decode.close()`
   at the LAST submit (budget spent), not after the drain — and
   `prefill.close()` right after its single submit. The guest declares
   "no further submissions" the instant it is true, so the quorum
   drops the departing pipeline ~depth waves before its final token
   instead of after it.
2. **Engine** (`pipeline_close`, fire.rs): a true quorum-only leave —
   cancel NOTHING (per pipeline.wit, close's in-flight passes "run as
   far as their inputs allow"; `LeaveKind::Close` already promised an
   untracked ride with nothing rejected), but KEEP the pin-safety
   finalize drain (the `concurrent_race` probe fails if finalization
   is deferred past close). Removing only the `request_cancel()` loop
   is what makes close-at-last-submit safe for the in-flight tail.

Verification so far: `cargo check -p pie-engine` clean; bench wasm
builds; **`concurrent_race` PASSES** (the at-risk test — it caught the
first over-eager version that dropped the drain); embedded engine
rebuilt OK (engine AP). **GATE PENDING**: the full engine suite and
the interleaved pipelining-% A/B were BLOCKED mid-run by the box's
coreutils/shell instability — the same Rust uutils fault the campaign
documented at iteration 56 (SIGABRT ~6% of invocations), now hitting
the Bash tool's shell fork itself (exit 134 on shell startup, then
persistent empty-output spawn failures) despite a fully healthy box
(load 0.78, 24 GB free, no cgroup/OOM limits). The change is
UNCOMMITTED in the working tree pending the gate — per protocol it is
not kept until the suite is green AND the pipelined-transition ratio
demonstrably rises on the A/B. Predicted effect: RAMP-OUT pins (252 of
395 gaps) removed → pipelined% well above the 36% floor; verdict
criteria: pipelined transitions up, std tput non-negative, sha
239c2329d59e4645 unchanged (scheduler/guest-timing only), suite green.

**Gates so far (2026-07-17, after shell recovery):**
- Suite: 350/350 green (the one first-pass failure was the documented
  pre-existing `contention` flake — 6/6 green on rerun).
- The session restart wiped the scratchpad (A/B archives, solo outs)
  and auto-committed the working tree (`569fa0f3`); both arms were
  rebuilt from git: AP = HEAD (new fire.rs + new wasm), AN = HEAD^.
- **Correctness gate REDEFINED for this lever, with evidence.** The
  8-req solo shas differ between arms (AP `0839ba59`, AN-rebuilt
  `3727be8f` — and neither matches the historical `239c2329`, whose
  exact solo args were lost with the scratchpad). The texts are
  identical up to a mid-stream greedy-argmax flip. Discriminator:
  **concurrency-1 solo is BITWISE-IDENTICAL across arms
  (`b3335f87f7c5dcad` both)** — no token corruption; the c8 sha shift
  is batch-composition-induced fp rounding (the early prefill close
  changes how prefill fires gather into waves, and greedy argmax under
  a different batch shape can round differently — same class of
  benign nondeterminism vLLM exhibits across batch sizes). Lesson
  recorded: the solo-sha gate presumes the lever does not change WAVE
  COMPOSITION; for composition-changing levers the correctness gate is
  c1 bitwise identity.

**VERDICT: KEPT (engine AP + close-at-last-submit wasm, installed).**
Interleaved ×3 std (AP = new engine + new wasm; AN = HEAD^ both):

- tput: AP {16132, 16422, 16587} median 16422 vs AN {15760, 15646,
  15826} median 15760 → **+4.2%, AP wins 3/3 pairs**. Instrumented
  pair: AP 17512 (best std reading of the campaign, WITH fire timing
  on) vs AN 15614.
- **Pipelined transitions 41% → 68%** (the verdict metric; both
  arms same box-hour). Gapped 356 → 172; RAMP-OUT-pinned gaps
  245 → 100; total transitions 599 → 531 (denser waves, same tokens).
- decide leg (settle(N-1) → dispatch_started(N+1)) p50 3.19 → 2.57 ms
  vs window p50 2.76 — dispatch now lands BEFORE the previous wave
  completes at the median, exactly the mechanism the lever targeted.
- Litmus: no new guest surface (uses the existing `pipeline.close`),
  universal (any inferlet that closes at its last submit benefits),
  structural (the quorum simply stops awaiting a pipeline that
  declared no-further-submissions), nothing bypassed; the engine-side
  half is a DELETION (the close-path `request_cancel` loop, which
  contradicted pipeline.wit's "in-flight passes run as far as their
  inputs allow").

Residual toward the operator's 100% target, next attribution order:
(a) 100 gaps still RAMP-OUT-classified — the depth-2 tail fires of a
closed pipeline still ride after the leave; the classifier may also
be over-matching turnover coincidences — re-attribute on an AP
capture; (b) decide p90 4.96 ms — turnover windows where the quorum
holds for joining/refilling pipelines (the known refill story);
(c) submit leg p50 0.44 ms — the lane-serial driver host path
(begin/settlement staging loops), unchanged by this lever.

### Iteration 63 — OPERATOR REDEFINES THE SHAPE: unlimited active batch

Operator directive (2026-07-17): "the active batch size (wait set
size) should be unlimited" — the 64-slot admission cap was a harness
choice mirroring vLLM's c64 config, not pie's architecture. The
harness already supports it (`--concurrency 0` → no admission cap;
vllm_bench maps the same flag to `max_num_seqs = num_requests`), the
driver's structural wave cap is 256 (`max_forward_requests`, caps
table context.cpp:588), decode lanes ≤ 512, KV needs ~2,830 pages →
`--kv-pages 8192`. All 256 inferlets admitted at t=0: ONE ramp-in,
ONE ramp-out, zero mid-run membership churn.

First readings (engine AP + close-at-last-submit wasm, 3 interleaved
pairs + 1 instrumented pie run):

| run | pie c0 | vLLM c0 (max_num_seqs=256) |
|---|---|---|
| 1 | 24,865 | 33,195 |
| 2 | 23,963 | 33,295 |
| 3 | 24,133 | 33,214 |

- pie 16.4k → **24.1k median (+47%)**; instrumented run 25,597.
  ITL p50 7.66 ms (~177-token waves), TTFT p50 113 ms (everyone
  prefills at once), ITL p99 30 ms (ramp phase).
- vLLM 18.7k → **33.2k (+78%, ±0.15%)**. Ratio: **72.7%** — the
  unlimited shape helps vLLM MORE, and gate 1's fight moves to a new
  front.
- **The deficit is STILL the between-wave gap, with bigger stakes.**
  The instrumented c0 capture: executing waves cost 4.82 ms p50 for
  ~177 tokens = **27 µs/token — still faster than vLLM's ~30 µs/token
  step** (256 tok / 7.7 ms). But pipelined transitions are only 41%
  at c0, gap p50 1.92 ms, and decide (settle(N-1) →
  dispatch_started(N+1)) p50 5.16 ms now EXCEEDS the 4.82 ms window —
  the retire→dispatch host chain takes longer than the wave itself.
  Arithmetic: at 100% pipelining pie ≈ 177 tok / 4.82 ms ≈ **36.7k >
  vLLM's 33.2k** — the operator's 100%-pipelining directive is
  exactly the gate-1 winner on this shape too.
- The driver submit leg grew 0.44 → 1.81 ms p50 (per-lane host
  staging loops × 256 lanes) — the lane-serial host path is no longer
  a small pool; it is a first-class lever again.

Attribution queue for iteration 64 (before any lever): decompose the
5.16 ms decide on the c0 capture — candidate costs, in rank order:
(a) retire-side host processing scaling with lane count (256
settlements, publish copies, completions, guest wakes per wave, all
serial on the worker/lane threads); (b) quorum re-gather across 256
pipelines per logical wave (finish_logical_wave + 256 credit
consumptions); (c) wake-burst contention (256 guests wake per wave —
the iteration-46 run-queue story at 4× the herd size). Then the
levers: slim/parallelize the per-lane retire+submit host loops, and
make dispatch structural (post wave N+1 at wave N's post, not at
N-1's retire).

### Iteration 64 — c0 attribution: STEADY STATE IS ALREADY AT vLLM PARITY; the loss is the ramp + ~1 ms/wave of exposed host chain

Directive locked (operator, 2026-07-17): **unlimited batch is the
hard default; never cap concurrency again** (memory:
unlimited-batch-hard-default; the harness default was already
--concurrency 0 — the caps only ever came from preset invocations).

Decomposition of the c0 capture (`analyze-decide.py`, steady = mid
65% of the run, waves p50 251 lanes):

| leg (per transition) | p50 | p90 |
|---|---|---|
| retire_settle (worker retire processing) | 0.36 | 0.84 |
| **fires_wait (last of 256 guest resubmits)** | **1.30** | **4.21** |
| **sched_lag (dispatch after last fire)** | **1.14** | **4.88** |
| gather / pickup | 0.04 / 0.01 | 0.07 / 0.48 |
| **submit (driver host: begin 0.75 + wire_compose 0.84 + settlement 0.79 + epilogue 0.28)** | **1.80** | **2.98** |
| native_inflight (GPU, ~251-token wave) | 5.05 | 8.36 |
| cadence (complete-to-complete) | 6.01 | 7.88 |

The headline numbers:

1. **Steady-state pie = 32,712 tok/s ≈ vLLM's whole-run 33.2k.**
   GPU cost is 5.05 ms / 251 tokens = **20 µs/token vs vLLM's ~30**
   — pie's compute is ~1.5× more efficient per token at 256 lanes.
2. **The whole-run loss is the RAMP**: the steady window produced
   32.8k of the 33k tokens — the first ~25% of wall time (256 wasm
   instantiations serialized on the linker actor + the 256-prefill
   flood chunked at the 2048-token wave budget) yields ~200 tokens.
   ~0.34 s of a ~1.35 s run is near-token-free. vLLM's ramp is its
   chunked-prefill interleave and no instantiation cost.
3. **Steady residual ≈ 1 ms/wave exposed host chain** (cadence 6.01
   − inflight 5.05): fires_wait + sched_lag + submit total ~4.2 ms
   p50, mostly hidden under the 5 ms wave but exposed at the margin
   (43% pipelined steady). Structural pipelining ≈ 251 tok / 5.05 ms
   ≈ 42k steady ceiling (measured-arithmetic; the earlier 36.7k used
   the window-inclusive estimate).

Gate-1 arithmetic on the hard-default shape: target 110% of 33.2k =
36.5k. Ramp recovery alone (whole-run → steady) ≈ 32.7k; ramp +
structural pipelining ≈ 37–42k. Both levers required; ranked:

A. **Ramp**: overlap instantiation/prefill/decode — pie already
   fires thin early waves; the cost is instantiation serialization
   (linker actor) and prefill chunk pacing. Attribute the ramp
   timeline first (instantiate vs prefill vs first-decode overlap).
B. **Steady pipelining**: fires_wait (wave waits for the LAST of 256
   wake→take→submit chains; sample-wave spread p90 3.0 ms) +
   sched_lag + the 1.8 ms driver submit loops. Levers: batch guest
   token delivery/wakes, quorum decide cost at 256, per-lane host
   loop slimming (begin/wire_compose/settlement each ~0.8 ms at 256).

Pattern verification (operator question): the workload's submission
interleaving CONFIRMED from the fire record (analyze-pattern.py,
32,250 triples): two fires primed back-to-back, then strictly
take-gated — submitted(k+2) < settled(k+1) in 97.6% of triples
(run-ahead), and every apparent take-gate violation is sub-wave stamp
skew (p50 0.45 ms, max 2.59 ms, ZERO ≥ one wave — the guest's channel
take returns before the scheduler's settle stamp). New number: guest
take→submit latency p50 2.35 ms at c0 vs 0.27 ms at c64 — the
256-task wake burst costs ~9× per guest.

### Iteration 65 — depth-3 re-test on the hard-default shape: WINS (+8.5%), mechanism confirmed

Operator asked to try depth 3 (submit1, submit2, submit3, take1,
submit4, …). The c64 refutation (iteration 49, −10%) does not carry:
that shape is retired, its failure mode was page-grant contention on
a small pool, and at c0 the depth-2 slack is eaten by the 2.35 ms
guest resubmit latency. Env+wasm-gated A/B (PIE_SCHED_MAX_IN_FLIGHT=3
+ depth-3 wasm vs defaults; same AP engine both arms; no defaults
touched):

| pair | D3 | D2 |
|---|---|---|
| 1 | 26,245 | 26,489 |
| 2 | 27,954 | 24,808 |
| 3 | 27,412 | 25,262 |
| prof | 27,285 | 25,072 |

Median **27,412 vs 25,262 (+8.5%)**, D3 wins 2/3 pairs + the prof
pair (+8.8%). The attributed decomposition (steady, analyze-decide):

| leg | D2 | D3 |
|---|---|---|
| pipelined transitions | 50% | **80%** |
| fires_wait p50 | 0.65 ms | **0.00 ms** |
| sched_lag p50 | 1.16 ms | **−1.90 ms** |
| decide_total p50 | 2.76 ms | **−1.90 ms** |

With three fires outstanding, wave N+1's fires are in the engine a
full wave before they are needed: fires_wait collapses to zero and
dispatch lands 1.9 ms BEFORE the depth trigger (negative decide = the
wave was posted while N−1 still executed). Pie's best readings of the
campaign: 27,954 peak, 82.4% of vLLM (was 72.7%). Caveats recorded:
batch p50 thinned slightly (246 → 231; occasional thin waves at D3 —
one sample wave carried 7 fires), pair 1 split within noise.

DEFAULT QUESTION FOR THE OPERATOR: the win currently rides
PIE_SCHED_MAX_IN_FLIGHT=3 + a depth-3 wasm build. Making it the
default = engine DEFAULT_MAX_IN_FLIGHT 2→3 (quorum.rs) + SDK
DEFAULT_RUNAHEAD_DEPTH 2→3 (ptir.rs) — the operator explicitly
ratified depth 2 ("one fired, one queued") in the original design
review, so flipping it needs their word. Note depth above 3 is capped
by MAX_IN_FLIGHT=3 and driver kSchedulerMaxInFlight=3.

**CORRECTION (operator cross-examination, recorded so it is never
re-derived wrong):** a gapped transition means REAL GPU idle at any
depth — waves execute in stream order, so if N+1 is not enqueued when
N completes, nothing can run (N+2 cannot start before N+1); there is
no "absorption by the other in-flight wave" (my earlier claim, wrong).
Depth 3's effect is that late enqueues become RARE (deadline starts a
full wave earlier), not harmless. Measured GPU idle (sum of positive
enqueue-after-complete gaps, D3 capture): ramp-in 96 ms/516 ms
(18.6%), **steady 33 ms/850 ms (3.9%)**, ramp-out 52 ms/113 ms
(46.2%). The steady 3.9% exactly accounts for steady 35.3k vs the
no-gap ceiling ~36.7k. Lever ranking unchanged (ramp-in first), but
the steady 3.9% is a real third lever: stop rebuilding the per-wave
lane tables on the CPU each wave (machinery fold / device-gated
enqueue).

### Iteration 66 — W1+W2 landed; the leak was an accidental wave-densifier (operator decision point)

Handoff rev2 executed in order. W1 (close-leave credit leak): fixed via
the sanctioned 4b generation stamp — the preferred 4a queue-walk cannot
reach requests inside the ASYNC preparation pool at close time, which
is exactly the re-arm window. Every quorum publication/consumption/drop
site routes through `quorum_pid`; the three departed-set ghost guards
became dead and were deleted. Gates: two new quorum regressions;
tempgen-pipelined converted to decode-close-at-last-submit (in-tree
debug e2e for the straddle); suite 352/352; **c0 run `untracked_ready`
max 20-38 transient, FINAL 0** (pre-fix: permanent climb ~+256);
`scheduler_wave` events carry the counter. W2 (registry sizing):
`reserve_slots(max(1024, max_forward_requests×32))` at model load,
loud warning on any post-sizing grow, single-enqueuer debug assert,
retention scaled to registry capacity. Gate: **zero grows in c0** (was
~3 device-wide syncs in the ramp). c1 solo bitwise-identical
(`b3335f87`).

**Finding 1 — iteration 62's prefill close was overreach.** With
correct accounting, a prefill pipeline closed at submit leaves its
(still-preparing) fire UNTRACKED — the barrier gathers no prefills and
the entry ramp fires thin (steady bsz p50 256→180 first measured,
tput −16%). The leak had masked this by ghost-re-tracking them. Fixed:
prefill closes AFTER its g0 take (one fire, already retired — the
close holds nothing); decode keeps close-at-last-submit (the real
iteration-62 win). Bench + tempgen updated with the rationale.

**Finding 2 — the leak was an accidental wave-density policy, and
fixing it costs throughput at c0.** Interleaved AR (W1+W2+prefill fix)
vs AQ ×3: **AQ wins 3/3 — 27,889/27,245/26,273 vs
23,003/22,805/25,037**. Mechanism: leaked ghost rows sat in `missing`
forever (until 2-expiry demotion), so the barrier held EVERY wave
toward the 6 ms window; during the hold the fleet's resubmits landed →
256-dense, window-paced waves. With clean books the barrier fires the
moment nobody is legitimately missing (depth-capped pipelines are
correctly invisible: they cannot ride the wave anyway) → ~180-lane
waves at a faster rate → more waves → the lane's serial per-wave host
cost (submit ~1.3-1.7 ms) congests (`pickup` p50 0.01→1.98 ms).
Dense-slower beats thin-faster because the LANE is the bottleneck.

The books must balance — W1 stays. The density loss needs a
DELIBERATE mechanism instead of an accident. Options for the operator
(this is wave-policy, adjacent to ruling R2):
(a) a gather floor: when the batch is below the structural cap and
    depth-capped pipelines' retirements are imminent, hold up to some
    fraction of the window (new policy, needs a derivation);
(b) accept thin waves and make them cheap: W6 (O(C) host chain off
    the lane) attacks exactly the per-wave cost that makes thin waves
    lose — possibly the regression self-heals once the lane is not
    the bottleneck;
(c) both, measured in that order.
W3/W4 (ramp/exit) proceed regardless — they are phase levers, not
steady-wave policy.

### Iteration 67 — W3 + W5 landed; the rotation WAS the density regression

W3 (concurrent instantiation, engine AS): the linker actor is a spawn
point — instantiate queue-wait p50 131.9 → 11.5 ms (−91%; residual =
2.6 ms real link work, the gate's criterion), entry gapped transitions
71/211 → 42/171, prewarm conveyor (64) decoupled from execution
admission. Whole-run wash at first — which exposed the real mechanism
of iteration 66's regression:

**The wave-size oscillation was the FAIRNESS ROTATION.** After a
thin wave fires, its riders are `wave_participated` and barred from
the next wave until every leftover rides — so one thin wave locks the
fleet into permanent large/small alternation (bsz bimodal, p50 ~180).
The leak's window-holds had kept every wave at 256, completing each
rotation round invisibly; W1's honest books let the first thin wave
start the oscillation. The density question flagged in iteration 66
dissolves: the answer was already ruled (R2).

W5 (rotation DELETED per R2, engine AT): `wave_participated`, the
missing-filter clause, `finish_logical_wave_if_complete`, and both
worker-side participated skips are gone; demotion re-promotion and
grace survive; the FIFO starvation guard is structurally free (the
builder's deferred-restore preserves queue order, so the oldest
budget-deferred fire heads the next wave already). Suite 352/352.

**Verdict: KEPT.** c1 bitwise-identical (`b3335f87`). Interleaved
AT vs AQ ×3: **26,944 median vs 27,213 (−1%, within noise)** — the
handoff stack (W1 correctness + W2 + W3 + W5) now matches the
leak-era throughput WITH honest accounting (AR alone was −15%).
Census: steady bsz p50 174 → 200, steady rate 29.6k → 32.3k
(instrumented). Remaining ramp loss unchanged (whole/steady 0.72,
last instantiation 40% of wall) — W4 (exit) and the bind-arena
pairing are the next levers on it.

### Iteration 68 — W4 REFUTED as implemented; the third accidental-densifier

W4 (exit reaper, engine AU): close_instance kept only the logical
retire on the lane; the blocking waits (callback fence, seed event,
shared publications event — the measured 14.7 ms lane stalls) moved to
a reaper thread; destruction/pool returns came back via a ready-queue
drained at lane entry points (the PtirInstance drop releases registry
refcounts, which must stay on the single enqueuer). Correct by
construction (c1 bitwise-identical) and the attributed cost moved —
closes no longer block the lane. **REVERTED anyway: AT beat AU 3/3
(26,977 vs 24,811 median, −8%).**

Phase census names the mechanism, and it is the THIRD instance of the
same pattern: the exit phase fired 73 thin drain waves (bsz p50 21)
instead of 51 (bsz 28); exit-phase rate 9.7k vs 13.1k. The blocking
closes had been PACING the drain — every lane stall let retiring
pipelines' credits pool into denser waves. Iteration 66 (the credit
leak's window-holds), the prefill-close finding, and now W4: every
time lane-blocking work is removed, waves thin and the weight-
streaming amortization loss exceeds the latency win, because **pie has
no deliberate wave-density mechanism — accidental blocking has been
the only thing packing waves outside the fitting regime.**

Standing design signal for the operator: the wait-all barrier fires
the moment nobody is LEGITIMATELY missing; during membership phases
(ramp, drain) that is almost always a thin wave. The principled
choices remain (a) a derived gather floor for sub-structural waves,
(b) W6 first — make thin waves cheap by taking the O(C) host chain
off the lane, THEN re-attempt W4/instant-closes when thinness is
affordable. The handoff already ranks W6 next; proceeding there.
W8 (capture-skip warning) landed en route. The reaper implementation
is preserved in this entry's diff history for the re-attempt.

### Iteration 69 — W6 first increments: the host-chain map was wrong; corrected by exclusive timers + sub-stamps

Increment 1 (LaneWorkPool + three-pass begin + parallel ticket builds):
c1 bitwise-identical, tput wash — and the attributed metric did NOT
move (begin_us 0.597 → 0.582). Increment 2 (per-wave program-hash
memoization — 768 hash probes → ~3; begin sub-stamps pass_a/tickets/
pass_c/pull_validate emitted through cuda_submit; wire_compose_us made
an exclusive leg): c1 identical, AW vs AT interleaved ×3 = 26,585 vs
26,822 median (wash, pairs split). KEPT as the measurement foundation
— strictly less work + the handoff's own measurement follow-ups.

**The corrected host-chain map at 256 lanes (p50):**

| pool | old belief | measured now |
|---|---|---|
| "begin" | 0.70 ms of per-lane driver loops | **Dispatch::begin interior = 0.12 ms** (pass_a 0.034 / tickets 0.026 / pass_c 0.024 / pull 0.037); the other ~0.53 ms is PRE-begin work in handle_fire_batch (wire-view parsing) mislabeled by the t0-anchored timer all campaign |
| wire_compose | 0.68 ms | **0.07-0.08 ms exclusive** (was double-counting begin) |
| settlement | 0.60-0.86 ms | real, and now structured: **settle_prep = 0.58 ms** is the payer |
| epilogue | 0.26 ms | unchanged |

W6's true remaining targets, in value order: (1) the pre-begin
compose work (~0.53 ms — handle_fire_batch's wire-view parsing,
BEFORE the driver call; possibly movable to the scheduler side since
it is pure view parsing); (2) settle_prep (0.58 ms — the host
settle/publish table builds; entangled with stream-taking
prepare_host_publish_at and order-dependent copy lists, needs a
pure/impure split before any parallelization). Together ~60% of the
1.84 ms host chain. Neither is where the handoff's audit pointed
(its line-anchored pools pre-dated the exclusive-timer fix).

Lesson recorded (twice-burned rule): parallelizing a leg before
sub-stamping it wastes a build cycle — the begin "pool" was four
nested costs, only one of which was per-lane loop work.

### Iteration 70 — W6 increment 3 KEPT; the host chain's true floor is the graph fold

Increment 3 (engine AX): per-wave `cudaFree(device_tickets)` /
`cudaFree(device_layer)` in the StagedLaunch dtor (synchronous,
lane-thread, charged to NO named leg — they ran after the last stamp)
became stream-ordered `cudaFreeAsync`; the 3-5 per-wave
`cudaEventCreate/Destroy` became a pooled acquire/release
(`available_launch_events`); the duplicate `validate_launch` map-find
pass folded into pass A; `prologue_us` stamp added. Measured:
host_total 1.836 → 1.637 ms, settlement 0.858 → 0.715, settle_prep
0.580 → 0.465, prologue 0.007 (nothing left unstamped in begin's
head). c1 bitwise-identical. Interleaved AX vs AW ×3: **26,537 vs
26,016 median (+2%), AX wins 2/3.** KEPT.

**And the final attribution closes the W6 story.** The last unmapped
~0.47 ms inside "begin" is `execute_declared_phase(PROLOGUE)` in
begin's TAIL: the per-lane PTIR prologue kernel ENQUEUES (~256 launch
API calls). With the epilogue's 0.26 ms, ~0.7 ms of the remaining
~1.6 ms host chain is LANE-PINNED LAUNCH WORK — not movable host
prep. The only lever that removes launch API calls is folding the
stages into the decode graph = **task #31**, the pre-existing
in-progress item, now confirmed as the properly-scoped successor.
W6's remaining movable slice is the settle_prep pure/impure split
(~0.3-0.4 of its 0.465 ms) — modest.

W6 disposition: increments 1-3 kept (measurement foundation + ~0.2 ms
host-chain reduction + the corrected map); the "move the O(C) chain
off the lane" framing is RETIRED — the chain is mostly launches, not
prep. Next big levers by measured value: (1) the ramp (whole/steady
still ~0.75; instantiation span + thin entry waves), (2) task #31
graph fold (~0.7 ms/wave of launch calls), (3) settle_prep split.

**Operator ruled: depth 3 IS the default.** Flipped both constants
(engine DEFAULT_MAX_IN_FLIGHT=3 with the measured rationale in the
doc comment; SDK DEFAULT_RUNAHEAD_DEPTH=3), engine AQ built.
Verification: suite 350/350; c1 solo BITWISE-IDENTICAL
(`b3335f87f7c5dcad`, same as both depth-2 arms — depth cannot change
tokens at batch 1); c0 verification run 26,811 tok/s, in-family with
the D3 arm (26.2–28.0k). Depth >3 remains capped (engine
MAX_IN_FLIGHT=3, driver kSchedulerMaxInFlight=3 pinned-staging
sizing); PIE_SCHED_MAX_IN_FLIGHT can still reduce it. Campaign
standing on the hard-default shape: pie ~27.4k median vs vLLM 33.2k
= 82.4%; remaining levers: ramp overlap (A) and the residual steady
host chain (submit 1.7 ms per-lane loops; 20% unpipelined).

### Iteration 71 — R4 bundle: pipeline lifecycle semantics (close=cancel, submit-final, leave-at-last-dispatch) + the two ordering fixes it forced

**Operator work order** (PTIR Follow-up 2, rulings R4-1..4): close
cancels everything unexecuted; end-of-stream moves from close to a
final-submit marker; the scheduler leaves the wait-set at the last
fire's wave dispatch; prefill and decode share ONE pipeline in every
inferlet, flagships device-carrying the handoff. Ordered BEFORE ramp
attribution and #31 — the entry/drain thinness is what this deletes.

**Landed** (commits 6d5d6eb8f, 173ceafed, d119140ab, 9d0cc798e, this
one): F1 close=cancel with cancel-flags-before-leave-notify (no stale
publication exists on the close path) and the worker Close arm sharing
Terminate's reject machinery, reject-BEFORE-leave so credits and books
settle against the live row. F2 `forward-pass.submit-final` through
WIT (both copies) / host / SDK / `PendingRequest.end_of_stream`;
finalized pipelines reject later submits. F3 `StreamBooks`
(undispatched count + end_seen per pid) in WaitAllPolicy — admitted at
Launch receipt, resolved at wave dispatch and every post-admission
rejection site, re-admitted on driver-RETRY requeue; marker + zero
undispatched ⇒ auto-leave as a first-class member of the final wave.
F5/F6 the W1 leave-transfer is DELETED; `untracked_ready` survives
only as the pipeline_id:None rider counter; W1 straddle test
retargeted + a marker_stream_leaves_at_last_dispatch regression.
Suspend/TASK-B still leaves with queued work — flagged, unresolved by
design. F4: 44 crates audited (A=25 splits, C=18 safe, D=1 concurrent),
25 converted to single-pipeline + submit_final on knowable last
submits; contrastive-decoding keeps its two concurrent-model prefill
pipelines (single fires marked final). Flagships (bench,
tempgen-pipelined) device-carry the handoff: prefill epilogue seeds
decode's `tok_in` via the new `Channel::chained()` marker (trace-local
terminal-output inference cannot see a cross-pass consumer); host
copies ride per-pass `g0`/`out`. Cross-pass chaining enablement:
engine + CUDA registry + dummy driver accept device-only (no host
role, unseeded) channels attached to two passes; the dummy shares one
interp ring per such endpoint (`Instance::new_with_shared_rings`).

**What the flagship conversion flushed out — two real scheduler holes:**
1. Same-wave co-composition: the driver's compose kernel validates a
   decode lane's geometry/containment against device state as of wave
   entry, so prefill+decode in ONE wave FAIL-STOPPED the lane. Rule:
   one wave-member per pipeline per wave (`LaunchGrouping.pipelines`)
   — the cross-instance twin of same-instance dedup, and what the
   quorum's one-credit-per-pipeline-per-wave model already assumed.
2. B3 issue-order violation: every ptir fire requeues at the queue
   BACK after async preparation, so a mid-preparation prefill was
   OVERTAKEN by its own pipeline's already-prepared decode fires
   (stall dump: queue order 3,2,1,4) — flaky mass FAIL-STOPs at 256
   requests (0.00 tok/s runs), and the first fix attempt (in-flight
   settle barrier, d119140ab) attacked the wrong mechanism and is
   reverted. Correct fix: per-pipeline order floor (min queued/
   preparing logical fire id, one O(queue) sweep per composing pass,
   O(1) per candidate) — a per-candidate O(Q²) rescan in peek cost a
   measured −5% whole-run before the floor-map rewrite. A first
   blocked-pipeline-marking variant DEADLOCKED (later fires barred
   their own predecessor) — the floor map is the honest form.

**Verdict on the hard-default shape (engine AZ + wasm AZ vs engine AX
+ wasm AR — the arms are engine+guest PAIRED; old wasm cannot run on
the new engine and vice versa):**
- c1 solo: BITWISE-IDENTICAL sha `b3335f87f7c5dcad`, both arms, eos
  and stop-token shapes; stop-token token counts unchanged (128/128).
- Interleaved 3 pairs: AZ 25,492 median (25,103–25,614) vs AX 25,622
  (25,382–26,092); AZ wins 1/3, median −0.5% — parity within the run
  family; iteration 62's win is PRESERVED by the marker (the close
  crutch is gone and nothing regressed).
- untracked_ready: **0 for the ENTIRE run** on AZ (all waves) vs max
  80 on AX — the accidental-densifier crutch is deleted for real, and
  the machinery is provably dormant.
- Drain: AZ wave size tracks remaining membership (smooth 256→1 decay,
  exit p50 23 at 45 exit waves); AX's fatter exit waves (p50 42) were
  arrival-order untracked riders — the degenerate pattern the ruling
  named. whole/steady ratio: equal arm-to-arm (0.581 vs 0.583,
  instrumented); the ramp span itself is untouched (next lever).
- TTFT c1 p50: 41.6 ms vs 41.1 ms — no regression.
- Suites: engine lib 313 + all e2e/canary/north-star/concurrent/
  contention green; both inferlet workspaces compile.

**Standing:** the R4 semantics are in as ruled; the small residual
(−0.5% median, 1/3 pairs) is the honest price of forbidding
arrival-order catch-up riders. The foundation levers now unblocked:
ramp overlap (instantiation span, entry waves), task #31 graph fold
(with the W2 grow-vs-graph safety clause), W4 re-attempt on cheap
thin waves, depth-3 re-ratification A/B on this engine.

### Iteration 72 — F7–F9 surface cleanup: finish() verb, annotation-free cross-pass sharing, Copy-token channels

**Operator work order** (interim R4 review): F7 `Pipeline::finish()`
replaces `submit_final` (EOS is stream state; sequenced verb on the
resource that owns it); F8 delete `Channel::chained()` + the auto-drain
synthesis (attachment unconditional for device-only channels); F9
Channel becomes a registry-backed Copy token, `ForwardPass` loses its
lifetime, `bx()`/`Box::leak` die; plus the owed
retry-after-final-dispatch regression.

**Landed** (commit a7e962ccf): finish() rides the submission FIFO —
end_seen lands after every prior admission with no per-fire stamp;
`PendingRequest.end_of_stream` deleted; the 26 crates' submit forks
collapse (budget==0 is submit-then-finish). The RETRY re-arm now
re-stamps a stale non-cancelled retry to the current generation,
re-admits the book, and restores end_seen — the row re-arms and leaves
again cleanly; untracked stays 0 through the corner (new regression
test locks it).

**F8's audit refuted the "no customers" premise twice** — and the
cleanup landed anyway, differently than ordered: (1) the synthesizer
had 42 LIVE surviving customers (device-geometry peek-port
loop-carries: klen/pages/page_indptr, mask-when-recomputed, 12
crates) — not dead-code puts but read-modify-overwrite loop-carries;
they now drain EXPLICITLY (`ch.take();` directly before the re-put),
op-for-op what the synthesis emitted (the s6_2 golden hash pins the
equivalence). (2) The terminal-output→Reader inference is the SOLE
Reader source for the corpus's whole host-output surface (zero
channels record host ops pre-build) — it stays. `chained()` still
dies, via EAGER descriptor claims: port bindings record their
endpoint claim at pass CONSTRUCTION, so building both passes before
the first submit makes the shared channel's consumer visible to every
pass's derivation — construction order replaces the annotation.
After finish(), a consumerless blocked put is a decidable deadlock —
the fire's retry classifier surfaces it loud.

**F9**: Channel = gid + shape/dtype Copy token over thread-local
registries; stage closures capture by value ('static); ForwardPass
plain; 42 inferlet crates swept (the workspaces' only delta beyond bx
removal was `move` on ~25 borrowing closures). Handle lifetime now
registry-owned — the W2 endpoint-release follow-up (release at
finish/close-settle, halving steady channel-slot demand) is POSSIBLE
and flagged.

**Verdict on the hard-default shape** (engine BA + wasm BA vs AX+AR):
c1 bitwise `b3335f87f7c5dcad` both shapes; stop-token counts 128/128;
untracked_ready 0 across all 352 waves (AX: max 15); steady density
equal (bs p50 229 vs 235); exit p50 50 vs 16 (membership-tracked
drain denser). Throughput: 4 paired samples pooled median −1.6%
(pairs split 2/2 counting the gates pair, BA best 25,405 vs AX best
26,550) — parity within the documented ±5–9% late-session box noise,
as expected for a semantically-neutral surface change (identical
containers). Suites: engine 354 green; both workspaces + ptir-dsl
suite green; grep-clean per the gates.

### Iteration 73 — depth-3 default re-ratified on the post-R4/F9 engine (3/3, +2.9%)

The operator ordered the re-ratification A/B as part of the cheap
verification bundle (with the W4 re-attempt, ahead of ramp overlap
and #31). Method identical to iteration 65 but inverted arms: BA
engine installed both sides, D3 = defaults (engine max-in-flight 3 +
depth-3 wasm), D2 = `PIE_SCHED_MAX_IN_FLIGHT=2` + a depth-2 wasm
(`let depth = 2` in the bench; capacity follows), 3 interleaved
hard-default pairs.

| pair | D3 | D2 |
|---|---|---|
| 1 | 24,671 | 24,475 |
| 2 | 24,846 | 24,140 |
| 3 | 25,269 | 24,019 |

D3 wins 3/3; median 24,846 vs 24,140 (+2.9%). The margin is smaller
than iteration 65's +8.5% — expected: R4's leave-at-last-dispatch and
the F-series density work independently closed part of the gapped-
transition loss that depth 3 was buying back. Direction unanimous;
the depth-3 default stands. (Data: dab-*.json in the campaign
scratchpad.)

### Iteration 74 — W4 re-attempt KEPT: exit reaper wins +6.5% now that R4 paces the drain

Iteration 68 refuted the exit reaper (engine AU, −8%) because the
lane-blocking closes were accidentally PACKING the drain — the third
accidental-densifier. The refutation record prescribed the re-attempt
condition: "re-attempt W4/instant-closes when thinness is affordable."
R4 delivered that: leave-at-last-dispatch is a *deliberate* density
mechanism (membership leaves when the last fire dispatches, bounded
by straggler demotion), so the accidental one is no longer load-
bearing.

Implementation recovered verbatim from the iteration-68 diff history
(scratchpad `w4-reaper-recovered.txt`) and re-applied on the BB base:
`close_bound_instance` splits into `wait_bound_instance_quiescent`
(callback fence, publish event, shared publications event — runs on a
reaper thread, touches no pool/registry state) and
`reclaim_bound_instance` (pool returns + PtirInstance drop → registry
refcounts, lane-only, via `reaped_ready` drained at begin/bind/close
entry points). Shutdown path stays synchronous; dtor joins the reaper
then drains both queues. Two adaptations vs AU: forward declarations
ahead of the dtor (W6 moved it before the close-machinery namespace)
and the drain hook after W6's prologue-timing head in `begin`.

**Verdict (engine BB vs BA, same BA wasm, hard-default shape):**
- c1 sha256 `b3335f87f7c5dcad` — bitwise identical.
- BB wins 3/3: 27,129/27,525/26,868 vs 25,482/24,902/25,764; median
  **27,129 vs 25,482 (+6.5%)**. Peak 27,525 = campaign best (82.9% of
  vLLM's 33.2k).
- The iteration-68 refuter is REVERSED, not just absent: exit-phase
  bs p50 69/94/61 (BB) vs 19/48/45 (BA), exit mean 86 vs 65 — the
  drain got DENSER with the lane stalls gone, because leaves are
  paced by the R4 marker, and a stalled lane could only delay wave
  N+1's begin (real GPU idle, per the iteration-65 correction).
  Wall 1.43–1.49s vs 1.55–1.59s.
- untracked_ready 0 on every wave of all three BB runs; engine suite
  green (change is driver-only; the .cu is invisible to the Rust
  suites — c1 identity is the correctness gate that sees it).

KEPT; BB installed as the bench default. The two verdicts close the
operator's cheap verification bundle — next per their ordering: ramp
overlap (instantiation span; bind arena/pooling), then #31 with the
grow-vs-captured-graphs clause intact.

### Operator ruling (2026-07-17, followup-3) — Suspend (TASK-B) = hold-and-resume

Ratified, recorded here so no future lifecycle change re-litigates it:
**Suspend cancels nothing.** Undispatched fires freeze in the queue;
the row leaves the wait-set for the duration (the wave barrier must
not wait on sleeping work); resume rejoins through the normal
first-credit path. Symmetric with close=cancel (R4-1); needs no
untracked ride. Implementation deferred until a production path
exercises Suspend — the quorum.rs stranded-credits flag from the R4
bundle points here.

### Iteration 75 — N1: vLLM re-baseline confirms the ground (33,273 median, ±0.17%)

Followup-3 N1: same box, same c0/256 hard-default shape, 3 interleaved
pie/vLLM pairs in one batch (pie = engine BB + wasm BA, instrumented
like the BB captures; vLLM command byte-identical to the iteration-63
reference).

| pair | pie (BB) | vLLM |
|---|---|---|
| 1 | 26,163 | 33,185 |
| 2 | 26,884 | 33,273 |
| 3 | 27,100 | 33,295 |

vLLM median **33,273** (spread ±0.17%) — the standing 33.2k reference
was real and current; no gate move. Re-anchored claims: pie in-family
median 26,884 = **80.8%**; campaign-best peak 27,525 (iteration 74) =
**82.7%**; pie steady-state 34.4–35.8k remains above vLLM's whole-run
33.3k (pie's whole-run deficit is the ramp, whole/steady 0.74). The
110% gate-1 bar stays ≈36.6k.

### Iteration 76 — N2 ramp: instantiation-path memoization REFUTED; the ramp is not instantiation-bound

Sub-stamped first (the twice-burned rule), and the stamps rewrote the
map twice before any lever ran:

1. New events `process_launch` (launch receipt + prewarm wait) and
   `process_admitted` (execution admission) show the 256 launches
   arrive in ONE ~3ms burst at warmup end; the instantiation span
   after the burst (~200 ms) is paced by the MAX_PREWARM_PROCESSES=64
   conveyor, whose slot is held for the instantiate duration only
   (run→admit p50 0.1 ms at c0).
2. `instantiate_breakdown` (get_component / resolve_deps / ctx+store /
   instantiate) then showed the slot cost is NOT linking: with the
   iteration-7 cache-first InstancePre fix in place (skip the full
   linker build on a hit; `PIE_LINKER_PREINSTANTIATE` default ON) the
   cache hits 256/258 and `instantiate_async` is ~50µs — but
   `program::get_wasm_component` + `fetch_manifest` cost 5.5s + 1.5s
   of serialized round-trips through the program-service singleton
   under the burst (p90 96 ms/process). The iteration-7 disease,
   relocated one actor upstream.

Lever (engine BF): cache-first InstancePre default-ON + a
(program, generation)-keyed resolution memo over a lock-free
generation mirror — the launch hot path never enters either actor.
Mechanism check: instantiation-path work 14s → 0.06s, prewarm waits
p90 86ms → 0, burst→last-instantiation 195–200ms → 146–152ms (−25%).

**Gates FAILED — REVERTED.** BF vs BC (stamps-only baseline), 3
interleaved instrumented pairs: BC won 3/3 (26,768 vs 26,310 median,
−1.7%; per-pair −1.7/−2.5/−3.5%); whole/steady UNCHANGED (0.74–0.78
both arms); entry gapped transitions unchanged (37–38/165); TTFT p50
equal; straggler demotions UP ~9% (134 vs 123 mean). c1 was bitwise
(`b3335f87f7c5dcad`) — the lever was correct, just not a win.

**Structural verdict (what the ramp actually is):** the instantiation
span is NOT the binding constraint of whole/steady=0.75 — deleting
most of it moved nothing downstream. The residual ramp is (a) prefill
capacity — every entrant must prefill before decoding, bounded by the
512-row prefill wave limit, work vLLM's whole-run number also pays —
and (b) join absorption at the wait-all barrier: densifying the join
cohort RAISES demotions (iteration-7 finding 2, reproduced with
direct stamps). Instantiation-side ramp levers are exhausted;
further ramp gains need either barrier join-absorption semantics (an
operator design question, first flagged iteration 7) or ride the
steady-side levers (#31 shortens every wave, ramp included). The
sub-stamps (process_launch/process_admitted) stay in-tree as
measurement infrastructure; the lever code is reverted, preserved in
this entry's diff history.

### Operator ruling (2026-07-17, followup-4) — N6: join absorption = membership is the dispatch span

Ratified, recorded ahead of implementation (implement + A/B on the
post-N3 engine — a shorter wave changes the entry gather window, so
measuring before N3 measures a shape about to change): **a pipeline
is awaited by the wait-all barrier from its FIRST fire's wave
dispatch to its LAST fire's dispatch.** R4 fixed the right edge
(leave-at-last-dispatch); this fixes the left edge symmetrically.
Before first dispatch, a prepared fire is an opportunistic RIDER: the
wave consumes it if present at dispatch, but decide never counts a
never-dispatched pipeline as missing. Bootstrap remains cold-hold's
job; swap joiners hitchhike on member-formed waves; straggler-
demotion semantics for members are unchanged; no cohort windows or
derived gather heuristics — the barrier itself gathers.

**Falsification guard:** the A/B must show entry/swap straggler
demotions FALL in absolute counts (the N2 +9% signal — 134 vs 123
mean — reverses). If they do not, the binding constraint is
prep-queue contention (cohort first-preps starving member
next-preps): stop, flag it as a separate prep-priority ruling
candidate, do not improvise a fix.

### Iteration 76 addendum — N2 provenance confirmation (followup-4, one pair)

Per the work order: one interleaved pair, BOTH arms carrying the
`instantiate_breakdown` stamps (BG = baseline + stamps, preinstantiate
OFF, no memo, sha `07552783d1d2903c`, build-BG.log exit=0; BF = the
reverted lever build, sha `c5c30250caa7ef46`, build-BF.log exit=0;
identical env/shape/wasm both arms, PIE_FIRE_TIMING=1):

| arm | pre_hit | get_component | resolve_deps | ctx+store | link+instantiate | tok/s |
|---|---|---|---|---|---|---|
| BG (baseline) | 0/258 | 2.79s | 2.25s | 0.00s | 0.10s | 26,678 |
| BF (lever) | 256/258 | 0.00s | 0.00s | 0.00s | 0.03s | 27,140 |

The mechanism movement reproduces per-arm in-session: the baseline's
instantiation span is ~5.0s of program-service actor round-trips and
only ~0.1s of actual full-linker work; the lever deletes both. (BF
won this single pair — n=1, decides nothing; the original 3/3
refutation stands.) The structural verdict is settled: deleting the
instantiation span does not convert to throughput. All three
provenance items quoted; no re-run owed.

### Iteration 77 — N5: vLLM's whole/steady is 0.97 — the ramp axis is OPEN

One instrumented vLLM run (--report-timing, same c0/256 shape;
per-request ttft + intertoken vectors → token-completion curve; same
mid-40% windowing as pie's census): **whole 34,920 tok/s, steady
35,867 tok/s, whole/steady = 0.97** (the 0.35–0.9 window reads 1.05 —
window choice does not change the verdict; summary rate 33,185
matches the N1 family).

Consequences for the gate arithmetic:
- The prefill-capacity floor is NOT the binding cost — vLLM pays the
  same 256-prompt prefill and absorbs it almost completely
  (continuous batching mixes prefill into decode steps from step
  one). Pie's whole/steady 0.74–0.78 is pie-side entry dynamics, not
  physics: **~20 points of whole-run throughput are recoverable on
  the ramp axis**, and N6 (membership = dispatch span) is the lever
  that collects them.
- vLLM's steady (~35.9k) sits INSIDE pie's steady band (34.4–35.8k):
  at steady state the engines are already peers. Gate-1 therefore
  needs BOTH N3 (steady above the band) and N6 (ramp absorption);
  either alone caps below 36.6k — confirming the operator's
  arithmetic from followup-3/4.

### Iteration 78 — N7 Gap Ledger FAIL-STOP: client/guest stamps precede native completion

N7 preempted N3 and remained measurement-only. Instrumentation gates ran
before attribution:

- Pie's old live `--report-timing` vantage is **VOID**: 17,280 → 23,322
  tok/s (+35%) in one same-binary pair. The `t0` client message changes guest
  scheduling.
- Its replacement is Return-anchored: the guest returns only inter-token
  gaps and the client reconstructs backward from Return, with no live
  message. Same engine sha `b76c1fad...`: 23,333 baseline vs 22,977
  instrumented (-1.5%, inside Pie's observed run noise). Adding
  `PIE_FIRE_TIMING=1` read 23,265 (+1.25% vs the instrumented arm).
- vLLM's streaming client at the baseline's explicit
  `max_num_batched_tokens=8192` read 27,326 vs 27,295 uninstrumented
  (+0.11%). The earlier implicit streaming default was 2048 and is not used.

Layer 1 then ran n=3 interleaved (`headline-20260718T0118Z`), c0/256,
65,536 output tokens/arm. Medians: Pie **23,759 tok/s**, vLLM **27,271
tok/s**. This same-session vLLM number is itself an anomaly: **18% below**
the standing N1 anchor 33,273, despite the perturbation arm matching its
uninstrumented peer. The anchor is unchanged; these captures cannot silently
replace it. The client curves are preserved as `ledger/O_pie.csv` and
`ledger/O_vllm.csv`.

Provisional Layer-1 window facts (not a final bridge): Pie reaches sustained
256-wide occupancy at 292.7 ms vs vLLM 94.8 ms; final departure spans 374.7
ms vs 50.4 ms. Pie/vLLM occupancy-deficit differences are 23.02 lane-s
(ramp) and 28.08 lane-s (drain), or 2,394 and 2,921 tokens at vLLM's
measured 104.03 token/lane/s. The literal semantic-window integral
`O_vllm - O_pie` is negative in ramp and drain because the engines' semantic
windows have different durations; it is recorded raw, not promoted to a
conserved gap line.

Layer 2's first coarse decomposition provisionally reconciled to Layer 1
exactly (zero numeric residual by exclusive lane states). The twice-burned sub-stamp showed
that the former client-send→`process_launch` lump was not transport alone:
`process_spawned` (receipt)→task start→prewarm admission separates gateway,
runtime wake, and the 64-slot conveyor. In the first sub-stamped pair, Pie's
39.65 ramp-deficit lane-s broke down principally as:

| exclusive state | lane-s |
|---|---:|
| task start → prewarm admitted (conveyor wait) | 10.33 |
| prewarm admitted → instantiated | 7.01 |
| native first-wave complete → client first token | 7.49 |
| client send → engine receipt | 5.95 |
| execution admitted → first fire submitted | 3.69 |
| first dispatch → native completion | 1.64 |
| receipt → process task start | 1.40 |
| first ready → dispatch | 1.01 |

Prep queue + prep work were only 0.54 lane-s. Absolute demotions were
ramp/steady/drain = **216/0/172** in that run. Client wall minus engine
receipt→last-settle span was **33.46 ms (1.20%)**, so it is a real separate
line, not the expected <1% dismissal. The conveyor/instantiation lines have
no recoverable-lever claim: N2 already proved deleting that work does not
move whole-run throughput.

The mandatory native-completion cross-check invalidated that provisional
decomposition. In the n=3 headline data, one of 768 lanes had the
Return-reconstructed client first token **199 µs before** scheduler native
completion. Raw row:
`headline-20260718T0118Z/FAIL-STOP-native-client-slices.tsv`.

The next sub-stamp also attempted to split native-complete→client-first-token
with a guest-main-relative first-token clock, without restoring the live
message. It independently failed: 8/256 lanes had guest first token precede
scheduler native completion by 10–476 µs (median negative 197 µs). Raw rows:
`profiling-artifacts/n7-gap-ledger/substamp2-20260718T0126Z/FAIL-STOP-negative-slices.tsv`.
Arm provenance: engine sha `55189099...`, inferlet sha `021f49b3...`,
runner sha `04a13fff...`; Pie/vLLM = 23,650/27,230 tok/s. No clamp, clock
shift, or inferred correction was applied.

Per N7 discipline the campaign stops here. No Layer-2 line is accepted from
the invalid cross-clock decomposition; Layer 3 was not run, no bridge is
accepted, and N3 construction remains preempted. Raw headline, sub-stamp,
perturbation, PIPESTATUS logs, full fire streams, per-run timelines, and
curves remain under `profiling-artifacts/n7-gap-ledger/`.

### Iteration 79 — N7 resumed: shared-clock ledger ACCEPTED; the gap is ragged wave fragmentation

Operator explicitly resumed measurement after iteration 78. The invalid
cross-domain estimate was deleted, not adjusted: client, runtime, scheduler,
WASI guest, and CUDA settlement now share host `CLOCK_MONOTONIC`; the causal
availability edge is stamped in the CUDA callback before runtime notification.
The compact ledger flag emits only each process's first fire plus per-wave
records. Perturbation gates on the final binary: Pie 23,800 baseline vs
23,722 instrumented (-0.33%); vLLM 27,255 vs 27,315 (+0.22%). No negative
slices remained; Layer 2 reconciled with zero residual in all three runs.

Definitive n=3 interleaved medians (`headline-definitive-20260718T0210Z`):

| | Pie | vLLM |
|---|---:|---:|
| whole | **23,388** | **27,274** tok/s |
| N5 mid-40% steady | **23,770** | **26,368** tok/s |
| ramp to sustained 256-wide | 289.5 | 93.4 ms |
| drain | 448.8 | 50.8 ms |

The exact whole-gap bridge is **3,885.47 tok/s = 2,597.79 steady-wave
efficiency + 382.11 Pie edge penalty + 905.57 vLLM edge gain over its N5
window + 0 residual**. Client wall minus engine receipt→last settlement is
1.20 ms median (0.043%): transport is closed.

**Definite mechanism:** Pie's wait-all scheduler is not dispatching the
active fleet. Median run counters show **229.43 active pipelines, 57.29
missing at every fire**, and only **169.32 rows/wave**. Those ragged waves
take **7.149 ms** (42.23 µs/token); vLLM's client curve shows 128-row steps
every **4.815 ms** (37.62 µs/token). The same uneven lane progress smears
Pie departures across 448.8 ms versus vLLM's 50.8 ms. Median absolute
demotions ramp/steady/drain are 165/12/134; even without punishment, the
barrier fires narrow after its window.

Short steady-only Nsight plus fire-timing cross-check decomposes Pie's
unprofiled 7.149 ms wave:

| slice | µs | period |
|---|---:|---:|
| forward graph replay | 6,748.6 | 94.39% |
| fused epilogue / argmax / emission | 145.4 | 2.03% |
| settle + commit bump + publish | 103.6 | 1.45% |
| pull_validate | 22.7 | 0.32% |
| compose | 10.5 | 0.15% |
| readiness/other device work | 7.1 | 0.10% |
| exposed host transition idle | 115.8 | 1.62% |

Residual is 4.2 µs (0.059%). Nsight stretched the all-graph cycle from
7.149 to 7.527 ms, so only its device-slice proportions are applied to the
unprofiled period; the period itself comes from the non-perturbing headline.
First-touch graph capture is 51 graphs / 173 ms before the measured window;
no lazy capture, allocator warmup, JIT, or module upload lands in the ramp.

Lever sizing from the ledger (impossible full deletion upper bound):
N3 transition **+391 tok/s** (1.62%, dead under the 2% rule), argmax
**+494 tok/s** (2.03%, marginal), settle_prep/publish **+349 tok/s**
(1.45%, dead). Deleting all three recovers at most 1,278 tok/s, leaving
**1,320 tok/s of the steady gap**. The unowned line is scheduler
replenishment/wave fragmentation; N6's left-edge rule addresses entrants,
not 57 already-active lanes missing each steady fire. The 398 ms excess
drain is likewise unowned.

Gate-1 conservation: 36,600 - 23,388 = **13,211.84 tok/s** =
3,885.47 same-session engine gap + 5,999.37 standing-anchor drift
(33,273 vs current vLLM 27,274, flagged, no lever) + 3,327 gate margin,
zero residual. Full machine-readable ledger:
`profiling-artifacts/n7-gap-ledger/headline-definitive-20260718T0210Z/ledger/final-ledger.json`.

### Operator correction + Iteration 80 — production-shape engine ledger ACCEPTED

Iteration 79 is explicitly **VOID**, not silently revised: it used 256 output
tokens instead of the production 256-request × 128-output shape and sourced
Pie token occupancy through a guest/client path. Its 23.4k/27.3k absolute
rates were instrumentation/shape artifacts.

The replacement Pie vantage contains no per-token client traffic. One compact
`scheduler_wave` record carries integer instance membership; CUDA callback
settlement stamps place its token availability. The client contributes only
the wall epoch/endpoints. Compact mode timestamps one detailed fire/process,
not all 32,768 fires. Production perturbation pairs, same binary within arms:

| engine | off | on | delta |
|---|---:|---:|---:|
| Pie offline vs engine ledger | 26,684 | 26,823 | +0.52% |
| vLLM offline vs streaming curve | 33,269 | 33,134 | -0.40% |

Both pass; vLLM offline reproduces the standing 33,273 anchor.

Definitive n=3 medians (`production-headline-20260718T0241Z`):

| | Pie | vLLM |
|---|---:|---:|
| whole | **26,491** | **32,991** tok/s |
| N5 steady | **33,337** | **36,729** tok/s |
| first sustained full width | 249.4 | 101.9 ms |
| drain | 278.9 | 30.3 ms |

The exact current whole gap is **6,500.52 tok/s = 3,391.56 steady +
3,108.95 net entry/drain + 0 residual**. Gate-1 is 10,109.03 away:
6,500.52 current gap + 281.52 current-vLLM→anchor + 3,327 margin.

Layer 2 survives at production rate. Median Pie ramp lane-seconds:
campaign→engine receipt 6.06; receipt→task 2.60; **conveyor/prewarm 8.26;
instantiation 6.65**; execution-admitted→first fire 3.16; prep queue 0.427;
**prep work 0.0026**; ready→dispatch 0.811; dispatch→token 1.347.
Residual is zero. Prep contention is dead. N2 + this ledger converge:
14.91 lane-s sits in conveyor+instantiation, but N2 proved deleting it loses
3/3 because the barrier absorbs faster entrants. This sizes N6; it does not
re-open N2 or justify conveyor widening.

Entry is mostly—but not purely—the drain's mirror. Extra Pie-vLLM occupancy
deficit is 12.09 ramp + 22.20 drain lane-s = **4,919 tokens (15.0% of the
run)**, matching the provisional 4.7–5.3k prediction. Per-lane start/finish
scatter: slope **0.856**, R² **0.813**; entry order explains 81% of finish
spread, while finish delay exceeds start delay by **58.4 ms median**. That
excess is a real uneven-service/drain line. Median demotions ramp/steady/drain
= 104/0/47. Client wall minus engine span = 2.47 ms (0.21%).

Production Layer 3 (0.5 s steady-only Nsight slice, 102 graphs; profiled
period within 1.22% of unprofiled) applied to Pie's unprofiled 5.477 ms wave:

| slice | µs | period | queued lever |
|---|---:|---:|---|
| forward graph | 4,745.5 | 86.64% | none |
| **exposed transition idle** | **468.0** | **8.54%** | N3 |
| epilogue/argmax/emission | 119.6 | 2.18% | argmax |
| settle/commit/publish | 86.7 | 1.58% | settle_prep |
| pull_validate | 20.0 | 0.36% | none |
| compose | 7.3 | 0.13% | compose ruling already fixed |
| readiness/other | 7.3 | 0.13% | none |

Residual 23.1 µs = 0.42%. Lever upper bounds: **N3 +3,114 tok/s**,
argmax +744, settle_prep +536 (dead under 2%). At steady Pie dispatches
181.38 rows every 5.477 ms while 210.43 pipelines are active and 41.61 are
missing; vLLM emits 128 rows every 3.477 ms. The definite two-axis reason for
the whole gap is therefore exactly the standing ordering: **N3's exposed
short-wave transition (steady) + N6's barrier absorption of late entry
(ramp/drain)**. The remaining 58 ms drain excess is the only unowned line.

Machine-readable accepted ledger:
`profiling-artifacts/n7-gap-ledger/production-headline-20260718T0241Z/ledger/final-ledger.json`.

### Operator verdict + Iteration 81 — ledger RATIFIED; N3 requires device-feedback pre-enqueue

Operator ratified N7 pending two reconciliations and amended the N3 order.
The receipt line correction is recorded: campaign→engine receipt survived
engine-side remeasurement (5.95→6.06 lane-s) and is real client launch
serialization/onset, not instrumentation. Operator-owned size is ~630 token
equivalents; deferred, no action now. Strategic gate note: closing the
measured 6.5k gap reaches vLLM parity, not 36.6k; the gate additionally
requires Pie steady to exceed vLLM steady. Forward-only physics permits it.

**Reconciliation 1 — CLOSED.** The claimed 210.43 / 5.477 ms = 38.4k used
active-pipeline potential as if every active row dispatched. Full-window
totals for the headline median steady run:

| quantity | total |
|---|---:|
| window | 505.381 ms |
| waves | 92 |
| dispatched token rows | 16,848 |
| rows/wave | 183.13 |
| rows/window | **33,337 tok/s exactly** |

Device window totals: forward 437.844 ms; exposed idle 43.180; epilogue
11.031; settle/publish 8.002; pull 1.841; compose 0.674; other 0.678;
residual 2.131 ms (**0.42%**).

One final eligibility-stamped run independently reads 33,446 tok/s (+0.33%
from headline): full steady width is exactly 256; per wave **46.19 missing
(18.04%) + 29.44 composer-deferred (11.50%) + 0 depth-capped + 180.37
dispatched = 256**, zero residual. The apparent 15% was not missing time; it
was missing/ineligible work. This is the largest unowned ledger line.

Transition-idle distribution over the production steady capture: total
47.846 ms / 559.994 ms = **8.544%**; p50 **84.9 µs**, p90 **1,645.0 µs**,
p99 **3,934.7 µs**, mean 473.7 µs. The mean is tail-dominated.

**Reconciliation 2 — CLOSED; build-shape decision is branch (2).** Existing
stamps prove **90.67% of next waves have already returned from driver launch
before the prior wave settles**, with 4.794 ms median pre-enqueue lead.
Only 9.33% are late; their mean contribution over all waves is 221.6 µs.
Therefore pull+compose/launch collapse cannot own the full 473.7 µs.

Host service: CUDA callback→scheduler observation mean 463.6 µs (p50 90,
p90 1,351, p99 4,863); observation→retire mean 428.1 (p50 397); quorum
decision only 13.4 µs mean; positive retire→next-dispatch tail ~35 µs;
prep ~0. These host stages largely overlap while depth-3 remains filled.
Exclusive exposed-idle bounds:

- late host replenishment/launch path: **≤221.6 µs/wave**, prize ≤1,406 tok/s;
- already-pre-enqueued dependency wait: **≥252.1 µs/wave**, prize ~1,609 tok/s;
- total transition upper bound unchanged: 3,114 tok/s.

The dependency half is material and larger. N3 therefore needs the explicit
design delta before code: graph work pre-enqueued with device-side token
feedback filling per-slot arenas. The fold/short dispatch path alone cannot
collect the ledger line.

N3 battery additions are ratified into the report: absolute missing-at-fire
**46.19/wave**, deferred 29.44, depth-capped 0, plus absolute demotions.
If missing rises materially when the wave shortens, stop and flag the
readiness-replenishment ruling candidate. N6 remains next; 58.4 ms drain
excess and argmax remain deferred.

Machine record:
`profiling-artifacts/n7-gap-ledger/reconciliation-final/reconciliations.json`.

### Iteration 82 — N8 eligibility attribution FAIL-STOP: observer changes steady rate

N8 predictions and A0 were written and committed before arms (`f10967a2`).
Code truth recorded there remains valid: quorum-missing excludes demoted,
composer-deferred, and per-pipeline depth-capped rows; global depth cap
prevents a decision; physical allocation blockage is prep, not depth.

A1 could not pass the required ±0.5% perturbation gate despite three
re-vantages:

1. UUID reason arrays before quorum reevaluations: **−8.97%** — void.
2. Stable 16-bit lane codes, classification only on fired waves:
   N7-control vs N8 steady medians **34,253 vs 34,939 (+2.00%)** — void.
3. Immutable cutoff state copied before dispatch, all classification moved
   after driver post, and the readiness `completion.check()` observer deleted:
   n=3 whole medians **26,457 vs 26,792 (+1.27%)** — still void.

The bidirectional/speedup effect is exactly the forbidden observer: even
post-dispatch scheduler work changes the following scheduling pass enough to
alter wave formation. No A1 reason count, lane identity, latency-chain line,
arm result, ramp regression, or drain attribution is accepted. Per N8
discipline A2–A5 and B1–B5 were not run on the perturbed state. The
experiment probe was reverted; production engine behavior and all N7
rulings remain unchanged.

Raw record: `profiling-artifacts/n8/FAIL-STOP.json`. A future N8 attempt
requires a preallocated lock-free binary snapshot drained entirely outside
the scheduler critical path (or equivalent external observer) before any
hypothesis arm.

### Iteration 83 — N8 scalar explorations after fail-stop (NOT ratified)

Per operator "continue", non-perturbing N7 scalar arms and offline ramp/drain
analysis were run after the A1 stop. They are directional only (mostly n=1),
do not fill A1's per-lane reason table, and change no ruling.

- Depth 2: missing/deferred **4.52/2.18**, steady 39.8k; depth 3 baseline
  46.19/29.44; depth-4 experiment 46.54/32.98, steady 31.7k. Depth-4 cap and
  staging changes were reverted. Credit-exhaustion prediction is refuted;
  structural pre-enqueue/depth cost is strongly supported.
- Worker threads 32: missing/deferred 43.75/25.70; 128:
  **69.05/43.88** and 27.0k steady. More host threads worsen the line;
  simple host-order serialization is refuted.
- 128-request fleet: missing/deferred **0/0**. The phenomenon has a
  fleet/depth threshold, not constant fractional latency noise.
- Cohort-release arm hung beyond 300 s and was terminated; no result.

Corrected ramp movie (measured waves only): Pie uses ~40 waves, mean width
87.2 and 6.24 ms period, spreading 256 prefills at **6.4/wave**; vLLM uses
6–7 steps, width ~99 and 11.1 ms, at **42.7 prefills/step**. Pie's waves are
faster; the 147.5 ms is wave-count/prefill-spread, not slower waves. Prefills
mix with decodes in 37/40 Pie waves and 4/6 vLLM steps.

Join-period slopes controlled for width are only 4.5–11.2 µs/join; demotion
slopes are unstable. If reproduced at n=3 this is a standing-ruling
contradiction (large absorption marginal refuted) requiring operator
re-ruling; no re-rule is inferred here.

Combined per-lane idle-wave count is rotating-uniform (mean 54.65, CV 12%),
not a slow cohort. Adding idle count to entry time raises drain R² from
0.737 to **0.865**, at **3.79 ms per missed wave**; median residual falls to
20.4 ms. Problem 1 therefore mirrors into most drain excess, with ~20 ms
still unowned.

Exploratory record: `profiling-artifacts/n8/scalar-exploratory.json`.

### Iteration 84 — N8 continued through A2–B5; partial report, A1 remains blocked

Per operator instruction, work continued after A1's stop using engine-wave
membership and experiment-only arms. No perturbed A1 reason codes are
promoted. The parent eligibility table still conserves exactly:
46.19 quorum-missing + 29.44 composer-deferred + 0 depth-capped = 75.63;
the full 75.63 subreason split remains an explicit measurement residual.

**A2 (shape only, guest clock arm +4.2%, rates void):** settle→guest p50
546 µs, p90 2.775 ms, p99 25.4 ms. Settlement order correlation is ~0.01
with latency and 0.008–0.035 with miss probability over the next 1–3 waves.
This refutes sequential lane-order tails and supports random latency tails.

**A3:** guest-ready proxy→composition p50 4.43 ms against the 4.794 ms
pre-enqueue lead; 31.0% skip at least one intervening wave. Lead-window
deferral is supported directionally.

**A4:** per-lane combined idle-wave counts are rotating-uniform (mean 54.65,
CV 12%, range 36–83), no slow cohort. Adding idle count to entry raises
drain R² 0.737→0.865, coefficient 3.79 ms/miss, leaving 20.4 ms median
unowned.

**A5 scalar arms:** depth 2 gives missing/deferred 4.52/2.18 and 39.8k
steady; depth 4 gives 46.54/32.98 and 31.7k (experiment reverted).
Credit-exhaustion is refuted; structural pre-enqueue depth cost confirmed.
Workers 128 worsen to 69.05/43.88; host-order parallelism refuted.
128-request fleet gives 0/0, a fleet/depth threshold.

**B1/B3:** Pie reaches full width through ~40 waves, 6.4 prefills/wave,
6.24 ms period; vLLM uses 6–7 steps, 42.7 prefills/step, 11.1 ms. Pie's
waves are faster; the 147.5 ms gap is entry/prefill spread, not wave speed.
Ramp conservation: Pie 7.912 ms first-token onset + 241.532 ms start spread
=249.444; vLLM 41.113+60.834=101.947; gap −33.201 onset advantage +
180.699 spread =147.498, zero residual.

**B2:** controlled period marginal is only 4.5–11.2 µs/join; demotion
marginal is unstable. This provisionally contradicts a large join-absorption
marginal and is flagged for operator re-ruling only after n=3.

**B4:** Pie drain 278.9 ms = 220.5 entry-mirror + 38.0 miss-count component
+20.4 unowned residual, zero arithmetic residual.

**B5:** the original 64-slot defer arm deadlocked (64 guests held prewarm
permits while the client awaited 256 ready). Correct experiment raised only
the experiment conveyor to 256, then reverted it. Simultaneous release:
27.4k whole /38.8k steady, missing/deferred 31.49/11.43, but ramp worsened
to 372.5 ms with 302.6 ms start spread—a bind/setup herd. It does not
confirm ramp collapse from absorption alone and is confounded with prefill/
bind capacity.

Machine report: `profiling-artifacts/n8/final-report.json`. All experiment
source and binaries were reverted; standing rulings are only flagged, not
changed.

### Iteration 85 — N9 verdict round: P1 depth CONFIRMED; P3 supply CONFIRMED; join-period premise REFUTED

Predictions and numeric rules were committed before arms (`36723890`).

**E1 n=3 depth dose-response — CONFIRMED.** Medians:

| depth | whole | steady | missing | deferred | lead p50 | pre-enqueued | late-host share | drain idle waves |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | 24.0k | 28.9k | 0.00 | 1.32 | −3.49 ms | 0% | 35.7% | 8 |
| 2 | **29.4k** | **39.4k** | 7.74 | 6.84 | +1.76 ms | 65% | 14.3% | 18 |
| 3 | 25.3k | 33.7k | 45.66 | 27.57 | +2.85 ms | 64% | 15.1% | 58 |

Missing+deferred is monotone in every run; lead shrinks at shallow depth;
depth2 beats depth3 steady **+15.3%, +19.6%, +12.1% (3/3)**. Depth1 proves
the tradeoff: raggedness vanishes but no pre-enqueue remains and late-host
exposure dominates. Prediction 3 is strong at depth1 but depth2/3 shares
are similar; lead's second step is only ~1.1 ms, not a full wave. The
preregistered owner rule nevertheless passes all clauses. P1 owner is
pre-enqueue/depth structure. Depth2 whole = **29,441 tok/s**. C1 is
bitwise `66fdcecbbed100f1` on both 256- and 128-request shapes at all depths.
No default is self-ratified.

**E2 — SUPPLY-BOUND CONFIRMED.** Queued-and-ready prefills at composition
cutoff: median 0/wave in all runs, max 0/1/7 (threshold 20); zero waves near
the 2,048-token budget. First-fire ready spans 232.7/236.6/224.5 ms versus
lane-start spans 241.5/246.6/227.9 ms, within 10% every run. P3 is
admission/conveyor supply, not composer capacity. Per preregistration no
capacity intervention was run.

**E3 n=3 — join-period absorption REFUTED.** Width-controlled slopes are
11.19, 7.07, 4.52 µs/join, all below the 20 µs refutation threshold.
95% CIs: [−51,74], [−36,50], [−46,55]. Demotion slopes 0.011, −0.046,
0.938 are mixed; stop rule applies. N6 requires operator re-ruling—no
automatic cancellation or redesign here.

**E4 — system/runtime scheduling, PARKED.** `perf sched` was unavailable
(no permission for `sched_switch`). Coarse evidence: depth2 reduces missing
83%; 128-lane fleet reduces it 100%; 128 workers worsen missing 46.19→69.05;
settlement order correlations are only 0.008–0.035; lane miss CV is 12%.
The 25.4 ms tail belongs to large-fleet CPU/runtime scheduling contention,
not a deterministic lane or allocator. No fix attempted.

Machine report: `profiling-artifacts/n9/final-report.json`.

### Iteration 86 — supply-span decomposition: launch→prewarm supply owns the envelope

Analysis-only on retained E1 depth-2 n=3 traces; no new stamp/run/remedy.
Build `20ac4034`, embedded hash `261eaa43...`; source clean before/after.

Per-boundary first-fire-ready spans are 249.96/285.21/248.46 ms (36.75 ms
range). The conserving headline run is d2-r1 (median 249.956 ms):

| line | spread added |
|---|---:|
| inherited client launch | 23.000 ms |
| launch→engine receipt | 64.207 |
| receipt→task start | **111.506** |
| task→prewarm admitted | −0.001 |
| prewarm→instantiated | 34.329 |
| instantiated→guest main | 0.001 |
| guest→execution admitted | −0.023 |
| admission→first prep complete | 16.772 |
| prep complete→ready | 0.165 |
| **first-ready total** | **249.956** |
| residual | 0 |
| ready→dispatch (outside ready total) | 0.397 |

Internal early attribution trades across runs: receipt spread 87–237 ms,
task spread 153–237, prewarm-admitted 199–237. The stable binding boundary
is the **launch→prewarm-admission supply superstage**, which adds
175.7/214.2/186.5 ms beyond the inherited 23 ms.

Mechanism/code: `MAX_PREWARM_PROCESSES=64` semaphore
(`process.rs:103,209-216,502-523`) is acquired before instantiate and held
until `ProcessCtx::admit_execution` drops it (`ctx.rs:258-270`). The linker
actor does not serialize link work; it spawns each instantiate
(`linker.rs:343-393`), sharing only the InstancePre cache mutex
(`linker.rs:85-99`). Tokio workers default to min(visible,64)
(`worker/src/config.rs:362-372`).

Production prewarm-slot interval (admitted→execution admitted): max
concurrency 64, average 29.80, mean service 27.71 ms, envelope 233.41 ms.
Throughput 1,096.8 lanes/s × service 27.71 ms = Little's-law concurrency
30.40, within 2.0% of observed. The envelope is service/host-scheduling
limited on average, not simply width-limited, though the pool hits 64
transiently.

Service-under-load is the herd warning: at start concurrency 1–40, median
slot service is ~1–18 ms; bin 57–64 jumps to **112.2 ms p50 /146.4 ms p90**.
Retained B5 width256 stamps (not rerun): max concurrency256, average113.95,
mean service145.73 ms (**5.26x production**). Instantiation spread adds only
6.4 ms; the herd opens at guest main→execution admission (+214.7 ms:
guest setup/PTIR registration before driver bind), then admission→first prep
adds27.3 ms. Naive widening therefore relocates the bottleneck; no fix is
proposed here.

Artifacts: `profiling-artifacts/supply-span/analysis.json`,
`final-report.json`, and per-run `*-waterfall.csv`.

### Iteration 87 — 4×4 host/prewarm factorial: worker count owns; width has a knee

Follow-up experiment requested after the supply-span report. Predictions
committed first (`2242fb12`). One experiment binary exposed only
`PIE_EXPERIMENT_MAX_PREWARM_PROCESSES`; depth2, c0/256, n=3 per cell.
Experiment hash `8e2999b0...`; override removed and production rebuilt to
`261eaa43...`; no default changed.

Whole tok/s matrix (prewarm 16/32/64/128):

| workers | 16 | 32 | 64 | 128 |
|---:|---:|---:|---:|---:|
| 16 | 28,479 | 29,412 | **29,781** | 28,553 |
| 32 | 28,912 | 28,418 | 29,169 | 28,749 |
| 64 | 25,100 | 25,258 | 25,568 | 24,668 |
| 128 | 22,215 | 23,139 | 22,101 | 21,351 |

**Worker count is the dominant control.** Workers16–32 beat workers64 by
~14–17% and workers128 by ~25–39%. More workers do not remove serialization;
they create host run-queue/scheduler contention and move the envelope between
receipt, task, permit, and prep.

Prewarm width is a secondary knee. At workers16: 16→32 gains 3.3%;
32→64 gains only 1.25%; 64→128 loses 4.1%. Raw best is workers16/prewarm64
(29,781 whole, 40,596 steady) but has 266.2 ms ready span and 185.3 ms slot
p99. The Pareto cell workers16/prewarm32 is only 1.24% slower, with 246.6 ms
ready span and 95.7 ms p99.

No cell is width-saturated on average: average slot concurrency stays below
70% of the configured limit in every cell, though limits are reached
transiently. At workers16, mean service rises **1.8→10.0→30.5→52.4 ms** as
prewarm width grows 16→32→64→128. This confirms service inflation and
diminishing returns, not a single fixed-width serial lock.

Bottleneck migration is explicit:

- low-worker cells alternate receipt→task and task→permit queues;
- workers64/prewarm16 is conveyor-bound; width32 removes it but launch receipt
  becomes dominant;
- high-worker cells accumulate task→permit and admission→prep backlog;
- max/max collapses into launch receipt plus prep.

Predictions: max/max-not-best CONFIRMED; high-parallelism herd CONFIRMED but
its stage depends on release pattern; expected 32–64-worker optimum REFUTED.
Raw best versus balanced Pareto is an operator objective choice, not a
self-ratified default.

Report: `profiling-artifacts/supply-sweep/final-report.json`.

### Iteration 88 — north-star A0 fresh gate rejects the workers16 pin

Predictions were committed before arms (`4f7fd523`). Baseline resolution found
two facts: the host-derived runtime default resolves to workers32/prewarm64 on
this 32-CPU box, so N9's 29,441 depth-2 result corresponds to the factorial's
workers32/prewarm64 cell (29,169); and this worktree had retained the older
depth-3 source default despite the north-star order naming depth2 as landed.
The depth-2 source correction is therefore retained independently.

Fresh paired depth-2 A/B on one binary (`9784a13a...`), n=3:

| arm | whole | steady | missing | deferred | depth-capped | demotions |
|---|---:|---:|---:|---:|---:|---:|
| workers32/prewarm64 | 27,619 | 39,270 | 2.93 | 1.53 | 0 | 286 |
| workers16/prewarm64 | 26,780 | 37,329 | 10.30 | 5.95 | 0 | 468 |

Workers16 whole deltas were -3.28%/-0.81%/+1.10%; steady was
-6.13%/-0.89%/-7.32%. It missed both preregistered +/-3% reproduction bands
(29,781 whole, 40,596 steady) and exceeded the 2x demotion gate. Missing and
deferred stayed inside their 2x gates. First-output SHA remained
`66fdcecbbed100f1` on both 256- and 128-request shapes.

**Verdict: FAILED GATES, BRANCHED.** The workers16 pin is preserved only on
`experiments/north-star-a0-pin`; it does not become production. The fresh
workers32/depth2 result replaces the stale A0 arithmetic for this run.
Machine report: `profiling-artifacts/north-star-a0/final-report.json`.

### Iteration 89 — paced birth-admission design frozen before implementation

`ptir-paced-admission-delta.md` replaces "widen prewarm" with a FIFO paced
birth coordinator. The production target is at most 32 concurrent births,
released in cohorts of 8 every 2.5 ms (four overlapping cohorts). The existing
permit lifetime is preserved exactly: acquire before instantiate, release at
first execution admission. Wait-all, scheduler membership, admission meaning,
driver behavior, and guest decode ownership are untouched.

The CPU-unification precheck reuses A0 traces. Median missing/wave is 49.04
during ramp versus 3.63 at steady (13.5x) while birth work is active, supporting
a direct test of burst smoothing before any separate-runtime surgery.

Predictions are registered in
`profiling-artifacts/paced-admission/predictions.json`: 95 ms first-ready span,
36.9k whole, 39.1k steady, ramp missing <=20/wave. Falsification bounds are
150 ms first-ready, >32 observed births, >30 ms service p50 at concurrency
25-32, or ramp missing >30/wave. Landing remains the narrower universal gate:
whole +>=5%, steady >=-1%, c1 bitwise on both shapes, and counters <=2x.

### Iteration 90 — A2 paced birth admission improves steady but misses ramp and bitwise gates

One experiment binary (`6b59d50d...`) compared the existing 64-permit path
with the preregistered 32-active, cohort-8/2.5 ms FIFO pacer, n=3:

| arm | whole | steady | missing | deferred | depth-capped | demotions |
|---|---:|---:|---:|---:|---:|---:|
| baseline | 27,271 | 37,402 | 11.97 | 6.50 | 0 | 332 |
| paced | 27,529 | 39,683 | 1.62 | 1.85 | 0 | 122 |

Whole paired deltas were -1.16%/+5.20%/-1.82% (median +0.95%, below the +5%
gate). Steady deltas were +10.27%/+6.10%/-2.42%. The pacer did cap observed
birth concurrency 64->32 and reduced median service p90 60.0->36.8 ms, so its
local mechanism worked.

The outer mechanism failed: median prewarm-admission spread grew
186.8->211.2 ms and first-ready span grew 237.7->249.1 ms, above the 150 ms
falsification bound. Pacing inside `Process::run` is downstream of the
receipt-to-task envelope. Wall conservation (candidate minus baseline) is
+12.45 ms ramp -57.41 ms steady +33.67 ms drain = -11.28 ms wall, residual 0.

Bitwise also failed decisively. Paced 256-request first-output SHAs were
`afb7d138c8367b6b`, `d063beb5e6f9ae05`, and `0839ba59cffdd058`; the 128 shape
was `d063beb5e6f9ae05`, all versus expected `66fdcecbbed100f1`.

**Verdict: POSITIVE BUT BELOW THRESHOLD, BITWISE FAIL, BRANCHED.** No pacing
code or experiment switch lands. The preregistered second iteration applied
only if the envelope improved while steady lost; the opposite occurred, so A2
stops after one build. Report:
`profiling-artifacts/paced-admission/final-report.json`.

### Iteration 91 — A3 vLLM ingest reference and multiplex prediction

No new run. Retained N7 vLLM streaming captures show median client send span
41.68 ms, first-token span 57.15 ms, and only 13.89 ms of send-to-first span
amplification. vLLM therefore absorbs a wider client submission envelope than
Pie while adding little internal spread. Pie's retained pre-engine line is
approximately 87 ms (23 ms client onset plus 64 ms launch-to-receipt).

The A3 experiment is preregistered before implementation at
`profiling-artifacts/pre-engine-ingest/predictions.json`: one wire message may
carry 256 launch records, but every record remains a separately addressed
process with its own input, process id, output stream, timing origin, and
failure result. Predicted engine receipt span is 12 ms, first-ready span
185 ms, whole 29.5k, and steady unchanged. Landing still requires whole +>=5%,
steady >=-1%, both bitwise shapes, and counter gates.

### Iteration 92 — A3 confirms upstream serialization, then fail-stops on missing

The multiplexed transport prototype carried 256 independent launch records in
one message and still created 256 process IDs and output streams. Pair 1
mechanism result:

| boundary | baseline | multiplexed | change |
|---|---:|---:|---:|
| engine receipt span | 144.2 ms | 1.6 ms | -142.6 |
| prewarm-admission span | 234.7 | 159.1 | -75.6 |
| first-ready span | 253.6 | 209.4 | -44.2 |
| ramp duration | 266.9 | 237.4 | -29.5 |
| drain duration | 327.1 | 249.2 | -77.9 |

The upstream transport/session serialization is real and removable. But the
simultaneous `process::spawn` burst moved the cost into steady scheduling:
27,249 whole (-2.95%), 36,458 steady (-8.37%), 18.46 missing/wave, 10.14
deferred/wave, 0 depth-capped, 500 demotions, versus baseline 28,077/39,790,
0/1.51/0, 145. The preregistered missing stop rule (15.49) fired after pair 1.

Wall conservation: -29.52 ms ramp +142.90 ms steady -77.90 ms drain =
+35.48 ms wall, residual 0. The 256-shape SHA remained bitwise, but the 128
shape was not run after the stop.

**Verdict: FAIL-STOPPED, BRANCHED, n=1 ONLY.** No performance claim or wire
change lands. A successor must put release control before `process::spawn`,
combining A2's density benefit with A3's upstream-envelope benefit; that
combined surgery was not preregistered. Report:
`profiling-artifacts/pre-engine-ingest/final-report.json`.

### Iteration 93 — B1 N3 delta finds the named host-value dependency already absent

`ptir-n3-delta.md` was written before code and stops B2 on a standing-premise
contradiction. The production c0 decode path already carries tokens device-side:
the guest's unseeded device-only `tok_in` is written by prefill/decode; pending
fixed-decode descriptors point directly at the pending device cell; and
`compose_fixed_decode` reads that token on stream before the graph. The
host-visible `out` mirror controls guest replenishment, not the token value of
an already pre-enqueued wave.

The requested per-slot scaffold exists historically but was not a dormant win:
`MachineryUploadArena` (`abc8a2b6`) used `kUploadStagingDepth` rotating pointers
and was reverted after n=3 showed a throughput wash and slightly worse
settlement (iteration 61). The generic next-input injector was deleted when
PTIR device channels superseded it. Standing K>2 would require implicit
successor creation, reintroducing operator-removed chain semantics.

**Verdict: B2 PARKED, no build.** Before re-scoping N3, an aggregate-only census
must show the fraction of steady waves that are device-composed and source
tokens from pending cells. If >=95%, the host-value premise is refuted and the
ledger line must be renamed replenishment/launch dependency. Flag-don't-
improvise applies.

### Iteration 94 — C1 scheduler-cost measurement preregistered

`profiling-artifacts/scheduler-cost/predictions.json` freezes aggregate-only
timers for the nonblocking scheduler pass, exact preview, every quorum
decision, poll timeouts, and exact dispatch composition, plus sparse procfs
thread snapshots over ramp [0,0.25] and steady [0.35,0.80].

Materiality is >=30.5 us exclusive work/wave (0.5% of a 6.1 ms period) or
>=0.10 pie-sched CPU core in either window. Below 15.25 us/wave and 0.10 core
parks scheduler rework. The existing 7.3 us "compose" line is explicitly the
GPU `compose_fixed_decode` Nsight duration, not Rust scheduler cost.
Flag-on/off n=3 must stay within +/-0.5% whole and steady or the vantage is
voided.

### Iteration 95 — C1 scheduler-cost vantage fails perturbation gate

The first flag-off/on pair was enough to void the vantage:

| arm | whole | steady | missing | deferred | depth-capped | demotions |
|---|---:|---:|---:|---:|---:|---:|
| off | 27,254 | 39,584 | 0 | 2.12 | 0 | 107 |
| on | 26,647 | 36,123 | 13.04 | 9.63 | 0 | 281 |

Whole moved -2.23% and steady -8.75%, both far outside +/-0.5%. Bitwise SHA
remained `66fdcecbbed100f1`, but performance perturbation is dispositive.

Directional observer counts explain the sensitivity but are NOT promoted:
34,778 nonblocking scan passes and 8,877 preview/decisions over 200 waves
(44.4 reevaluations/wave), plus 437 poll timeouts. Timer reads and aggregate
atomics at that cadence changed the scheduler being measured, repeating N8 A1.

**Verdict: C1 VOID, BRANCHED.** No CPU or per-pass magnitude enters the ledger,
and no scheduler-core build is authorized. The 7.3 us compose line remains the
GPU `compose_fixed_decode` Nsight duration, not host scheduler cost. Report:
`profiling-artifacts/scheduler-cost/final-report.json`.

### Iteration 96 — WavePlan unification design only

`ptir-waveplan-delta.md` specifies one immutable `WavePlan` shared by wait-all
decision and dispatch. A single pass records lifecycle skips, preparation/copy
barriers, stale/cancelled drops, exact selected launches, grouping/capacity,
and candidate/deferred/submitted pipeline sets. Dispatch consumes recorded
queue sequence IDs and does not re-run eligibility.

A scheduler-owned `queue_epoch` fail-stops stale plans. Wait decisions
recompose only on epoch change, depth change, or the quorum deadline; the
200 us poll remains a hang backstop. Single-owner correctness, wait-all,
driver serialization, retry, cancellation, and target-epoch rules remain.
Dense bitset lane state is a separate future step.

Per the run order, this is design only. C1 produced no accepted materiality
number, so no scheduler-core implementation is authorized.

### Iteration 97 — autonomous north-star closeout

No experiment passed every landing gate. Production retains the depth-2
correction (`0c8036e5`) and otherwise remains workers32/prewarm64. The fresh
n=3 production-behavior baseline is 27,619 whole /39,270 steady; no battery
reached the 35.5k D1 trigger, so gate-1 and a fresh vLLM anchor were not
attempted.

Trajectory and dispositions:

| point | whole | steady | result |
|---|---:|---:|---|
| fresh A0 baseline | 27,619 | 39,270 | production behavior |
| workers16 pin | 26,780 | 37,329 | failed/branched |
| paced birth | 27,529 | 39,683 | below threshold + bitwise fail |
| multiplexed ingest | 27,249 | 36,458 | n=1 missing stop |

The durable new diagnosis is compositional: multiplexing before
`process::spawn` removes the upstream envelope, while pacing after
`Process::run` improves density but is too late. A future design must pace
process-task creation behind multiplexed receipt. It was not pre-authorized
and is in `ptir-decisions-pending.md`.

B2 is parked because the named host-fed token-value dependency is already
absent in the device-composed path. C1 is perturbation-void. WavePlan remains
design-only.

Final production engine SHA
`aa7ad124fa1ddd6fc5bd82fbb36fc08d6ee0b5f1f286a3b89e09425d862fe215`;
inferlet SHA
`f5a7f4f6ee657eb7c7df2e26d3a2c4eae5a6c6a9feebd630684dee2fc4231732`;
c1 is `66fdcecbbed100f1` on both 256 and 128 shapes. Tracked source is clean,
raw profiling artifacts are retained, and no serve/benchmark processes remain.
Reports: `ptir-north-star-report.md`,
`profiling-artifacts/north-star/final-report.json`, and updated
`ptir-diag.md`. Patissier wiki: `ptir-north-star-autonomous-run`.

### Iteration 98 — correction: N3 token payload is device-side, but the host dependency remains

End-to-end audit corrects iteration 93. The narrow observation survives:
eligible fixed-decode waves do not bounce the `tok_in` token payload through
the host. The broad conclusion does not.

For every device-only channel, runtime sequence tickets point at pinned host
head/tail words. The predecessor `k_settle_host_channels_batch` system-release
stores those words; the successor `k_pull_validate_host_channels_batch`
system-acquire loads them. Every host-readable `out` cell is also copied D2H
before settlement and before the global `publications_done` event. Every later
wave stream waits that event. Thus an already pre-enqueued successor avoids
host CPU/guest execution, but still waits device->pinned-host control state and
host-output D2H.

Beyond depth2, the full callback -> guest `out.take` -> `ForwardPass.submit`
roundtrip replenishes the standing window. Device-composition fallback is
stronger still: descriptor cells are D2H-read with a stream synchronize, then
model inputs are H2D-uploaded.

**Corrected B verdict: REOPEN B2.** Do not add a duplicate token carrier.
Increment 1 should move device-only sequence truth to device memory and split
`device_commit_done` from trailing host-output publication, retaining K=2,
retry/pull_validate, dummy-run, poison, and host validation. Audit:
`profiling-artifacts/north-star/n3-roundtrip-audit.json`.

### Iteration 99 — N10 birth actors remain perturbation-blocked

Predictions were committed before arms (`80761283`). The ratified N10 shape
was depth2/workers16/prewarm64, c0/256 plus two warmups, 128 output tokens.
Three successively cheaper Session/process/linker observers all failed the
required +/-0.5% whole-and-steady gate. The final post-wall batched observer
moved whole +1.52% and steady -3.00%; H1/H2/H3 timings are therefore void.

The accepted existing fire ledger remained available for E-A3/E-A4.
Eight-client launch sharding stopped at n=1 with 27.00 missing/wave; the
six-thread dedicated birth runtime stopped at n=1 with 24.30. Both exceeded
the 15.49 stop threshold, so no n=3 verdict was attempted.

Fresh control n=3 was 26,725 whole / 38,670 steady, with first-ready spans
298.850/268.416/246.004 ms. Control r3 itself reached 31.79 missing/wave.
The conserving median-ready waterfall (r2) was 2.578 client onset +153.964
launch-to-receipt +54.392 receipt-to-task +47.362 prewarm-to-instantiated
+10.126 admission-to-prep + negligibles =268.416 ms, residual zero.

Strict outcome: actor attribution remains blocked; both counterfactuals are
n=1 stop-rule observations only. No remedy or production tuning was attempted.
Report: `ptir-n10-birth-actor-report.md`; machine result:
`profiling-artifacts/n10/final-report.json`.

### Iteration 100 — InstancePre tail compression does not improve throughput

The operator explicitly requested the previously parked
`PIE_LINKER_PREINSTANTIATE` flag arm. Predictions were committed first
(`e8fec125`), with the interpretation limited to an end-to-end flag result:
the full per-instance `WasmLinker` is still constructed before the cache
lookup.

Paired off/on n=3 on the restored production engine (`aa7ad124...`) produced
paired-median changes of -0.58% whole, -2.12% steady, and -5.53% first-ready
span. Ready changed -5.53%/+6.39%/-10.95% across pairs, so the ramp result was
mixed and below the preregistered meaningful threshold. No run crossed the
15.49 missing stop threshold.

The stage check explains why the flag is not a clean win: paired-median
prewarm-to-instantiated fleet spread worsened 11.817 ms and service p50
worsened 2.259 ms, although p90/p99 improved 10.484/58.324 ms. InstancePre
compresses a tail but leaves the full linker construction and singleton
lookups in place.

**Verdict: regression/inconclusive; keep default off.** No production change.
Report: `ptir-n10-instance-pre-report.md`; machine result:
`profiling-artifacts/n10-instance-pre/final-report.json`.

### Iteration 101 — true prelinked cache is promising but stop-blocked

The operator approved moving the `(ProgramName, generation)` cache lookup
ahead of all per-launch `WasmLinker`/WASI/Pie host-binding construction for
the no-dependency/no-Python path. Predictions and the delta were committed
before implementation (`b8f00048`), then refined before arms (`3b319672`) to
expect 2-3 ms/lane (512-768 ms aggregate) CPU removal and possible adjacent
receipt-to-task relief.

The first off/on pair on engine `efb91061...` moved whole
25,770→27,798 (+7.87%), steady 35,240→39,572 (+12.29%), and ready span
280.028→272.360 ms (-2.74%). Missing/deferred moved 28.91/8.33→0/0.39 and
demotions 495→389.

The mechanism decomposition showed prewarm-to-instantiated fleet spread
-37.790 ms and receipt-to-task spread -8.816 ms. Long tails compressed
(`link_work` p90/p99 -27.646/-80.449 ms), but p50 worsened 3.054 ms, failing
the preregistered direct p50 check.

**Stop:** the off control's 28.91 missing/wave exceeded the 15.49 threshold.
No n=3 claim is accepted. The implementation is preserved only on
`experiments/n10-prelinked-instance-pre`; production is restored unchanged.
Report: `ptir-n10-prelinked-instance-pre-report.md`; machine result:
`profiling-artifacts/n10-prelinked-instance-pre/final-report.json`.

### Iteration 102 — N11: fire timing does not manufacture the ramp; producer-depth drift located

N11 and both addenda were preregistered in
`profiling-artifacts/n11-fire-timing/predictions.json` before arms. The first
A capture was discarded after discovering a stale guest3 WASM; all accepted
arms use rebuilt guest2 SHA `8eea2f77...` and one engine
`a15cc7b6...`.

Device first-full medians were A 256.749 ms, B full-timing regular-file
271.134 ms, and C full-timing tmpfs 298.188 ms. A/B=0.947 passes the 0.85
envelope acquittal rule: full fire timing does not manufacture the ramp.
It still moved whole -3.11% and emitted about 6.8k timestamped events in the
first 300 ms.

The stderr convoy hypothesis was not confirmed. Prior routing and B were
regular files, not pipes. Main workers slept in `futex_do_wait` at nearly the
same rates in A/B/C (86.5/86.3/83.5%); no pipe/write wchan differentiated B.
Tmpfs C improved whole 4.7% versus B but worsened device envelope 10.0%, so
neither backing-store nor lock/syscall dominance passed strictly.

A itself failed the pin-health rule: 25,514 whole and 574 demotions. The tree
bisect held engine cap2 fixed and changed only compiled guest depth. Guest3
versus guest2 improved whole +8.25%, steady +4.24%, missing 20.35→0, and
demotions 574→371. The old factorial anchor was effectively guest3/cap2; the
later matched guest2/cap2 default removed its queued-credit reservoir.

Arm D's in-memory roundtrip ledger failed perturbation (-2.20% whole, -8.92%
steady), so its p90s are void. Existing-ledger R1 nevertheless confirmed the
singleton amplifier: 76.9% of p90+ get_component completions clustered within
1 ms. R2 showed distinct earlier-task and singleton tails (Jaccard 0.041,
Spearman -0.274), refuting a shared-lane root disease.

S1 traffic is exactly 512 messages (256 launch responses + 256 Returns), no
per-token streaming; the channel never exceeded audited depth179/1000, but D
failure leaves the strict verdict void. S2 is acquitted: no filesystem wchans,
ctx/store p99 about 0.01 ms, max 0.020 ms.

Conditional off-CPU stacks were attempted, but all 429 `/proc` stack reads
were denied (`perf_event_paranoid=4`, no sudo). Wchan attribution remains
417/429 at `futex_do_wait`; stack owner is blocked.

The operator subsequently authorized privileged BCC. A one-second
ramp+early-steady off-CPU capture attributed the 16 main workers' 11.96
core-seconds as: 46.9% true idle futex park, **26.4% blocking driver
`SubmissionCompletion` crossbeam receive**, **17.2% `KvStore` mutex wait**,
6.1% other named waits, 3.3% epoll, 0.12% Wasmtime/hostcall, and only 0.004%
stderr/fire-timing lock. This identifies the missing sleep state but is
conditional rather than a ramp-only share because the capture spans one
second.

Report: `ptir-n11-fire-timing-report.md`; machine result:
`profiling-artifacts/n11-fire-timing/final-report.json`.

### Iteration 103 — N12 stops at guest3/cap2 anchor reproduction

N12 predictions were committed before arms (`4f0c1968`). Phase 0 used the
clean production engine `8db6b8eb...`, compiled guest3 `f5a7f4f...`, cap2,
workers16, prewarm64, and compact ledger only.

Whole runs were 27,098 / 26,843 / 28,303; median 27,098. N5 steady median was
39,579, device first-full 283.404 ms, sustained-full 278.906 ms, missing
0.55/wave, deferred 1.25/wave, depth-capped zero, and demotions367.

G0 required 27,203.73–28,032.27 whole (±1.5% around 27,618). The observed
-1.883% misses the lower bound by 105.9 tok/s, so **G0 failed**. Per the work
order, Phase 1 call-site parsing, Phase 2 ramp/steady off-CPU windows, and
Phase 3 timeline were not run. No anchor was ratified; 29,781 remains
unreproducible-historical and 27,618 remains provisional.

Report: `ptir-n12-worker-captivity-report.md`; machine result:
`profiling-artifacts/n12-worker-captivity/final-report.json`.

### Iteration 104 — N12 override: worker captivity is ramp-concentrated

The operator overrode the failed G0 (`c69ba3a5`) and authorized Phases 1–3.
Phase 1 could not split call sites: optimized N11 stacks terminate at
`SubmissionCompletion` recv (3.153 main-worker core-s) and
`Mutex<KvStore>::lock` (2.058 core-s), with caller frames unknown.

Phase 2 attached BCC before client fire and captured exact 350 ms windows.
Ramp RPC captivity was 56.8/68.4%, KV mutex 8.0/6.1%, combined 64.8/74.5%.
Both ramp runs failed G2 (+3.53/+2.52% whole), so H-CAP MAJOR is conditional.
Steady RPC was 13.9/17.3% and KV 21.0/21.1%; only steady run2 passed G2.
RPC is ramp-heavy rather than steady-heavy.

Phase 3 used privileged BPF interval events and 5 ms buckets over 0–500 ms.
Both sampler runs passed G3 (+0.095/+0.448% whole). Captive worker-time before
device first-full was 78.4/83.3%, median 80.9%, passing the ≥60% rule.
Average ramp workers were approximately 7.2 RPC-captive, 1.6 KV-captive,
2.4 on-CPU, and 4.8 idle.

Strict result: G0 anchor not ratified; H-CAP MAJOR conditional; ramp
concentration accepted; caller ranking unresolved. Report:
`ptir-n12-worker-captivity-report.md`; machine result:
`profiling-artifacts/n12-worker-captivity/final-report.json`.
