# N17 preparation delay source profiling

Date: 2026-07-19

## Verdict

**The long preparation service is KV mutex wait, not preparation work.**

Every N5 preparation lasting at least 500 us matched a `host-other` KV lock
wait beginning within 1.4 us of preparation start and ending inside the same
preparation interval:

| Metric | Value |
|---|---:|
| N5 preparations | 14,881 |
| Preparations >=500 us | 45 (0.302%) |
| Their share of all preparation service | **57.67%** |
| Long-prep duration | 75.018 ms |
| Matched KV wait | **74.463 ms (99.26%)** |
| Matched KV hold | 0.476 ms (0.63%) |
| Lock-start delta p50 / p99 | 0.274 / 1.264 us |

The dominant recorded overlapping holder was `scheduler` in 35/45 waits
(77.78%) and `host-other` in 10/45. `scheduler` is the flat-combining
`pie-kv-finalize` executor's lock tag.

This revives finalization as an **indirect** cause: not a Tokio worker waiting
in the finalize call path, but the single preparation worker waiting for the
KV mutex while the finalizer holds it.

All magnitudes are conditional. The combined profile changed whole throughput
by -3.49% and request-0 output diverged.

## Battery and perturbation

| Arm | Whole tok/s | N5 steady | Missing/wave | Deferred/wave | First-full | Output SHA |
|---|---:|---:|---:|---:|---:|---|
| Compact control | 28,332.87 | 36,492.57 | 11.887 | 4.606 | 191.062 ms | `66fdcecbbed100f1` |
| Full + KV trace | 27,344.00 | 31,044.47 | 36.319 | 12.875 | 195.407 ms | `0839ba59cffdd058` |

The -3.49% whole delta exceeds the 3% magnitude gate. The trace is therefore
not a throughput comparison, but the within-trace lock boundary matches and
conservation are retained as conditional structural evidence.

## Stage tails

| Stage | p50 | p90 | p99 | Max |
|---|---:|---:|---:|---:|
| Submit -> scheduler enqueue | 322 us | 1.401 ms | 3.149 ms | 6.074 ms |
| Enqueue -> preparation start | 315 us | 3.887 ms | **15.719 ms** | 25.781 ms |
| Preparation service | 2 us | 3 us | 55 us | **6.749 ms** |
| Prepared -> readiness publication | 2 us | 598 us | **5.392 ms** | 6.906 ms |

The median work remains trivial. Rare KV waits create the service tail, and
the serial preparation lane converts it into a much larger admission tail.

## Queue-delay anatomy

There were 636 fires with enqueue-to-preparation delay >=10 ms.

| Prepare-worker busy share during the wait | Fires | Share |
|---|---:|---:|
| <25% | 116 | 18.24% |
| 25-50% | 243 | 38.21% |
| 50-95% | 110 | 17.30% |
| >=95% | 167 | 26.26% |

The distribution is bimodal: median busy share is 43.40%, but p90 is 99.41%.
Thus neither "the worker was always idle" nor "the worker was continuously
saturated" is correct.

For 525/636 long-wait fires (82.55%), the successor had already been enqueued
before the previous fire of the same process published readiness. The
per-preparation-lane serialization therefore amplifies one KV wait into
multiple successor admission delays:

```text
KV finalizer/other holder
  -> prepare worker waits on stores.kv
  -> same-pipeline preparation lane stays active
  -> run-ahead successors remain pending
  -> fleet preparation-admission tail
  -> narrow wave
```

After the predecessor publishes, the successor still waits a median 2.546 ms
before preparation starts, reflecting the global preparation backlog and
scheduler pass cadence.

## Burst cross-check

The profile contains 18 N5 waves with `missing >= 32`. Twelve overlap at least
one matched >=500 us preparation KV wait in their formation window:

| Metric | Value |
|---|---:|
| Burst waves | 18 |
| With long preparation KV wait | **12 (66.67%)** |

This passes the preregistered majority-overlap rule. Six bursts remain
unexplained by a >=500 us wait and require the candidate-barrier/result-
publication reason stamps identified by the N16 synthesis.

## Preregistered readings

| Hypothesis | Result | Verdict |
|---|---|---|
| >=10 ms waits have median worker-busy share >=80% | 43.40% | **REFUTED** |
| >=60% of long prep is mostly KV wait | 45/45; wait is 99.26% of duration | **SUPPORTED** |
| <1% of prep consumes >=50% service | 0.302% consumes 57.67% | **SUPPORTED** |
| >=50% of bursts overlap long prep wait | 12/18 = 66.67% | **SUPPORTED** |

## Reconciliation with earlier rounds

- B3-post's direct finalize-path share of 0.00375% covered only the 16 main
  Tokio workers. It did not capture `pie-prepare`, so it does not contradict
  this result.
- N14 identified millisecond `scheduler` KV holds, but only 31.25% B2 burst
  overlap under a perturbed older arm. N17 profiles sound B4 behavior and finds
  66.67% conditional overlap.
- U5 showed that removing the submit-side visible-token lock did not recover
  throughput. N17 identifies the remaining scheduler preparation lock, whose
  acquisition is semantically required by `kv::prepare`.
- N16c cap32 reduced missing because it bounded amplification after a stalled
  preparation; it did not remove the KV wait that initiates the stall.

## Caveats

1. Profile magnitude is void and output diverged.
2. KV trace records lack thread IDs. The prep-lock identity is matched by an
   extremely tight boundary: wait start lies within 1.4 us of preparation
   start and lock completion lies inside the same interval.
3. The holder classification selects the recorded hold with maximum overlap.
   One wait can span several successive holders.
4. The 250 us threshold omits shorter lock events.

## Artifacts

- Machine report:
  `profiling-artifacts/n17-prep-delay/final-report.json`
- Per-preparation attribution:
  `profiling-artifacts/n17-prep-delay/derived/preparation-delay-attribution.csv`
- Burst overlap:
  `profiling-artifacts/n17-prep-delay/derived/burst-lock-overlap.csv`
- Fire timing:
  `profiling-artifacts/n17-prep-delay/arms/profile/profile.fire-timing.ndjson`
- KV trace:
  `profiling-artifacts/n17-prep-delay/arms/profile/kv-lock.csv`
- Reproducer: `benches/analyze_n17.py`
- Predictions: `profiling-artifacts/n17-prep-delay/predictions.json`
- Predictions commit: `1f7029c8`
