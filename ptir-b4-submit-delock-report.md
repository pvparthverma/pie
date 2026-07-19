# B4 de-lock per-token submit path

Date: 2026-07-18

## Verdicts

| Prediction | Per-run values | Medians / comparison | Verdict |
|---|---|---|---|
| P1 whole | A: 27,979.81 / 29,057.28 / 28,595.23; C4: 27,347.92 / 26,583.46 / 27,599.49 tok/s | A 28,595.23; C4 27,347.92 (**-4.36%**) | **FAIL** |
| P2 N5 steady | A: 38,834.29 / 41,438.20 / 40,041.87; C4: 32,899.63 / 34,482.72 / 35,107.90 tok/s | A 40,041.87; C4 34,482.72 (**-13.88%**) | **FAIL** |
| P3 first-full | C4: 191.255 / 191.309 / 191.633 ms | 191.309 ms; <=220 ms in 3/3 | **PASS** |
| P4 battery | Missing A: 9.093 / 2.149 / 2.904; C4: 21.535 / 14.486 / 16.889. Deferred A: 4.347 / 1.257 / 1.671; C4: 12.254 / 5.208 / 7.486 | Missing 16.889 > 3.404; deferred 7.486 > 3.671 | **FAIL** |
| P5 context | C4 median 27,347.92 tok/s | -17.54% vs 33,164; -17.81% vs 33,273 | Context only |

P1 and P2 trigger the preregistered stop rule. No tuning or follow-on lock
change was made after the diagnostic.

## Battery

| Run | Whole tok/s | N5 steady tok/s | Missing/wave | Deferred/wave | Depth-capped/wave | Demotions | First-full ms |
|---|---:|---:|---:|---:|---:|---:|---:|
| A-r1 | 27,979.81 | 38,834.29 | 9.093 | 4.347 | 0.000 | 402 | 287.276 |
| A-r2 | 29,057.28 | 41,438.20 | 2.149 | 1.257 | 0.000 | 491 | 277.472 |
| A-r3 | 28,595.23 | 40,041.87 | 2.904 | 1.671 | 0.000 | 348 | 297.487 |
| **A median** | **28,595.23** | **40,041.87** | **2.904** | **1.671** | **0.000** | **402** | **287.276** |
| C4-r1 | 27,347.92 | 32,899.63 | 21.535 | 12.254 | 0.000 | 143 | 191.255 |
| C4-r2 | 26,583.46 | 34,482.72 | 14.486 | 5.208 | 0.000 | 326 | 191.309 |
| C4-r3 | 27,599.49 | 35,107.90 | 16.889 | 7.486 | 0.000 | 156 | 191.633 |
| **C4 median** | **27,347.92** | **34,482.72** | **16.889** | **7.486** | **0.000** | **156** | **191.309** |

All six matrix runs completed 256/256, produced the expected output prefix,
and had zero scheduler cancellation rollbacks.

## Submit-path lock audit

| Lock/state | Scope | Holder profile | Verdict |
|---|---|---|---|
| `ContentionOrchestrator.inner` via `contended`, `should_park`, `on_blocks_freed` | Global | Every submit/finalize before B4 | **Removed from idle hot path** using atomic waiter/restore/park counts (`reclaim.rs:410-418,666-668,756-760,786-789`) |
| Scheduler handle registry `RwLock` | Global | Every submit before B4; install/clear at driver lifetime boundaries | **Removed from production submit**; bind stores `SchedulerHandle` in `ForwardPass` (`instance.rs:148-150`) |
| `SchedulerControl` send gate | Per driver, fleet-global | Every submit/control producer | **Removed**; SeqCst active-sender shutdown barrier (`worker.rs:1571-1621`) |
| Compact timing claimed `HashSet` | Global | Every compact-ledger submit before B4 | **Removed from production submit**; two-phase process-local claim (`ctx.rs:279-290`, `fire.rs:581,1196`) |
| Offload `SETTINGS` `RwLock` | Global | Every `try_encode`, although disabled here | **Removed when disabled** by atomic enable checks |
| `RsStore` mutex | Per model/driver, fleet-global | Previously taken with zero RS rows | **Removed for Qwen3** by empty-RS early return (`fire.rs:330`) |
| `KvStore` mutex for `visible_token_len` | Per model/driver, fleet-global | Every submitter | **REMAINS** at `fire.rs:729-733`; embedded diagnostic identifies this as the next convoy. Stop rule forbids changing it in B4. |
| Store registry `RwLock` | Per model registry, global | Read on submit/finalize; writes only at driver lifecycle boundaries in this local shape | Retained: concurrent readers do not convoy without a writer; caching was rejected because unregister/re-register can invalidate snapshots |
| `ChannelCell`, `PendingFireQueue`, `PipelineFailure`, residency, WS cursor | Per channel/pipeline/process/working set | One logical ownership domain | Retained: cannot fleet-convoy |
| `Service` singleton/keyed registries | Global | Program/linker/inbox/process control | Not traversed by the per-token submit path; the work-order assumption was false |
| WakerTable slots/free list | Global | Completion publication and wait-slot lifecycle | Outside the defined post-wake submit interval |
| Crossbeam receiver wake | Per scheduler queue | Only when the receiver is parked | Conditional; inactive while the scheduler run loop polls |

Grep proof: `contended()` is one Acquire load; `should_park()` and
`on_blocks_freed()` return from atomics when idle; production submits use
`*_on(&ForwardPass.scheduler, ...)`; no `SchedulerControl.gate` remains.

## Embedded deep diagnostic

The frame-pointer run produced 28,535.68 tok/s versus the C4 matrix median
27,347.92 (**+4.34%, void**). Its stack magnitudes are therefore void, but the
dominant identity is reported as required.

| Window | Other-block time | Dominant stack time/share | Coverage | Remainder |
|---|---:|---:|---:|---:|
| N5 | 1,761.789 ms | 1,754.161 ms / **99.567%** | 99.567% | 0.433% across smaller stacks |
| Burst formation (`missing >= 32`) | 304.534 ms | 304.350 ms / **99.939%** | 99.939% | 0.061% across smaller stacks |

Captured stack:

```text
user:
  syscall
  std::Mutex<HashMap<(ProgramName,u64), InstancePre<ProcessCtx>>>::lock
  pipeline::fire::submit_pass::<ProcessCtx>
  HostForwardPass::submit host binding
  Wasmtime BlockingContext / host-call fiber
kernel:
  finish_task_switch.isra.0
  schedule
  futex_do_wait
  __futex_wait
  futex_wait
  do_futex
  __x64_sys_futex
  x64_sys_call
  do_syscall_64
  entry_SYSCALL_64_after_hwframe
```

The typed mutex label is a linker identical-code-folding alias: the prelink
cache is not called by `submit_pass`. The caller and source audit leave one
fleet-global `std::Mutex` on that path, `stores.kv` around
`visible_token_len` (`fire.rs:729-733`). Per-channel/pipeline/process mutexes
cannot produce a 256-lane futex convoy.

Matched wave series and full captured frames:

- `profiling-artifacts/b4-submit-delock/derived/C4-deep.n5-waves.csv`
- `profiling-artifacts/b4-submit-delock/derived/C4-deep.timeline-overlay.csv`
- `profiling-artifacts/b4-submit-delock/derived/C4-deep-n5-other-stacks.csv`
- `profiling-artifacts/b4-submit-delock/derived/C4-deep-burst-other-stacks.csv`

## Gates and provenance

| Item | Value |
|---|---|
| Predictions commit | `0e68a4a7` |
| B4 implementation commits | `ae3292d6`, `5bc4500b` |
| Baseline engine SHA-256 | `8db6b8ebbf566369626374665c6b87f46eba770a0768b582c152ee3aeac31ae3` |
| C4 engine SHA-256 | `a79274588353cbb991ad1e9e372941d078a268081f7154790dff05eed4267afd` |
| C4 frame-pointer engine SHA-256 | `e429a766578daee5669ec07ccd5190a40821f8b42751196151d863a37a709eeb` |
| Guest3 WASM SHA-256 | `f5a7f4f6ee657eb7c7df2e26d3a2c4eae5a6c6a9feebd630684dee2fc4231732` |
| Bit identity | `66fdcecbbed100f1` — **accepted** |
| Small smoke | 8/8, missing 0, demotions 0, rollback 0 |
| Deep sampler gate | +4.34% — **void** |

The small smoke retained the pre-existing channel-attachment teardown warning
(306 occurrences); no B4 teardown change was made.

## Artifacts

- Machine report: `profiling-artifacts/b4-submit-delock/final-report.json`
- Predictions: `profiling-artifacts/b4-submit-delock/predictions.json`
- Compact matrix: `profiling-artifacts/b4-submit-delock/arms/compact/`
- Deep sampler: `profiling-artifacts/b4-submit-delock/arms/sampler/`
- Derived stacks and waves: `profiling-artifacts/b4-submit-delock/derived/`
- Smoke and bit identity: `profiling-artifacts/b4-submit-delock/smoke/`
- Preserved binaries: `profiling-artifacts/b4-submit-delock/binaries/`
