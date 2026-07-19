# Native contiguous prefill

Date: 2026-07-19

## Verdict

**The accidental parallel-decode prefill lowering is fixed.**

Ordinary seeded `attn_working_set` now preserves the guest's `[0,N]`
`EmbedIndptr` as one causal sequence. Device/loop-carried tokens and
author-owned cursor forms used for speculative rewind/skip retain
one-token-per-lane geometry.

The measured batch now counts eight concurrent inferlets as eight forward
requests, rather than the sum of their prompt tokens.

## Results

| Metric | Before | Native prefill |
|---|---:|---:|
| Whole median | 33,618.92 | **35,101.84 tok/s** |
| Whole gain | — | **+4.41%** |
| Profile first-full | 146.37ms | **139.79ms** |
| Profile steady | 41,114.41 | 40,988.79 tok/s |
| N5 missing | 0 | 0 |
| Demotions | 0 | 0 |

All 256 serial requests completed. 234 token hashes changed because the model
now uses the prefill attention kernel instead of the decode kernel; inspected
output remains coherent.

Final guest:
`4e0785f8e0869ac163c905ab066e680e113349a7776e74ce00875eb965e7e311`.

## Chunk ownership

Current vLLM V1 assigns chunk size in the CPU scheduler on every step. It
starts with one aggregate token budget, schedules running requests first, then
uses the remainder for waiting prefills:

```text
chunk = min(prompt_remaining,
            remaining_step_budget,
            max_model_len_headroom,
            optional_prefill_quantum)
```

Source:

- [`Scheduler.schedule`, running requests](https://github.com/vllm-project/vllm/blob/ace9fda495bc9a132584e054cc909d504164141f/vllm/v1/core/sched/scheduler.py#L497-L513)
- [`Scheduler.schedule`, waiting requests](https://github.com/vllm-project/vllm/blob/ace9fda495bc9a132584e054cc909d504164141f/vllm/v1/core/sched/scheduler.py#L830-L870)
- [`max_num_batched_tokens`](https://github.com/vllm-project/vllm/blob/ace9fda495bc9a132584e054cc909d504164141f/vllm/config/scheduler.py#L48-L60)

Pie should follow the same ownership: the scheduler knows active decode debt,
the remaining `N=2048` step budget, and context headroom. The inferlet should
provide remaining prompt work, not hard-code a globally blind chunk size.

## Current Pie chunking status

Pie still has no automatic long-prompt chunking. The scheduler only
distributes complete fires between waves up to the driver's advertised
`max_forward_tokens`; it cannot split one immutable PTIR fire. A fire beyond
driver capacity is rejected.

The simplest next design is a chunkable prefill command whose token debt is
owned by the scheduler:

1. reserve decode rows first;
2. use remaining `min(driver N, wave budget)` for FIFO prefill chunks;
3. run the prefill epilogue only on the final chunk;
4. preserve one `[0,chunk_len]` lane per chunk.

Do not add `max_num_partial_prefills`/`max_long_partial_prefills` state. One
aggregate budget and an optional per-prefill quantum are sufficient.

Machine report: `profiling-artifacts/native-prefill/final-report.json`.
