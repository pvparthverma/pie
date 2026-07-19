# N19 cumulative KvStore ablation

Date: 2026-07-19

## Verdict

The dominant host-side component is **commit bookkeeping/global collection**,
not hash metadata or the deferred executor boundary.

The first ladder below established the combined commit/finalizer prize but was
confounded; the refined ladder later in this report provides the final split.

| Level | Cumulative change | Whole median | N5 steady median | Missing/wave | Deferred/wave | Demotions |
|---:|---|---:|---:|---:|---:|---:|
| L0 | Default | 27,127.80 | 35,661.09 | 11.286 | 7.243 | 183 |
| L1 | + no commit/hash metadata | 27,746.93 | 36,366.25 | 10.653 | 3.370 | 167 |
| L2 | + eager commit; no deferred finalizer | **30,844.54** | **37,931.47** | **0.000** | **0.825** | **0** |
| L3 | + no host KvStore | 34,081.11 | 47,923.96 | 0.000 | 0.014 | 0 |

L0-L2 are n=3 medians. L3 is one GPU-contaminated context run.

## Incremental attribution

| Increment | Whole | Steady | Missing | Deferred | Reading |
|---|---:|---:|---:|---:|---|
| L1 - L0: remove commit/hash metadata | +2.28% | **+1.98%** | -5.61% | -53.47% | Small steady prize |
| L2 - L1: commit eagerly, remove deferred executor/finalizer | **+11.16%** | **+4.30%** | **-100%** | -75.51% | Combined commit/finalizer signal |
| L2 - L0 cumulative | **+13.70%** | **+6.37%** | **-100%** | -88.60% | Removes laggard failure |
| L3 - L2-r1: remove remaining KvStore path | +10.20% | +26.34% | — | — | GPU-contaminated upper bound |

All nine L0-L2 runs completed 256/256 with canonical request-0 output.
Every L2 run had missing=0 and demotions=0.

## Per-run battery

| Run | Whole | Steady | Missing | Deferred | Demotions | First-full |
|---|---:|---:|---:|---:|---:|---:|
| L0-r1 | 26,636.87 | 32,816.48 | 28.747 | 10.693 | 280 | 191.631 ms |
| L0-r2 | 27,127.80 | 36,668.64 | 4.597 | 4.819 | 183 | 189.924 ms |
| L0-r3 | 28,362.69 | 35,661.09 | 11.286 | 7.243 | 175 | 190.457 ms |
| L1-r1 | 27,332.31 | 36,071.35 | 10.653 | 5.083 | 167 | 190.657 ms |
| L1-r2 | 27,746.93 | 36,627.00 | 14.425 | 3.370 | 288 | 189.253 ms |
| L1-r3 | 28,997.43 | 36,366.25 | 8.433 | 2.224 | 166 | 193.533 ms |
| L2-r1 | 30,926.56 | 37,931.47 | 0.000 | 0.825 | 0 | 185.697 ms |
| L2-r2 | 29,899.09 | 37,663.56 | 0.000 | 1.985 | 0 | 190.560 ms |
| L2-r3 | 30,844.54 | 38,503.90 | 0.000 | 0.344 | 0 | 188.707 ms |

## What each level removes

### L1: commit metadata

`build_commits` is replaced with one empty `PageCommit` per prepared target.
This removes:

- token-slot hash chaining;
- existing-page hash reads;
- full-page hash construction and CAS publication.

It retains real classification, allocation, projection, translation, pending
overlay, copy plan, deferred commit, and GPU launch geometry. Its median steady
prize is only 1.98%.

### L2: deferred finalization

L2 includes L1 and commits the real prepared transaction inside the
preparation critical section. It returns the same projection, physical
translation, translation version, and copy plan, but places no transaction in
the `PendingFire`; completion finalization becomes a no-op.

This removes:

- the `pie-kv-finalize` executor job;
- the later scheduler-tag mutex acquisition and chunk hold;
- prepare/finalize phase separation;
- pending transaction lifetime across GPU execution.

Despite moving commit work earlier and keeping the real GPU plan, L2 eliminates
missing and demotions in 3/3 and raises whole by 11.16% over L1.

### L3: complete host-path bypass

L3 additionally replaces physical translation with collision-free scattered
dummy pages and skips every KvStore operation. Its output and GPU timing are
invalid for attribution; it remains an upper bound only.

## Wave and GPU timing

| N5 median metric | L0 | L1 | L2 |
|---|---:|---:|---:|
| Mean width | 235.43 | 240.25 | **255.17** |
| Mean period | 6.580 ms | 6.728 ms | 6.694 ms |
| Full-wave driver submit | 1.810 ms | 1.757 ms | 1.684 ms |
| Full-wave native in-flight | 10.989 ms | 11.226 ms | 11.722 ms |

L2's gain comes from density, not a shorter wave period. Driver/native timing
shifts by roughly 4%, so this is not a cycle-exact GPU A/B, but unlike L3 the
launch geometry, translation, page IDs, and copy plan are produced by the real
KvStore path.

## Causal reading

The cumulative study refines the earlier lock result:

1. Hash and CAS metadata are not the primary steady bottleneck.
2. Mutex parking replaced by retry is not a useful isolation.
3. The coarse ladder's large effect covers both commit bookkeeping/global
   collection and the deferred executor boundary.
4. The refined ladder attributes nearly all of that effect to expensive commit
   work performed while holding the mutex, not to the handoff itself.

The experiment does **not** show that production should commit before GPU
success. Eager commit cannot roll back failed launches and can expose mappings
before CoW copies execute. It identifies the architectural seam to redesign:
prepare/commit publication must stop blocking successor preparation without
giving up failure atomicity.

## Refined commit ladder

An independent audit identified that the first L2 combined full commit CPU
with executor timing. A second n=3 ladder split them:

| Level | Cumulative change | Whole median | Steady median | Missing | Deferred | Demotions |
|---:|---|---:|---:|---:|---:|---:|
| R0 | Default | 27,557.84 | 33,543.22 | 23.333 | 9.915 | 175 |
| R1 | Hashless metadata | 26,732.24 | 34,061.75 | 19.243 | 5.214 | 267 |
| R2 | + lean deferred commit | **29,761.84** | **37,541.27** | **0.000** | **0.000** | **0** |
| R3 | + eager lean commit | 30,331.84 | 37,757.43 | 0.000 | 1.062 | 0 |

### Refined incremental attribution

| Increment | Whole | Steady | Reading |
|---|---:|---:|---|
| R1 - R0: hashless | -3.00% | +1.55% | Small/no stable prize |
| R2 - R1: remove in-place metadata, chain/CAS, global `collect_backings`; retain async finalizer | **+11.33%** | **+10.22%** | Dominant component |
| R3 - R2: remove lean deferred executor/second lock | +1.92% | **+0.58%** | Small |

R2 keeps asynchronous finalization and the second mutex acquisition. It
publishes only the mapping required by later fires, invalidates the flat
translation cache, retires the pending overlay, and updates pool accounting.
It skips:

- in-place token/page metadata updates;
- chain-state and CAS work;
- the global `collect_backings`/recycle sweep.

R2 produced exact N5 width 256 at the median, missing/deferred/demotions zero
in 3/3, and canonical request-0 output. Its full-wave GPU timings remain close
to R1: period +0.80%, driver submit +2.42%, native in-flight -2.03%.

Once commit is lean, making it eager and deleting the finalizer boundary adds
only 0.58% steady. Therefore N17's scheduler-tag mutex waits were a symptom of
expensive work performed while holding the lock; the executor/mutex handoff
itself is not the main prize.

## Provenance and artifacts

| Item | Value |
|---|---|
| Predictions | `3828329f` |
| Implementation | `5e05fc0b` |
| Repeat predictions | `b3a4e8f4` |
| Diagnostic engine SHA-256 | `4dcb70197741b0314dc3d3ef40f48eb93b5709a955cc7b1501ebb868b2564d14` |
| Machine report | `profiling-artifacts/n19-kv-ablation/final-report.json` |
| Raw runs | `profiling-artifacts/n19-kv-ablation/arms/compact/` |
| Preserved binary | `profiling-artifacts/n19-kv-ablation/binaries/diag/` |
