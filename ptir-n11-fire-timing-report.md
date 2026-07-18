# N11 — instrument versus phenomenon

Date: 2026-07-18  
Status: complete under operator override; no fixes

## Executive result

Full `PIE_FIRE_TIMING` does **not manufacture the ramp envelope**.

```text
device envelope A/B = 256.749 / 271.134 = 0.947
```

The acquittal threshold was `A >= 0.85 × B`; it passes. A long device-side
ramp remains with full timing off, so H-P (the phenomenon exists) is
confirmed. Full timing still perturbs whole throughput by about -3.1%, but
the proposed stderr-lock convoy mechanism is not confirmed.

The largest newly located drift is the guest producer depth. On the same
cap2 engine, compiled guest3 versus guest2 moves:

```text
whole +8.25%
steady +4.24%
steady missing 20.35 → 0
demotions 574 → 371
```

Thus the historical “depth2” factorial anchor was effectively a
**guest3/cap2** reservoir configuration, whereas current matched guest2/cap2
removes the third queued credit and regresses wave density.

## Provenance and routing

| Item | Value |
|---|---|
| Behavioral base | `dd87bef6` |
| Predictions | `58da1a4b` |
| Addendum 2 | `a6306de1` |
| Dormant instrumentation | `32c3eac9` |
| Stop override | `ae6add76` |
| Engine SHA-256 | `a15cc7b65a7970b1abf7f311340f5c564d2ee956ba0d2a50e013239b049cf056` |
| Correct guest2 WASM | `8eea2f7769373f1536941eeab42dfa4c5667d9bfc88f90bd6cbfb8fa675ba424` |
| Shape | CUDA, Qwen3-0.6B, c0/256 + 2 warmup, 128 output tokens |
| Runtime | cap2, workers16, prewarm64 |

All arms used compact `PIE_LEDGER_TIMING` for the device settlement series.
`PIE_FIRE_TIMING` was off in A/D and on in B/C.

| Arm | stderr route |
|---|---|
| A | workspace regular file; no pipe/consumer; pipe buffer N/A |
| B | prior-round workspace regular file; no pipe/consumer; pipe buffer N/A |
| C | `/dev/shm` tmpfs regular file; no pipe/consumer; pipe buffer N/A |
| D | workspace file, compact ledger only; roundtrip records held in memory |

The workspace filesystem reports `ext2/ext3`; `/dev/shm` reports `tmpfs`.
Because prior rounds already wrote directly to a regular file, this campaign
does not contain the hypothesized slow pipe consumer.

## Arm table

Medians, n=3:

| Arm | Whole | N5 steady | Device first-full | Sustained-full | Missing/wave | Deferred/wave | Depth-capped | Demotions |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| A: full timing off | 25,514 | 37,422 | **256.749 ms** | 288.228 ms | 20.35 | 1.26 | 0 | 574 |
| B: full, workspace file | 24,721 | 37,095 | **271.134** | 286.852 | 17.96 | 1.07 | 0 | 576 |
| C: full, tmpfs | 25,885 | 37,266 | **298.188** | 305.200 | 15.47 | 0.73 | 0 | 246 |
| D: in-memory roundtrip | 24,952 | 34,083 | **283.210** | 283.210 | 38.70 | 4.82 | 0 | 571 |

Relative to A:

| Arm | Whole | Steady | Device envelope |
|---|---:|---:|---:|
| B | -3.11% | -0.87% | +5.60% |
| C | +1.45% | -0.42% | +16.14% |
| D | -2.20% | -8.92% | +10.31% |

## Envelope verdict

The preregistered rules give:

- `E_A / E_B = 0.947`: **fire timing ACQUITTED for the envelope**.
- `E_A = 256.749 ms`: **long-ramp phenomenon confirmed**.
- A whole 25,514 and demotions 574: **tree-drift gate triggered**.

The operator overrode the stop to finish B/C/D, but all magnitudes retain
conditional status because A did not restore the ratified 29,781 / 40,596 /
~66 anchor.

## Device versus engine calibration

B/C full timing allows both vantages:

| Arm | Engine received span | Task span | Prewarm span | Instantiated span | Ready span | Dispatch span | Device first-full | Device - dispatch |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| B | 73.986 | 141.477 | 214.201 | 229.150 | 247.407 | 252.342 | 271.134 | **18.792 ms** |
| C | 117.815 | 187.347 | 200.999 | 272.429 | 274.055 | 280.004 | 298.188 | **18.184 ms** |

Each per-run engine waterfall conserves exactly (residual 0). The vantages
measure different endpoints—fleet dispatch spread versus campaign-start to
first full settled wave—but their approximately 18 ms offset is stable.

Device curves:
`profiling-artifacts/n11-fire-timing/derived/*device-curve.csv`.

## stderr convoy test

Median main-worker state over 0–300 ms:

| Arm | R | S | Top sleeping wchan | Timing events in 0–300 ms |
|---|---:|---:|---|---:|
| A | 13.54% | 86.46% | `futex_do_wait` | compact only |
| B | 13.75% | 86.25% | `futex_do_wait` | 6,760 |
| C | 15.63% | 83.54% | `futex_do_wait` | 7,259 |
| D | 15.83% | 84.17% | `futex_do_wait` | compact only |

B did not create a sleeping-worker signature absent from A. There were no
pipe/write-family wchans; all arms were dominated by the same futex park.
Therefore **stderr-lock convoy is NOT CONFIRMED**.

C versus B is mixed:

```text
whole +4.71%
steady +0.46%
device envelope +9.98% (worse)
```

The tmpfs arm neither approximates A nor cleanly dominates B. Since B was not
a pipe, neither “pipe backpressure dominant” nor “lock/syscall volume
dominant” passes strictly.

Event overlays:
`profiling-artifacts/n11-fire-timing/derived/{B,C}-r*.event-overlay.csv`.

## Tree-drift bisect

The 29,781 factorial build was ephemeral. Commit `60ecd69d` stored reports,
but its committed defaults were guest3/cap3; the experiment applied cap2.
Commit `0c8036e5` subsequently changed both committed defaults to depth2.

Same current engine/cap2, only compiled guest changed:

| Guest | Whole | Steady | Missing/wave | Demotions | Device first-full |
|---|---:|---:|---:|---:|---:|
| guest2 | 25,514 | 37,422 | 20.35 | 574 | 256.749 ms |
| guest3 | 27,618 | 39,010 | 0.00 | 371 | 306.860 |
| delta | **+8.25%** | **+4.24%** | **-20.35** | **-203** | **+19.52%** |

The tree drift is therefore materially located at producer depth: guest3/cap2
keeps a third submitted credit behind the two dispatchable waves, stabilizing
steady density at the cost of a longer device ramp. It does not fully restore
29,781, so a residual anchor/environment difference remains.

## Singleton addendum

### Arm D gate

D versus A:

```text
whole -2.20%
steady -8.92%
```

The ±0.5% gate fails. All D roundtrip and Session-send magnitudes are **VOID**.
For audit only:

| D metric | p50 | p90 | p99 |
|---|---:|---:|---:|
| get_component roundtrip | 8.437 ms | 66.563 | 155.762 |
| fetch_manifest roundtrip | 0.003 | 0.187 | 62.677 |
| spawn→first poll | 3.967 | 24.997 | 111.203 |

No Arm-D singleton verdict is accepted.

### R1 fleet-step clustering

Existing perturbed ledger: get_component p90 69.419 ms, p99 128.824 ms.
Of 26 p90+ tail lanes, 20 (**76.9%**) released in shared ≤1 ms clusters.
The largest cluster released 14 lanes within 8 µs.

**Amplifier model: CONFIRMED** against the preregistered R1 rule. A delayed
actor poll is inherited collectively by many waiters.

### R2 tail-lane overlap

Top-quartile receipt/task-poll versus get_component tails:

```text
intersection 5 / union 123
Jaccard 0.041
Spearman rho -0.274
```

This satisfies the distinct-mechanism rule. The same lanes are not delayed at
both stages.

**Combined singleton verdict:** ProgramService is a real amplifier/local
suspect for the link tail, but it is not the root cause of the earlier
receipt→task delay. Common-cause model refuted; mechanisms are distinct.

## S1 — bounded session outbox

Code and Arm-D traffic agree:

```text
256 launch Responses
256 Return process events
0 per-token events
total measured-wall traffic = 512 messages
```

The `<500` arithmetic acquittal threshold is narrowly missed. Arm-D audit
showed maximum pre-send depth 179 of 1000 and median per-run launch-response
p99 30.7 µs, but D failed perturbation and these numbers cannot carry the
verdict.

**S1 strict verdict: VOID.** It is strongly bounded—the channel never
approached capacity—but no accepted contributor share is assigned.

## S2 — filesystem calls

Across all A runs, sleeping main workers showed:

```text
filesystem/inode-family wchan fraction = 0
top wchan = futex_do_wait
```

Existing `ProcessCtx + Store` substamps:

| Run | p99 | max |
|---|---:|---:|
| 1 | 0.010 ms | 0.014 ms |
| 2 | 0.0105 | 0.019 |
| 3 | 0.008 | 0.020 |

**S2: ACQUITTED.** Even the maximum is below 0.02 ms, less than 0.01% of a
250 ms envelope.

## Conditional off-CPU escalation

The trigger fired: A envelope ≥180 ms and 80–88% of workers were sleeping.
An external periodic kernel-stack arm first attempted 429 sleeping-worker
samples; all `/proc/<tid>/stack` reads returned `PermissionError`.

After privileged BCC access was authorized, `offcputime-bpfcc` attached before
measured execution and captured one second of user+kernel off-CPU stacks. It
includes ramp plus early steady, so it cannot assign a ramp-only share and
makes no throughput claim.

Sixteen main workers accumulated 11.96 core-seconds off-CPU:

| Stack category | Off-CPU | Share |
|---|---:|---:|
| true idle futex park | 5.608 core-s | 46.89% |
| **driver `SubmissionCompletion` crossbeam receive** | **3.153** | **26.37%** |
| **`KvStore` blocking mutex lock** | **2.058** | **17.21%** |
| other named waits | 0.726 | 6.07% |
| Tokio epoll park | 0.399 | 3.34% |
| Wasmtime/hostcall | 0.014 | 0.12% |
| stderr/fire-timing lock | **0.00045** | **0.004%** |

This directly explains N10's “sleeping but neither busy nor runqueue-wait”
state: substantial main-worker time is spent in synchronous driver-completion
receives and the KV-store mutex. The proposed stderr lock is negligible in
the off-CPU stacks.

Because the capture spans one second rather than the exact 0–300 ms window,
these are **conditional attribution candidates**, not accepted ramp shares.
Raw local trace:
`profiling-artifacts/n11-fire-timing/offcpu-bcc-v3/offcpu.txt`; committed
summary:
`profiling-artifacts/n11-fire-timing/offcpu-bcc-v3/summary.json`.

## Strict verdict table

| Question | Verdict |
|---|---|
| Does full fire timing manufacture the ramp? | **NO — ACQUITTED for envelope** |
| Does a long ramp exist without full timing? | **YES — H-P confirmed** |
| Is the proposed stderr pipe/lock convoy confirmed? | **NO** |
| Is current A healthy versus the ratified pin? | **NO — tree drift** |
| Major tree-drift owner | **guest2 producer vs guest3/cap2 reservoir** |
| Genuine uninstrumented ProgramService p90 | **VOID (D gate failed)** |
| Singleton fleet-step amplifier | **CONFIRMED on existing perturbed ledger** |
| Same disease at receipt/task and singleton stages | **REFUTED; distinct mechanisms** |
| S1 bounded outbox contributor | **VOID, strongly bounded** |
| S2 filesystem/inode contention | **ACQUITTED** |
| Off-CPU stack owner | **driver completion receive + KV mutex identified, ramp share conditional** |

No fix, channel resize, filesystem change, or ProgramService bypass was made.

Machine report:
`profiling-artifacts/n11-fire-timing/final-report.json`.
