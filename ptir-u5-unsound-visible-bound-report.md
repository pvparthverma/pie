# U5 unsound visible-bound performance experiment

Date: 2026-07-19

## Scope

Operator-authorized, intentionally unsound experiment. The locked
`KvStore::visible_token_len` read was replaced by a per-working-set exact
`AtomicU64` publication without fixing the known same-WS ordering races.
Results are performance evidence only and do not ratify this code for
production.

## Verdicts

| Prediction | Per-run values | Medians / comparison | Verdict |
|---|---|---|---|
| P1 whole | A: 28,862.58 / 28,837.56 / 28,513.40; U5: 27,515.12 / 26,751.90 / 27,513.51 tok/s | A 28,837.56; U5 27,513.51 (**-4.59%**) | **FAIL** |
| P2 N5 steady | A: 40,145.40 / 39,760.77 / 41,051.97; U5: 36,684.17 / 32,992.89 / 35,626.17 tok/s | A 40,145.40; U5 35,626.17 (**-11.26%**) | **FAIL** |
| P3 first-full | 191.161 / 192.478 / 204.107 ms | <=220 ms in 3/3 | **PASS** |
| P4 battery | Missing A 0.141 vs U5 14.875; deferred A 1.292 vs U5 5.403 | Both limits exceeded | **FAIL** |

Removing the last known fleet-global mutex on submit does **not** recover
baseline whole or steady throughput. The serial-lock convoy account therefore
does not explain the residual regression.

## Battery

| Run | Whole tok/s | N5 steady tok/s | Missing/wave | Deferred/wave | Demotions | First-full ms |
|---|---:|---:|---:|---:|---:|---:|
| A-r1 | 28,862.58 | 40,145.40 | 1.500 | 1.292 | 457 | 288.616 |
| A-r2 | 28,837.56 | 39,760.77 | 0.141 | 1.324 | 404 | 260.292 |
| A-r3 | 28,513.40 | 41,051.97 | 0.000 | 0.986 | 188 | 349.836 |
| **A median** | **28,837.56** | **40,145.40** | **0.141** | **1.292** | **404** | **288.616** |
| U5-r1 | 27,515.12 | 36,684.17 | 6.286 | 0.071 | 73 | 191.161 |
| U5-r2 | 26,751.90 | 32,992.89 | 15.600 | 9.471 | 64 | 192.478 |
| U5-r3 | 27,513.51 | 35,626.17 | 14.875 | 5.403 | 100 | 204.107 |
| **U5 median** | **27,513.51** | **35,626.17** | **14.875** | **5.403** | **73** | **192.478** |

All runs completed 256/256 with zero rollback firings and output prefix
`66fdcecbbed100f1`.

## Historical B4 context

Against the earlier, non-interleaved C4 medians, U5 is +0.61% whole and +3.32%
steady. This comparison is contextual only; the valid same-run A comparison
still fails P1 and P2.

## Prototype mechanics

- `WorkingSetEntry` and `KvWorkingSet` share one exact visible-bound cell.
- `track_pending_write`, overlay retirement/abort, discard, cached adoption,
  and release publish with Release stores.
- fork/slice allocate independent cells initialized when their handles are
  created.
- submit uses an Acquire load; debug builds also read the locked value and
  assert equality.
- Exact decrease test covers append -> discard `16 -> 0` -> append.

Known unsoundness remains unchanged: no total ordering for same-WS
discard/fork/slice, detached offload, preemption, multi-pass preparation, or
the non-rewinding submitted cursor.

## Provenance and artifacts

| Item | Value |
|---|---|
| Predictions commit | `3a0106fd` |
| Prototype commit | `0e2cc129` |
| Baseline engine SHA-256 | `8db6b8ebbf566369626374665c6b87f46eba770a0768b582c152ee3aeac31ae3` |
| U5 engine SHA-256 | `32316e186bf466e834a260d722039aa8a6bdb7e90683cfc5015fda124fa72e2e` |
| Guest3 WASM SHA-256 | `f5a7f4f6ee657eb7c7df2e26d3a2c4eae5a6c6a9feebd630684dee2fc4231732` |
| Machine report | `profiling-artifacts/u5-unsound-visible-bound/final-report.json` |
| Matrix | `profiling-artifacts/u5-unsound-visible-bound/arms/compact/` |
| Smoke | `profiling-artifacts/u5-unsound-visible-bound/smoke/` |
