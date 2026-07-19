# Native-prefill remaining ramp profile

Date: 2026-07-19

## Verdict

**The serialized driver bind train is the dominant remaining ramp
bottleneck: 63.9% of the conserved ramp deficit, equivalent to about
3,378 tok/s of whole-rate penalty.**

Native prefill removed the resolved-row inflation, but it did not change the
512 serialized `register_channels_bind` controls. Their measured occupancy
is 84.58ms across an 85.87ms wall span. The first measured prefill wave starts
0.282ms after the last control finishes, directly cross-checking the causal
boundary.

The second line is actual prefill-wave execution and capacity at 29.5%,
equivalent to about 1,557 tok/s. Missing lanes and demotion are not recurring
causes.

## Measurement validity

The accepted fire/shared-clock instrumentation pair changes whole throughput
by -1.39%. The selected current-guest runs are 34,321.06 / 34,308.27 /
34,230.63 tok/s, a 0.26% spread. Runs 1--5 are void: they showed a monotonic
cold fleet-width native-prefill/JIT warmup from 26.6k to 33.5k outside the rig
noise band.

| Metric | Median |
|---|---:|
| Whole | 34,308.27 tok/s |
| Client N5 steady | 40,782.58 tok/s |
| First sustained full width | 144.20ms |
| Ramp deficit | 31.614 lane-seconds |
| Ramp whole-rate penalty | 5,284.95 tok/s |
| Ledger residual | <0.001% |
| N5 missing / deferred | 0 / 0 |
| Demotions | 0 |

## Conserved mechanism ledger

| Mechanism | Lane-seconds | Ramp share | Whole-rate penalty |
|---|---:|---:|---:|
| Serialized bind train | **20.208** | **63.92%** | **3,378 tok/s** |
| Prefill wave execution + capacity | **9.316** | **29.47%** | **1,557 tok/s** |
| All other states | 2.090 | 6.61% | 349 tok/s |

The bind line consists of two disjoint states:

| Bind effect | Lane-seconds | Ramp share |
|---|---:|---:|
| Prefill bind start -> finish | 6.103 | 19.30% |
| Already-ready lanes waiting for the bind train to finish | 14.105 | 44.62% |

The second component is not inferred from correlation alone. There are
exactly 512 prefill/decode bind controls, their median control span is
85.87ms, and first dispatch follows the final control by only 0.282ms.
Compile, validation, channel registration, and finalize remain microsecond
sub-stages; `driver_bind` accounts for effectively all per-lane bind wait.

## Prefill wave line

The 256 first prefills now occupy only three cohorts: 107 / 101 / 48 lanes.
The first two waves each reach the real `N=2048` token limit at 2,036 and
2,044 tokens; `R=512` no longer binds.

| Cohort | First prefills | Tokens | Driver submit | Native in-flight |
|---|---:|---:|---:|---:|
| 1 | 107 | 2,036 | 3.07ms | 18.40ms |
| 2 | 101 | 2,044 | 20.17ms | 18.49ms |
| 3 | 48 | 1,168 | 20.42ms | 12.42ms |

Only 3.56% of the ramp deficit is capacity wait after the first dispatch.
The other 25.91% is dispatch-to-first-token. The approximately 20ms submit
times on cohorts 2 and 3 track the preceding native prefill completion, so
this line is prefill execution serialization rather than scheduler missing.

## Priority

The next ramp lever is therefore **driver-side bind reuse/batching**, not
chunked prefill and not laggard handling. A true batched bind ABI adds
machinery; under the simplicity rule it should only proceed if deleting or
reusing bindings can be expressed without a second binding lifecycle.

Machine report:
`profiling-artifacts/native-prefill-ramp-profile/final-report.json`.
