# B3-post other-block stack attribution

Date: 2026-07-18

## Verdict

**H6 UNSUPPORTED.** In the accepted deep C capture, finalize-path waits account
for **0.00375%** of burst-window other-block worker-time, far below the
preregistered 60% threshold. The dominant wait is the global
`store::reclaim::ContentionOrchestrator.inner` mutex:

```text
syscall
Mutex<pie_engine::store::reclaim::Inner>::lock
pie_engine::pipeline::fire::submit_pass::<ProcessCtx>
HostForwardPass::submit host binding
Wasmtime BlockingContext / host-call fiber
```

It contributes **99.955%** of C burst-window other-block time and **99.641%**
of C N5 other-block time. The matching synchronous seam is
`HostForwardPass::submit -> preemption::contention_gate -> contended()`, whose
`contended()` query locks `ContentionOrchestrator.inner`
(`forward.rs:768-775`, `preemption.rs:241-250`, `reclaim.rs:410-412,641-645`).

## C: stored shallow capture

The original optimized C capture has enough duration coverage but not enough
call depth: linker identical-code folding labels the common `std::Mutex::lock`
body as `Mutex<std::sync::mpmc::zero::Inner>::lock`, even though that address is
shared by many mutex instantiations.

| Window | Other-block time | Stack | Share | Covered | Remainder |
|---|---:|---|---:|---:|---:|
| N5 | 1,800.179 ms | C1 | **99.612%** | 99.612% | 0.388% across 57 stacks |
| Burst formation | 368.529 ms | C1 | **99.946%** | 99.946% | 0.054% across 26 stacks |

**C1, as captured**

```text
user:
  syscall
  _RNvMs5_...Mutex<...mpmc::zero::Inner>::lock...pie_engine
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

The complete raw and demangled C1 frames are in
`derived/C-{n5,burst}-other-block-stacks.csv`.

## C: accepted deep-stack resolution

The one permitted frame-pointer C run produced 27,058.77 tok/s versus the C
matrix median 27,177.73 (**-0.44%, accepted**) and retained output prefix
`66fdcecbbed100f1`.

| Window | Other-block time | Reclaim-inner mutex | Finalize path | Other remainder |
|---|---:|---:|---:|---:|
| N5 | 2,041.386 ms | 2,034.060 ms (**99.641%**) | 0.566 ms (**0.0277%**) | 6.761 ms |
| Burst formation | 1,065.644 ms | 1,065.168 ms (**99.955%**) | 0.040 ms (**0.00375%**) | 0.436 ms |

The dominant resolved stack alone covers more than 99% in both windows. Full
user and kernel frames, including every smaller finalize-path stack, are in:

- `derived/C-deep-n5-resolved-other-stacks.csv`
- `derived/C-deep-burst-resolved-other-stacks.csv`
- `derived/C-deep-n5-finalize-path-stacks.csv`
- `derived/C-deep-burst-finalize-path-stacks.csv`

## B: stored capture

The earlier report's `0.000` was a 5 ms bucket-center artifact. Exact interval
overlap finds **5.253 ms** of N5 other-block time (0.011 mean workers over the
460 ms N5 window) and **0.0569 ms** in burst formation windows. It remains
negligible, but is not literally zero.

### B N5 stacks

These 20 distinct stacks cover **90.275%**; the remaining **9.725%** is spread
across 42 smaller stacks. `futex` denotes the full common kernel chain
`finish_task_switch -> schedule -> futex_do_wait -> __futex_wait ->
futex_wait -> do_futex -> __x64_sys_futex -> x64_sys_call -> do_syscall_64 ->
entry_SYSCALL_64_after_hwframe`. Full captured frames are in the CSV artifact.

| ID | Leading captured user frame | Kernel | ms | Share |
|---|---|---|---:|---:|
| BN1 | `SchedulerHandle::send` | futex | 1.7037 | 32.43% |
| BN2 | `Wasmtime BlockingContext::with` | futex | 0.3759 | 7.16% |
| BN3 | `Arc<WorkItemCompletionState>::drop_slow` | futex | 0.3662 | 6.97% |
| BN4 | `__memset_avx2_unaligned_erms` | reschedule IPI | 0.3638 | 6.93% |
| BN5 | `Vec<pie_ptir::interp::Value>::drop` | futex | 0.2749 | 5.23% |
| BN6 | `StoreContextMut::wrap_call` | futex | 0.2548 | 4.85% |
| BN7 | `StaticHostFn::lower_result_and_exit_call` | futex | 0.2371 | 4.51% |
| BN8 | `Instance::first_poll` | futex | 0.1394 | 2.65% |
| BN9 | `drop_glue<ReqGeometry>` | futex | 0.1353 | 2.58% |
| BN10 | `__memset_avx2_unaligned_erms` | reschedule IPI | 0.1071 | 2.04% |
| BN11 | `Vec<Result<Value, EvalBlocker>>::drop` | futex | 0.0919 | 1.75% |
| BN12 | `FuturesUnordered::release_task` | futex | 0.0895 | 1.70% |
| BN13 | `wasmtime_internal_fiber::Suspend::execute` | futex | 0.0869 | 1.65% |
| BN14 | `concurrent::abort::JoinHandleFuture::drop` | futex | 0.0840 | 1.60% |
| BN15 | `Op::operands` | futex | 0.0780 | 1.48% |
| BN16 | `submit_pass::<ProcessCtx>` | futex | 0.0756 | 1.44% |
| BN17 | `ResourceTables::validate_scope_exit` | futex | 0.0751 | 1.43% |
| BN18 | `pareval::fold_stage` | futex | 0.0734 | 1.40% |
| BN19 | `concurrent::check_ambient_store` | reschedule IPI | 0.0660 | 1.26% |
| BN20 | `Process::run` closure | futex | 0.0631 | 1.20% |

### B burst-formation stacks

These nine stacks cover **92.010%**; the remaining **7.990%** is 0.00455 ms
across four smaller stacks.

| ID | Leading captured user frame | Kernel | ms | Share |
|---|---|---|---:|---:|
| BB1 | `SchedulerHandle::send` | futex | 0.0217 | 38.07% |
| BB2 | `finalize_op::<ProcessCtx>` | futex | 0.0104 | 18.21% |
| BB3 | `Wasmtime BlockingContext::with` | futex | 0.0086 | 15.11% |
| BB4 | `pareval::fold_stage` closure | futex | 0.0036 | 6.24% |
| BB5 | `Op::operands` | futex | 0.0018 | 3.15% |
| BB6 | `finalize_op::<ProcessCtx>` + unknown | futex | 0.0017 | 2.97% |
| BB7 | `pareval::fold_stage` | futex | 0.0016 | 2.80% |
| BB8 | `ResourceTables::validate_scope_exit` | futex | 0.0016 | 2.77% |
| BB9 | `Vec<pie_ptir::interp::Value>::drop` | futex | 0.0015 | 2.67% |

Full B frames are in:

- `derived/B-n5-other-block-stacks.csv`
- `derived/B-burst-other-block-stacks.csv`

## Executor-thread cross-check

Unavailable from these captures. The BCC sampler explicitly retained only the
16 `tokio-rt-worker` TIDs; every stored row in B, C, and deep C has that thread
name. The `pie-kv-finalize` executor thread is absent, so its N5 on-CPU,
receive-park, and lock-hold split cannot be derived from these artifacts.

## Artifacts

- Machine report:
  `profiling-artifacts/b3-post-other-block/final-report.json`
- Analysis:
  `benches/analyze_b3_post.py`
- Existing B/C raw captures:
  `profiling-artifacts/b3-settle-deblock/arms/sampler/`
- Existing B/C overlays:
  `profiling-artifacts/b3-settle-deblock/derived/`
- Accepted deep C raw capture:
  `profiling-artifacts/b3-post-other-block/deep-capture/`
- Full stack tables:
  `profiling-artifacts/b3-post-other-block/derived/`
- Deep engine SHA-256:
  `aaf918f97cd76133bb4c890fd2f00fef4206a063d7fc516b2682f95891e6cc71`
