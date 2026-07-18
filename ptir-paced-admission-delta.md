# Paced birth admission design delta

Date: 2026-07-18  
Status: design before implementation  
Scope: Track A2 only; no wave-policy or barrier change

## Problem and measured baseline

The c0/256 birth envelope is not composer capacity. Existing supply-span data
puts the median first-ready span at approximately 250 ms and attributes the
stable owner to launch through prewarm admission. The current prewarm semaphore
admits a burst of 64 tasks, and service time inflates sharply near that limit:

- concurrency 57-64: 112.2 ms service p50, 146.4 ms p90;
- retained width-256 herd: 145.7 ms mean service, 5.26x production;
- the width-256 herd opens after guest main, not in Wasm instantiation.

The fresh A0 depth-2/workers32/prewarm64 baseline is 27,619 whole and 39,270
steady tok/s. Existing A0 traces also test the CPU-unification hypothesis
without a new vantage:

| window | waves | missing/wave | deferred/wave | batch |
|---|---:|---:|---:|---:|
| ramp | 42 | 49.04 | 8.71 | 86.83 |
| steady | 101 | 3.63 | 1.80 | 250.67 |
| drain | 56 | 35.17 | 12.75 | 68.50 |

Ramp missing is 13.5x steady missing while birth work is active. This does not
prove a particular Tokio or Linux sub-owner, but it is sufficient to test
whether smoothing birth work shields the wave-critical replenishment loop.

Sources:

- `profiling-artifacts/supply-span/final-report.json`
- `profiling-artifacts/supply-sweep/final-report.json`
- `profiling-artifacts/north-star-a0/analysis.json`
- `runtime/engine/src/inferlet/process.rs`

## Invariants

This delta does not alter:

- the wait-all quorum or its wave window;
- which process is execution-admitted;
- the meaning or lifetime of execution admission;
- scheduler membership, demotion, grouping, or wave formation;
- driver program identity or guest ownership of the decode loop.

Only the time at which a process begins the existing prewarm-to-first-admission
birth interval changes.

## Proposed production structure

Replace the burst-permitting prewarm semaphore with a single FIFO
`BirthAdmission` coordinator. `Process::run` awaits a birth permit at the same
point where it currently awaits `PREWARM_ADMISSION`. The RAII permit remains
installed in `ProcessCtx` and is released at the existing
`ProcessCtx::admit_execution` boundary.

The coordinator uses:

- maximum active births: 32;
- release cohort: 8;
- cohort interval: 2.5 ms;
- maximum overlapping cohorts: 4;
- FIFO order by coordinator arrival.

At startup, one cohort is released immediately. Every 2.5 ms, the coordinator
releases up to eight additional waiters while active births remain below 32.
Permit release immediately makes capacity available, but the next release is
still cohort-paced rather than waking a replacement herd synchronously.
Thirty-two cohorts release 256 lanes over 77.5 ms; the service tail has
approximately 22.5 ms remaining under the 100 ms envelope target.

Cancellation is RAII-safe: dropping a granted permit returns one active slot;
a closed waiter is skipped without consuming capacity. Initialization remains
once-only. The superseded semaphore and its `MAX_PREWARM_PROCESSES` production
path are deleted if the change lands.

## Experiment shape and clean landing

The experiment build may temporarily expose
`PIE_EXPERIMENT_BIRTH_PACING=0/1` so paired arms use one binary. The off arm is
the existing 64-permit semaphore and the on arm is the FIFO pacer. This switch
and the old path are experiment-only.

If every gate passes, the production patch removes:

- `PIE_EXPERIMENT_BIRTH_PACING`;
- the old semaphore path;
- the dual controller representation.

The landed code has one production path: paced birth admission.

## Predicted result and gate arithmetic

The target first-ready envelope is 95 ms (hard falsification bound: 150 ms).
Against the fresh median 253 ms ramp onset, that removes approximately 158 ms
from entry. N7/B4 says drain mostly mirrors entry, so the predicted drain
reduction is 120-158 ms.

With 32,768 output tokens and the fresh 1.186 s median wall:

| line | prediction |
|---|---:|
| entry reduction | 158 ms |
| drain reduction | 140 ms |
| predicted wall | 0.888 s |
| predicted whole | 36.9k tok/s |
| predicted steady | 39.1k tok/s |
| whole/steady | 0.944 |
| arithmetic residual | 0 |

The point prediction is deliberately more aggressive than the landing gate.
Promotion still requires paired n=3 whole improvement of at least 5% and
steady no worse than -1%.

## Falsification and safety metrics

The mechanism is falsified if any of these hold:

- first-ready span remains above 150 ms;
- observed birth concurrency exceeds 32;
- service p50 at concurrency 25-32 exceeds 30 ms;
- ramp missing does not fall below 30/wave;
- entry shrinks but drain does not shrink by at least 50% of entry's change;
- whole gains less than 5% or steady loses more than 1%.

Existing lifecycle and scheduler-wave stamps measure every item offline. No new
per-lane live classifier is added. The stop rule remains: any production-shape
run with steady missing above 15.49/wave stops Track A2.

## CPU partition axis

The first increment deliberately tests pacing alone because it is the smallest
change that reduces synchronized runnable bursts. A separate birth Tokio
runtime is authorized only as the second and final iteration if pacing meets
the envelope mechanism prediction but steady falls from replenishment
contention. That iteration would run instantiate/setup work on a small
dedicated runtime and return the completed Store/Instance to the main process
task before guest execution. It is not implemented speculatively.

## Pre-engine boundary

This design begins at engine process task admission. It does not claim the
inherited approximately 23 ms client launch onset or launch-to-receipt share.
Transport submission is Track A3 and remains a separate fairness decision.
