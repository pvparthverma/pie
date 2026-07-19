# Reviewed-final ramp root-cause profile

Date: 2026-07-19

## Verdict

**Ramp is a fleet-assembly and prefill-composition problem. It is not KV
preparation, instantiation, missing lanes, or demotion.**

The shared-clock instrumentation pair changed whole throughput by +2.01%, so
the magnitude is conditional but the structural result is consistent across
3/3 runs. The per-lane state ledger reconciles the client occupancy deficit
with effectively zero residual.

| Metric | Median |
|---|---:|
| Client sustained-full point | 147.99ms |
| Ramp deficit | 29.897 lane-seconds |
| Ledger residual | <0.001% |
| Ramp missing | 0 |
| Ramp demotions | 0 |

## Conserved state attribution

| State | Lane-seconds | Ramp share | Per-lane p50 |
|---|---:|---:|---:|
| First ready -> first wave dispatch | **19.485** | **64.93%** | 76.22ms |
| Prefill bind start -> finish | **5.524** | **18.48%** | 21.35ms |
| First wave dispatch -> client first token | **2.697** | **9.02%** | 10.91ms |
| Client send -> process received | 0.679 | 2.22% | 2.50ms |
| Instantiation | 0.525 | 1.76% | 1.53ms |
| Campaign start -> client send | 0.460 | 1.50% | 1.80ms |
| Task start -> prewarm admission | 0.277 | 0.86% | <0.01ms |
| All other states | 0.251 | 0.84% | — |

The top three states explain 92.4% of the ramp deficit.

## Root cause 1: serial bind-control fleet assembly

Every measured process binds a prefill and decode pass:

- 512 `register_channels_bind` controls before full width;
- actual driver-lane service p50 153.5us, p95 213us;
- cumulative serialized control occupancy: **82.69ms**.

The high per-lane `driver_bind_us` is mostly queueing behind that serial control
train, not per-bind compute:

| Pass | Bind p50 | Bind p95 | Cohort completion span |
|---|---:|---:|---:|
| Prefill | 21.35ms | 39.27ms | 54.90ms |
| Decode | 34.96ms | 40.73ms | 81.17ms |

All other bind substages are tiny: compile 1--2us, validation 5--7us, channel
registration 1--2us, finalize 2--3us.

The earlier M4 experiment removed the worker round-trip between controls but
did not improve first-full. This profile explains why: the remaining cost is
the actual serialized driver bind service and its queue.

## Root cause 2: resolved-row composition capacity

Once processes are submitted, their first fires are not missing. They are
deliberately deferred across capacity-limited prefill waves:

- 12 ramp waves;
- median batch 35.5, maximum 256;
- 2,190 cumulative deferred pipeline decisions;
- zero missing.

The CUDA memory plan for this run is `N=2048, R=512`:

- `N=2048`: maximum forward tokens;
- `R=512`: maximum resolved forward requests/rows.

The scheduler's wave token budget is also 2048, so the forward-token cap is not
binding. Instead, SDK `attn_working_set` lowers each prompt token into its own
single-token lane. A 34-token prompt therefore consumes about 34 of the 512
resolved rows. The first ten fleet waves consequently carry 494--511 tokens
and hit the **R=512 row cap** first.

That row cap splits the 256 prefills into multiple waves. Early-ready lanes
consequently wait a median 76.22ms for their first dispatch.

This is the dominant 64.9% ledger line.

## Eliminated suspects

| Suspect | Measurement |
|---|---:|
| Inline prefill KV prepare | p50 7us, p95 12us |
| Inline decode KV prepare | p50 1us, p95 3us |
| Instantiation | p50 1.53ms; 1.76% of ramp deficit |
| Admission after guest main | p50 0.067ms |
| Submit -> scheduler enqueue | p50 0.002ms |
| Missing / demotion | zero |

KV preparation is effectively gone from the ramp account.

## Remaining targets

1. **Prefill composition:** raise `max_forward_requests` above 512 or avoid the
   one-token-per-row prefill lowering so 256 prefills need fewer waves.
2. **Bind fleet assembly:** reduce the 512 serialized driver binds, which
   requires a real driver-side batch/reuse design; removing scheduler
   round-trips alone is already refuted.
3. Dispatch-to-token is the next smaller fixed cost at 9.0%.

Both leading fixes add machinery. Under the simplicity rule, the simplest
intentional tradeoff is to attack the resolved-row inflation first; a batched
bind ABI should not be introduced silently.

Machine report:
`profiling-artifacts/kv-redesign-ramp-profile/final-report.json`.
