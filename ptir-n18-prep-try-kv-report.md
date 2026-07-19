# N18 nonblocking preparation KV diagnostic

Date: 2026-07-19

## Verdict

**The nonblocking Retry strategy is REFUTED; mutex overhead is INCONCLUSIVE.**
Replacing every blocking KV acquisition inside dispatch preparation with
`try_lock` + immediate Retry raised N5 steady by only **2.17%**, below the
preregistered 3% floor. Missing fell only **4.59%**.

The preparation worker never waited or slept on a contended KV mutex in the
diagnostic arm.

## Completed pair

| Arm | Whole tok/s | N5 steady | Missing/wave | Deferred/wave | Demotions | First-full | Output SHA |
|---|---:|---:|---:|---:|---:|---:|---|
| Default | 27,568.43 | 33,913.68 | 19.930 | 8.732 | 175 | 190.855 ms | `66fdcecbbed100f1` |
| Try-KV | 27,675.33 | 34,649.06 | 19.014 | 4.113 | 357 | 190.176 ms | `66fdcecbbed100f1` |

Try-KV versus default:

- Whole: **+0.39%**
- N5 steady: **+2.17%**
- Missing: **-4.59%**
- Deferred: **-52.90%**

The wait-free path substantially changes queue classification but does not
restore dense waves. It replaces mutex waiting with retry/requeue work, so the
delta is not an isolated mutex-overhead measurement.

## Retry-limit rerun

The initial try-KV arm completed 254/256. Both failures were:

```text
dispatch preparation exceeded retry limit: diagnostic: KV store busy
```

It otherwise produced 28,466.01 whole tok/s and the canonical request-0
output. The mechanical rerun raised `PIE_FIRE_RETRY_MAX` from 1,024 to
1,000,000; it retained immediate, sleep-free Retry behavior and completed
256/256.

## Interpretation

N17 correctly identified the contents of individual long preparation
intervals: they are KV waits. N18 shows only that **immediate retry is not an
effective replacement for parking the preparation worker**.

Removing the wait:

- eliminates worker captivity;
- cuts deferred work in half;
- but leaves missing essentially unchanged;
- doubles demotions from 175 to 357.

The delay migrates into retry/order/quorum churn instead of disappearing.
Because that new work is substantial—the first run even exceeded the default
1,024 retry limit—the +2.17% net delta can understate or otherwise distort the
original mutex cost.

This diagnostic still acquires the mutex when it is free. It refutes blocking
wait/worker captivity, not the semantic serialization of KV mutation itself.

## Actual lockless UB arm

Under the operator override, a second binary used nightly
`Mutex::data_ptr()` and called every preparation KV operation through a raw
mutable pointer without locking. This introduced real concurrent `KvStore`
mutation.

| Item | Result |
|---|---|
| Same-binary default | 27,382.71 whole; 32,713.77 steady; 256/256 |
| Lockless arm | **SIGSEGV, exit 139** |
| Measured window | Started, never ended |
| Committed fire records before crash | 212 |
| Throughput result | **None** |

The actual no-lock experiment is therefore not evidence for or against the
mutex bottleneck: memory corruption terminated the process before a complete
measurement. It confirms why removing mutual exclusion is not an
interpretable ablation.

## Dummy-KV upper bound

A final host-safe diagnostic bypassed `KvStore` completely:

- every logical KV page translated to physical page ID 0;
- no allocation, metadata projection, copy plan, or transaction;
- finalization was a no-op.

| Arm | Whole tok/s median | N5 steady median | Missing/wave | Deferred/wave |
|---|---:|---:|---:|---:|
| Same-binary default | 27,100.08 | 36,682.86 | 2.214 | 0.329 |
| Dummy KV | **37,364.44** | **59,002.28** | 0.000 | 0.000 |

Dummy KV improves whole by **37.88%** and steady by **60.84%**. All three runs
completed 256/256, but each produced a different noncanonical output SHA.

This is an upper bound on the **entire host KV path**, not mutex overhead:

- mutex wait and acquisition are removed;
- page-table work, allocation, hashing, transaction construction, and
  finalization are removed;
- all requests alias physical page 0, drastically improving GPU cache locality
  while destroying model semantics.

Consequently the experiments measure two different, confounded quantities:

| Quantity | Best measured estimate |
|---|---:|
| Replace blocking wait with immediate retry/requeue | **+2.17% steady net** |
| Complete host KV path plus page-0 GPU aliasing | **+60.84% steady upper bound** |

Neither value is the mutex's true end-to-end prize. The first includes retry
churn; the second is dominated by work deletion and altered GPU memory
behavior.

## Collision-free scattered-page check

To remove page-0 aliasing, a follow-up mapped each process to 20 logical pages
and applied a collision-free affine permutation across 10,403 physical pages.
Translation lengths and last-page lengths were unchanged.

| Arm | Whole tok/s | N5 steady | Missing/wave | Deferred/wave |
|---|---:|---:|---:|---:|
| Same-binary default | 28,113.63 | 37,863.91 | 2.543 | 1.271 |
| Scattered dummy KV | 32,639.65 | 46,537.00 | 0.000 | 0.000 |

The scattered arm still improves whole by **16.10%** and steady by **22.91%**.
However, the GPU-side timing is not matched:

| Full-width wave metric | Default mean | Scattered mean | Delta |
|---|---:|---:|---:|
| Driver submit | 1.915 ms | 1.694 ms | **-11.54%** |
| Native in-flight | 11.284 ms | 8.863 ms | **-21.46%** |

Thus equal page counts and scattered IDs are insufficient. The dummy path also
removes translation-version updates and page-copy plans and supplies invalid
KV contents; these differences materially change the GPU-visible launch.
The +22.91% result still cannot be assigned to the mutex.

No isolated mutex-overhead estimate was produced in this round. The try-lock
arm's **+2.17% steady** is the net result of eliminating parking while adding
unbounded retry/requeue churn.

## Scattered dummy at c0/512

The preserved scattered binary also ran 512 measured inferlets
(`max_forward_requests=512`, guest depth 3):

| Metric | c0/512 |
|---|---:|
| Completion | 512/512 |
| Whole | 29,770.60 tok/s |
| N5 steady | **49,367.06 tok/s** |
| Missing/wave | **0.000** |
| Deferred/wave | 0.588 |
| Demotions | 0 |
| First-full | 375.165 ms |
| Mean / median width | 511.41 / 512 |
| Missing>=32 bursts | 0 |
| Mean wave period | 10.431 ms |

Versus scattered c0/256, steady rises **6.08%**, while whole falls **8.79%**
because first-full nearly doubles. The 512-lane arm remains laggard-free; its
period grows by 89.96% while tokens per wave double.

## Wrapped scattered dummy at c0/1024

The 10,403-page pool cannot provide disjoint 11-page contexts to 1,026
processes, so the mapping was allowed to wrap and collide.

| Metric | c0/1024 |
|---|---:|
| Completion | 1024/1024 |
| Whole | 20,291.41 tok/s |
| N5 steady | 33,661.37 tok/s |
| Missing/wave | **0.000** |
| Deferred/wave | **500.959** |
| Demotions | **0** |
| First-full | 1,288.795 ms |
| Mean / median width | 508.62 / **512** |
| Exact width 1024 waves | **0** |
| Mean wave period | 12.947 ms |

This arm is laggard-free but structurally partitioned at about 512 lanes.
Across 171 N5 waves, missing is always zero while 170 waves carry deferred
work (169 have at least 32 deferred; max 512). The second half of the fleet is
scheduled for the following wave rather than classified late.

Versus scattered c0/512, c0/1024 steady falls **31.82%** and whole falls
**31.84%**. Increasing admitted inferlets beyond the effective 512-wide
capacity therefore adds queueing/ramp cost without increasing wave width.

## Provenance and artifacts

| Item | Value |
|---|---|
| Predictions | `3608e5ff` |
| Diagnostic implementation | `08a1c6e8` |
| Retry override | `f6c71e2f` |
| UB override | `94a33e02` |
| UB implementation | `77658a80` |
| Dummy override | `2b702d2e` |
| Dummy implementation | `5d28be4f` |
| Dummy repeat | `f1874f73` |
| Scattered override | `a9008ba3` |
| Scattered implementation | `d9da745e` |
| Diagnostic engine SHA-256 | `166429d06ae234b77c74749b0bfbc01822dd4a179039c9356bc08f2b816bb39a` |
| Machine report | `profiling-artifacts/n18-prep-try-kv/final-report.json` |
| Raw runs | `profiling-artifacts/n18-prep-try-kv/arms/compact/` |
| Preserved binary | `profiling-artifacts/n18-prep-try-kv/binaries/diag/` |
