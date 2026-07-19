# KV/fire redesign M1: incremental liveness

Date: 2026-07-19

## Verdict

**LANDED on an operator-ratified conservative performance bound.**

The implementation result is structurally strong: every M1 N5 wave is exactly
width 256, missing and demotions are zero in 3/3, and the descriptive median
steady signal is +30.62% versus B4. B4 and M1 also match all 256 token hashes
under the corrected batch-width-one bitwise oracle.

The exact performance magnitude remains unaccepted because the preregistered
unchanged M1 rig pair differed by 4.09%. The operator discarded that exact
magnitude and accepted the observed lower bound: the slowest M1 run was still
14.92% faster than the fastest B4 run.

## Implementation

M1 replaces whole-store reachability collection with two counters already
attached to each trie node:

- `exact_anchors`: WorkingSet terminals plus the presence of cache-root and
  snapshot-pin keys at that node;
- `path_anchors`: exact anchors whose structural parent chain includes the
  node.

Removing the final anchor detaches only the newly unreachable path and returns
its backings to the caller. The caller immediately feeds those backings into
the existing epoch recycler. Owner compaction runs only on locally touched
nodes: anchor removal, child removal, selection-run rewrite, and final
swap-location unpin.

There is no orphan queue, background collector, new epoch type, or second
ownership model. CAS insertion remains synchronous by operator ruling; a lazy
intent queue was rejected as unnecessary state.

The full engine library suite passed: 321/321.

## Matrix

Preregistered order:

`B4-r1, M1-r1, M1-r2, B4-r2, B4-r3, M1-r3`

| Run | Whole tok/s | N5 steady | Missing/wave | Deferred/wave | Demotions | N5 mean width |
|---|---:|---:|---:|---:|---:|---:|
| B4-r1 | 24,486.84 | 32,276.85 | 47.302 | 7.395 | 507 | 200.90 |
| B4-r2 | 26,060.60 | 30,812.16 | 56.901 | 5.926 | 442 | 191.32 |
| B4-r3 | 25,270.62 | 29,162.85 | 63.847 | 13.776 | 360 | 177.95 |
| M1-r1 | 31,851.99 | 40,437.09 | 0.000 | 0.000 | 0 | 256.00 |
| M1-r2 | 31,854.04 | 39,817.54 | 0.000 | 0.000 | 0 | 256.00 |
| M1-r3 | 32,707.92 | 40,246.08 | 0.000 | 0.000 | 0 | 256.00 |

Descriptive medians:

- whole: 25,270.62 -> 31,854.04, +26.05%;
- N5 steady: 30,812.16 -> 40,246.08, +30.62%;
- missing: 56.901 -> 0;
- demotions: 442 -> 0;
- full-width share: 48.84% -> 100%.

These values demonstrate that the deleted sweep was on the causal path, but
the void noise gate prevents using their exact magnitude.

## Non-instrumented repeat and landing ruling

| Run | Whole tok/s | Whole-run missing/wave | Demotions |
|---|---:|---:|---:|
| B4-r4 | 25,624.29 | 44.917 | 467 |
| B4-r5 | 26,819.55 | 36.724 | 278 |
| B4-r6 | 26,178.11 | 51.180 | 442 |
| M1-r4 | 30,820.67 | 1.532 | 0 |
| M1-r5 | 32,081.24 | 0.906 | 0 |
| M1-r6 | 32,433.26 | 1.471 | 0 |

- descriptive median whole gain: +22.55%;
- conservative observed lower bound: +14.92%;
- preregistered unchanged M1-r4/r5 difference: 4.09%, so the exact magnitude
  is void;
- operator ruling: land the structural result and conservative lower bound.

The final source, including the three edge-case fixes from deferred review,
completed 256/256 at 32,501.45 tok/s with zero demotions. Its engine SHA is
`ef44c707e425ac7e201ef0a84c27a160ff8f0a0513a7a55840f6617a63c884ee`.

## Output-oracle correction

Each measured response now records SHA-256 over its emitted little-endian u32
token IDs. Hashing occurs after the measured wall, so the oracle does not
perturb scheduling.

The original concurrent comparison produced paired mismatch counts of:

- pair 1: 232;
- pair 2: 231;
- pair 3: 235.

Repeat mismatches against each arm's first run:

- B4: 235 and 227;
- M1: 232 and 219.

This is not an M1-only divergence. With 64 identical prompts and prefix caching
disabled, B4 and M1 each produced the exact same set of four coherent text
branches; the first branch point was generated token 42. With batch width one,
B4 and M1 were identical for 16/16 repeated same-prompt requests.

The operator therefore ratified a split oracle:

- bitwise correctness: all requests at batch width one;
- concurrent performance: completion and scheduler shape, without bitwise
  identity across different dynamic batch histories.

The full serial oracle ran all 256 unique measured prompts:

| Arm | Completed | Failed | Wall |
|---|---:|---:|---:|
| B4 | 256 | 0 | 64.725s |
| M1 | 256 | 0 | 64.680s |

**Hash mismatches: 0/256.**

The differing concurrent outputs are not gibberish. All inspected variants are
grammatical Qwen reasoning streams about the requested robot story. Dynamic
batch shape changes BF16/FP accumulation enough to flip a near-tie greedy
argmax, then normal autoregressive amplification produces a different coherent
continuation. Forcing concurrent bitwise identity would require fixed
batch/lane padding or deterministic GPU kernel rules, adding complexity and a
performance cost contrary to the simplicity-first ruling.

The old request-0 text oracle also had a harness bug: `pie_bench.py` retained
warmup request 0 and labeled it as the measured first request. The harness now
captures request index `warmup`, so future matrices will report the actual
first measured request.

## Artifacts

| Item | Value |
|---|---|
| Predictions | `0c969379` |
| B4 engine | `a79274588353cbb991ad1e9e372941d078a268081f7154790dff05eed4267afd` |
| M1 engine | `245aee2df32ef4eb4e8f2c32bf0ea87e2e71f2ea6d832fde38a517868d2bcfd9` |
| Machine report | `profiling-artifacts/kv-redesign-m1/final-report.json` |
| Oracle ruling | `profiling-artifacts/kv-redesign-m1/oracle-ruling.json` |
| Analyzer | `benches/analyze_kv_redesign_m1.py` |
| Raw runs | `profiling-artifacts/kv-redesign-m1/arms/` |
