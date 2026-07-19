# Grouped CUDA channel initialization

Date: 2026-07-19

## Verdict

**Accepted.** Grouping channel initialization at the existing bind settlement
boundary reduces the serialized bind train and recovers 0.91% whole
throughput without adding an ABI, scheduler state, or a new lifecycle.

| Metric | Before | After | Delta |
|---|---:|---:|---:|
| Whole median | 35,101.84 | **35,420.48 tok/s** | **+0.91%** |
| CUDA channel init | 27.68ms | **7.82ms** | **-71.76%** |
| Register/bind control occupancy | 84.58ms | **70.52ms** | **-16.62%** |
| Register/bind wall span | 85.87ms | **72.56ms** | **-15.50%** |
| First dispatch | 87.10ms | **74.05ms** | **-13.05ms** |
| First sustained full width | 144.20ms | **130.59ms** | **-13.60ms** |
| Ramp deficit | 31.614 | **28.092 lane-s** | **-11.14%** |

N5 missing/deferred and demotions remain zero. The serial oracle completes
256/256 and matches the predecessor token hashes 256/256.

The selected whole runs are 35,445.25 / 35,420.48 / 35,373.08 tok/s (0.20%
spread). One 32,690.98 tok/s host-jitter run is void. Full fire timing perturbs
the paired whole rate by -2.08%, so the profile magnitudes are conditional;
the structural movement is consistent in both healthy profile runs.

## Change

`DeviceChannelRegistry::register_endpoint` still allocates the slot and host
endpoint buffers, but it no longer enqueues several device metadata
initializations per channel. It records the dirty slot instead.

At the existing `PtirInstance` seed-settlement boundary:

1. dirty slots are sorted into contiguous ranges;
2. capacity/tail metadata is copied per range;
3. head/full metadata is cleared per range;
4. one kernel marks seeded cells full;
5. the existing initialization-stream synchronization completes the bind.

Cell payloads are not zeroed. An empty channel has zero full bits and is
therefore unreadable; a seeded channel overwrites cell zero before the full
bit becomes visible.

This cuts thousands of tiny CUDA API submissions without changing ownership
or failure semantics.

## Remaining bind cost

The bind train still occupies about 70.5ms. The next visible costs are pinned
host endpoint allocation (`host_mirror`/`host_words`) and per-instance
construction/seed settlement. Pooling those resources would add allocator and
reset lifecycle, so it is not included in this increment.

Machine report:
`profiling-artifacts/grouped-channel-init/final-report.json`.
