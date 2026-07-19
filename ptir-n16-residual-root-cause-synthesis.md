# N16 residual root-cause synthesis

Date: 2026-07-19

Scope: existing artifacts and source only. No new benchmark, tuning, or runtime
change was made.

## Executive verdict

The broad culprit search is complete enough to stop hunting unrelated locks,
GPU polling, worker counts, or finalize paths. The leading remaining model is
a **bimodal scheduler orchestration failure**, but its detailed state shares
come from one perturbed U5 trace and are not yet a production B4 causal ledger:

> A fleet-wide submit burst enters an unbounded two-hop preparation pipeline.
> A single preparation worker and the scheduler's outer-loop result drain turn
> that burst into preparation-admission and queue-order tails. The quorum then
> converts a rare tail into a catastrophic narrow wave, which perturbs the next
> settlement/resubmission phase and feeds the cycle.

This is narrower than "phase jitter":

1. **Preparation admission** is the largest state in the diagnostic trace.
2. A second large population is already **policy-ready but named missing** at
   the quorum decision, implicating a queued preparation/pre-launch barrier or
   an accounting inconsistency.
3. Guest/settlement phase supplies the burst that excites those queues, but the
   n=10 wake-jitter experiment recovers only a minority of the gap.
4. Quorum patience/demotion is an amplifier, not the initiating cause.

The exact policy-ready subtype remains unresolved because the trace does not
record whether it was hidden by queued preparation, pre-launch copy, or an
accounting inconsistency. Ordinary pipeline order, retry, and grouping paths
are already classified as composer-deferred by the current code.

## Gap to explain

The formal B4 matrix measured A at 40,041.87 steady tok/s and C4 at 34,482.72:
a **5,559.15 tok/s (-13.88%)** residual. The later n=10 same-day curve measured
A at 40,819.90 and dormant J0 at 34,818.42: a **6,001.48 tok/s (-14.70%)**
residual. All C4 runs were below all paired A runs.

The whole-run gap is much smaller because B4 reaches full width about 96 ms
earlier. The n=10 whole medians are 28,768.18 A versus 27,575.63 J0, a
1,192.55 tok/s gap.

J1500 raised steady by 1,391.38 tok/s, or **23.18% of the steady gap**, and
whole by 210.94 tok/s, or **17.69% of the whole gap**. It still remained
11.29% below A steady, and 5/10 outputs diverged. This is only conditional net
recovery: the unsound intervention neither proves nor upper-bounds the true
wake-phase contribution.

The later N16c one-shot gives direct but unreplicated support to the queue
model. Capping active preparations at 32 raised steady by **8.94%**, reduced
missing by **47.14%**, and reduced deferred by **84.72%** with identical
request-0 output. Cap 8 and cap 1 did not continue the trend.

## Wave-level conservation

The existing full-fire U5 trace is perturbed by -3.40% whole and is formally
void for headline magnitudes. Its internal lane accounting nevertheless
reconciles exactly and the run retained the canonical output.

| N5 metric | A | U5 |
|---|---:|---:|
| Waves | 75 | 74 |
| Mean batch width | 254.55 | 219.36 |
| Median batch width | 255 | 256 |
| Exactly full-width share | 44.0% | 77.0% |
| Effective N5 period | 6.222 ms | 6.664 ms |
| Missing lanes | 0 | 1,662 |
| Composer-deferred lanes | 109 | 1,049 |

U5 is not uniformly narrow: its median wave is full. Eleven waves with
`missing >= 32` contain **1,619/1,662 = 97.41%** of all missing lanes. Rare
catastrophic phase breaks, not average capacity, dominate the loss.

Exact fixed-window density times wave frequency gives 40,913.32 lane-tok/s
for A and 32,917.14 for U5. A descriptive two-factor Shapley split assigns
the conditional 7,996.18 lane-tok/s trace gap as:

| Component | Lane-tok/s | Share |
|---|---:|---:|
| Lower wave density | -5,467.02 | 68.37% |
| Lower wave frequency | -2,529.16 | 31.63% |

The period is longer despite the smaller average batch. That direction is
inconsistent with raw GPU work being the primary cause; host/quorum waiting is
overriding any cheaper narrow-wave compute.

## Exact missing-state decomposition

For every N5 wave, the analysis uses the quorum's named
`straggler_demotion.missing` PIDs and decision timestamp, then locates each
PID's next eventual committed fire. Deferred identities are the exact set
`active - participants - named_missing`.
For both arms:

```text
absent lanes = reported missing + reported deferred
reported missing = sum(attributed non-deferred states)
residual = 0
```

### All U5 N5 waves

| State at dispatch | Lanes | Share of missing |
|---|---:|---:|
| Enqueued, preparation not started | 781 | **46.99%** |
| Quorum `wave_ready > 0`, but named missing | 331 | **19.92%** |
| Prior fire settled, successor not submitted | 246 | **14.80%** |
| Prior fire still in flight | 166 | **9.99%** |
| Preparation finished, readiness not published | 104 | **6.26%** |
| Submitted, not scheduler-enqueued | 29 | **1.74%** |
| Preparation executing | 5 | **0.30%** |
| **Total** | **1,662** | **100.00%** |

### Eleven burst waves

| State at dispatch | Lanes | Share of burst missing |
|---|---:|---:|
| Enqueued, preparation not started | 780 | **48.18%** |
| Quorum `wave_ready > 0`, but named missing | 314 | **19.39%** |
| Prior fire settled, successor not submitted | 246 | **15.19%** |
| Prior fire still in flight | 162 | **10.01%** |
| Preparation finished, readiness not published | 90 | **5.56%** |
| Submitted, not scheduler-enqueued | 22 | **1.36%** |
| Preparation executing | 5 | **0.31%** |
| **Total** | **1,619** | **100.00%** |

The two dominant scheduler-side states account for **66.91%** of all missing
and **67.57%** of burst missing. Actual preparation execution accounts for
only 0.30%.

For the 331 named policy-ready missing lanes, readiness preceded the decision
by 5.976 ms p50, 16.716 ms p90, 16.769 ms p99, and 17.051 ms max.
Composer-deferred ages are measured separately.

The A trace has zero missing. Its 109 absent lanes were all exactly reconciled
as composer-deferred.

## Code-level mechanism

The source implements the measured queue:

1. The scheduler drains its shared inbox only at the top of an outer iteration
   (`worker.rs:2047-2097`).
2. `dispatch_ready_items` then enters an unbounded inner loop
   (`worker.rs:3338-3366`).
3. Every independent preparation is sent to one unbounded crossbeam queue
   (`worker.rs:3444-3459`).
4. A single `pie-prepare` thread consumes that queue serially
   (`worker.rs:1485-1523`).
5. Finished preparations return as `PreparationFinished` on the same scheduler
   inbox (`worker.rs:1516-1518`), but cannot become ready until the scheduler
   returns to its outer inbox drain (`worker.rs:2446-2507`).

This architecture can enqueue a fleet cohort before consuming the first
results produced concurrently. Aggregate CPU utilization does not protect
latency: the prepare thread is parked 88.0% and the scheduler 65.6% over N5,
but short critical bursts can still consume a full 6 ms wave window.

Candidate preview supplies a plausible second mechanism:

- Active preparations establish a per-pipeline ordering floor
  (`worker.rs:3144-3172`).
- Pending preparation and pre-launch-copy entries establish pipeline/instance
  barriers (`worker.rs:3203-3231`).
- Queued preparation/pre-launch barrier lanes remain awaited rather than
  ordinary composer-deferred work
  (`worker.rs:3294-3328`).

That policy is consistent with the 331 named missing entries whose
`wave_ready` was already nonzero. It is not proof: if neither queued
preparation nor pre-launch copy applies, this class is a quorum accounting
inconsistency. Exact subtyping needs one reason stamp.

The single preparation worker and outer-loop structure already existed at the
pre-B1 source commit `de54822a`. B1 did not create this queue; it changed the
arrival regime that exercises it. B1 compressed task starts from 241.022 ms to
11.074 ms. Later de-blocking removed additional accidental staggering. A
drip-fed the same scheduler, while the current path presents synchronized
cohorts and occasional 13-30 ms tails.

## Causal graph

```text
B1/B2/B3/B4 remove blocking and compress fleet phase
       |
       v
settled lanes wake/re-submit in a cohort
       |
       +--> guest/previous-fire tail (24.37% of missing)
       |
       v
shared scheduler inbox -> unbounded preparation enqueue
       |
       v
single prepare worker + outer-loop-only result drain
       |                         |
       |                         +--> result publication tail (6.26%)
       +--> preparation admission tail (46.99%)
       |
       v
queued preparation/pre-launch barrier, or accounting inconsistency (19.92%)
       |
       v
6 ms quorum expiry -> catastrophic narrow wave
       |
       v
split completion/wake phase -> next cohort is more irregular
```

## Ranked remaining culprits

| Rank | Mechanism | Confidence | Measured reach |
|---:|---|---|---|
| 1 | Episodic KV mutex waits stall the single prepare worker, then same-lane runahead amplifies the queue | High structural identity, conditional magnitude | N17: 45/45 >=500 us preps are 99.26% KV wait; 35/45 dominant overlapping holders are scheduler/finalizer; 12/18 bursts overlap |
| 2 | Policy-ready work still named missing | Medium; subtype unresolved | 19.92% of diagnostic missing; ready-age p99 16.77 ms |
| 3 | Guest/settlement phase collapse feeding the queue | Medium-low | 24.79% of diagnostic missing states; J1500 net recovery 23.18% but output-divergent |
| 4 | Scheduler result-drain quantization | Medium-low | 6.26% of diagnostic missing; prepared→ready p99 8.76 ms vs A 77 us |
| 5 | Quorum/demotion nonlinear feedback | High as amplifier, low as root | 11 burst waves hold 97.41% of missing; window response is non-monotonic |
| 6 | OS runnable-to-on-CPU latency during critical bursts | Open, lower rank | Aggregate parked data cannot distinguish asleep from runnable-but-descheduled |
| 7 | Timing-sensitive run-ahead/order correctness issue | Open correctness issue, unproven performance cause | J500 and J1500 each diverged in 5/10 outputs |

## Eliminated or bounded causes

| Hypothesis | Disposition | Evidence |
|---|---|---|
| Remaining submit mutex is the root | Refuted | U5 removed the final known mutex; steady remained 11.26% below paired A |
| Submit-side reclaim/KV mutex convoy is the root | Refuted | Blocked mass migrated after each submit-lock removal; B4/U5 did not recover |
| Direct channel-read finalize wait | Refuted | 0.00375% of accepted burst other-block time |
| Preparation computation saturation | Refuted | 29 us p99; 0.30% of missing caught executing; worker parked 88% |
| Scheduler CPU saturation | Refuted as continuous load | Scheduler parked 65.6%; failure is episodic |
| Continuous KV finalizer saturation | Refuted; episodic indirect holds remain | Finalizer is usually parked, but N17 links scheduler-tag holds to 35/45 long prepare waits |
| Too few Tokio workers | Refuted | 16→32 workers reduced steady and approximately doubled missing |
| Steady SchedulerHandle RPC/oneshot overhead | Refuted for this shape | N13 found zero scheduler control items in N5 |
| Persistent bad lane subset | Refuted | Missing rotates over all 256 lanes; top-10 share only 5.52% |
| Simple "6 ms is too short" | Refuted | 3/9/12 ms response is non-monotonic |
| Demotion count alone | Refuted | Current arms can have fewer demotions while substantially slower |
| Runtime→driver busy wait/event polling | Refuted as boundary cause | Launch is synchronous enqueue FFI; measured dominant states precede launch |
| Raw GPU forward work | Strongly bounded for this regression | Current trace has smaller batches but longer periods; most missing is pre-dispatch |

## Caveats

1. The stage conservation uses one U5 full-fire run. Its -3.40% whole
   perturbation and inflated -19.54% traced steady gap make the shares
   diagnostic-only, even though lane counts reconcile exactly.
2. U5 was intentionally unsound and is not production-ratified.
3. B4's deep stack capture was +4.34% perturbed; a 99% blocked-stack share was
   never 99% of throughput loss.
4. Cross-campaign A medians vary. Only paired or same-day comparisons carry
   headline weight.
5. N16b continued under an operator override after output divergence. Its
   performance curve is not same-operation causal proof.
6. Existing output checks hash request 0's returned text, not every request's
   complete token stream.
7. The 331 policy-ready missing lanes are directly named, but current events
   do not identify queued preparation versus pre-launch barrier versus
   accounting inconsistency.

## Discriminating measurements

The next round should remain measurement-first and proceed in this order:

N16c has already supplied a positive one-shot intervention at cap32. It must
not be promoted to a fix or causal magnitude without replication.

1. **Compact queue-state telemetry on production B4.** Stamp scheduler dequeue,
   preparation-queue send, worker receive, worker completion, result dequeue,
   ready publication, and outer-loop iteration ID. Record preparation queue
   depth, scheduler inbox depth, pending length, and active preparations.
2. **Reason-stamp every absent lane at wave decision.** Distinguish active
   earlier    preparation, pre-launch copy, and accounting inconsistency separately;
   retain ordinary pipeline order, retry, grouping, generation, and composer
   defer categories. This closes the 19.92% policy-ready class.
3. **Scheduler wake latency.** Capture wakeup→on-CPU latency for `pie-sched-0`
   and `pie-prepare` around the eleven-type burst windows. This separates OS
   scheduling from busy inner-loop delay.
4. **Replicate N16c cap32 versus unlimited.** Use interleaved n=3 and passive
   queue telemetry; require all-request token hashes.
5. **Externally seeded phase test.** Stagger initial process admission by a
   deterministic schedule without delaying per-token channel wakes. Evaluate
   steady only and require all-request token hashes. This tests phase
   hysteresis without the unsound N16b seam.
6. **B4 3 ms/6 ms repeat.** Only after root telemetry, replicate the policy
   amplifier on sound B4 rather than U5.

If telemetry confirms the code model, the likely implementation target is not
more workers or another lock removal. It is bounded/fair preparation pumping
and prompt result draining, while preserving per-pipeline order, followed by
explicit treatment of the barrier subtype currently reported as ready-but-
missing.

## Artifacts

- Machine attribution:
  `profiling-artifacts/n16-phase-jitter/residual-stage-attribution.json`
- Per-wave A attribution:
  `profiling-artifacts/n16-phase-jitter/derived/A-full.n5-missing-stage-attribution.csv`
- Per-wave U5 attribution:
  `profiling-artifacts/n16-phase-jitter/derived/U5-full.n5-missing-stage-attribution.csv`
- Reproducer:
  `benches/analyze_n16_residual.py`
- Source reports:
  `ptir-b1-scheduler-async-report.md`,
  `ptir-b2-assembly-quorum-report.md`,
  `ptir-b3-settle-deblock-report.md`,
  `ptir-b3-post-other-block-report.md`,
  `ptir-b4-submit-delock-report.md`,
  `ptir-u5-unsound-visible-bound-report.md`,
  `ptir-n13-steady-forensics-report.md`,
  `ptir-n14-kv-holder-report.md`,
  `ptir-n16-phase-jitter-report.md`,
  `ptir-n16b-repeat-report.md`,
  `ptir-n16c-prep-cap-report.md`,
  `ptir-n17-prep-delay-report.md`.
