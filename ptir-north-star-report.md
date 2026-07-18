# PTIR north-star autonomous run closeout

Date: 2026-07-18  
Status: complete; gate-1 not attempted

## Outcome

No performance experiment met every landing gate. Production retains the
operator-ratified depth-2 correction and otherwise keeps the existing
workers32/prewarm64 behavior. The final production build is clean and bitwise
on both shapes.

| trajectory point | whole | steady | disposition |
|---|---:|---:|---|
| N9 depth2 historical | 29,441 | 39,421 | input |
| fresh workers32/prewarm64 | 27,619 | 39,270 | final baseline |
| workers16/prewarm64 | 26,780 | 37,329 | failed, branched |
| paced birth admission | 27,529 | 39,683 | +0.95% whole, bitwise fail, branched |
| multiplexed ingest | 27,249 | 36,458 | n=1 stop, no claim |

Gate-1 was not attempted because no valid n=3 battery reached 35.5k whole.

## Track decisions

### A0 host pin

Workers16 lost steady in all three pairs and missed both reproduction bands.
It also raised median demotions to 468. The pin is preserved on
`experiments/north-star-a0-pin`; only the depth-2 source correction remains.

### A2 paced admission

The 32-active, cohort-8/2.5 ms pacer worked locally: max birth concurrency
fell 64 to 32, steady missing 11.97 to 1.62, and demotions 332 to 122. It did
not attack the binding boundary: first-ready span grew 237.7 to 249.1 ms.
Whole improved only 0.95%, and output identity changed. Branched.

### A3 pre-engine ingest

Multiplexing 256 independent launch records proved the upstream mechanism:
receipt span fell 144.2 to 1.6 ms, first-ready span fell 44.2 ms, ramp fell
29.5 ms, and drain fell 77.9 ms. The simultaneous `process::spawn` burst then
reduced steady 8.37% and raised missing above the stop threshold. The next
design must pace before process-task creation; it was not authorized here.

### B N3

Post-closeout audit corrected the original verdict. `tok_in` payloads stay
device-side on eligible fixed-decode waves, but device-only channel sequence
words live in pinned host memory, host-readable output D2H precedes the global
publication event awaited by successor waves, and depth replenishment still
requires callback -> guest take -> host submit. B2 is reopened against those
control/publication dependencies; it must not build a duplicate token carrier.

### C scheduler

C1's aggregate observer changed whole -2.23% and steady -8.75%; all measured
costs are void. `ptir-waveplan-delta.md` records the correctness-only
unification design, with no implementation.

## Conserved experiment deltas

Paced admission wall delta:

```text
+12.45 ms ramp -57.41 ms steady +33.67 ms drain = -11.28 ms wall
residual = 0
```

Multiplexed ingest pair-1 wall delta:

```text
-29.52 ms ramp +142.90 ms steady -77.90 ms drain = +35.48 ms wall
residual = 0
```

## Production provenance

- source commit before closeout report: `f7b2f45d`
- engine SHA-256:
  `aa7ad124fa1ddd6fc5bd82fbb36fc08d6ee0b5f1f286a3b89e09425d862fe215`
- inferlet SHA-256:
  `f5a7f4f6ee657eb7c7df2e26d3a2c4eae5a6c6a9feebd630684dee2fc4231732`
- c1 256/128: `66fdcecbbed100f1`
- tracked source clean; raw local profiling artifacts retained
- no serve or benchmark processes left

Pending operator decisions are consolidated in `ptir-decisions-pending.md`.

Patissier wiki: `ptir-north-star-autonomous-run`.
