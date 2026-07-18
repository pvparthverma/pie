# PTIR decisions pending

## A0 host pin failed its fresh landing gates

The unattended order pre-authorized workers16/prewarm64 only if it reproduced
the factorial result. On the fresh depth-2 binary, paired n=3 medians were:

| arm | whole | steady | missing | deferred | demotions |
|---|---:|---:|---:|---:|---:|
| workers32/prewarm64 | 27,619 | 39,270 | 2.93 | 1.53 | 286 |
| workers16/prewarm64 | 26,780 | 37,329 | 10.30 | 5.95 | 468 |

Workers16 lost whole in 2/3 pairs and steady in 3/3. Both throughput
reproduction gates and the demotion gate failed; both c1 shapes remained
bitwise identical. The attempt is preserved on
`experiments/north-star-a0-pin`.

**Recommendation:** do not pin workers16 from the stale factorial result.
Retain the separately ratified depth-2 default, keep the existing
host-derived worker default, and size paced admission against the fresh
workers32/depth2 baseline. Operator confirmation is needed before revisiting
the host pin.
