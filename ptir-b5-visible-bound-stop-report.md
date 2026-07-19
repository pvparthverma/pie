# B5 visible-token bound — hard stop

Date: 2026-07-18

## Verdict

**STOP.** `KvStore::visible_token_len` is not monotonic for one live
`WorkingSetId`. Therefore the required `AtomicU64::fetch_max` publication
cannot preserve the locked method's semantics.

No predictions, production changes, CUDA build, smoke, landing matrix, or
sampler run were started.

## Definition

`visible_token_len` returns the newest pending
`Some(token_len_after)`; if none exists, it derives the committed length
(`store/kv.rs:838-847`).

For `M > 0` mapped pages and last-page written prefix `r`:

```text
committed_token_len = (M - 1) * page_size + r
```

This is derived at `store/kv.rs:983-1004`, not stored as a monotonic field.

## Same-ID decrease paths

| Production path | Before -> after | Evidence |
|---|---|---|
| Mapped-page discard | One full page with `P=4`: **4 -> 0** | WIT entry `inferlet/host/kv_working_set.rs:76-100`; mapped/page length reduction `store/kv/page_table.rs:1203-1274` |
| Failed or abandoned normal fire | Committed `0` -> pending `1` -> abort **0** | Pending `Some(total)` at `pipeline/fire/kv.rs:427-448`; abort retires the overlay without committing at `store/kv.rs:737-750`; production failure routing at `pipeline/fire.rs:1595-1629` |
| Explicit/device-geometry commit | A full last-page prefix can become hash-empty: **4 -> 0** | Empty commit metadata at `pipeline/fire/kv.rs:474-503`; in-place metadata replacement at `store/kv/page_table.rs:409-444` |

The abort path is direct: `track_pending_write` publishes
`token_len_after=Some(T)` into the newest pending overlay
(`store/kv.rs:849-883`). `abort` removes that overlay while leaving committed
state unchanged, so `visible_token_len` reveals the older pending or committed
value.

## Other audited paths

| Path | Result |
|---|---|
| Suspend/restore | No length change; only physical backing residency changes |
| Fork | Parent unchanged; child is a new ID containing committed state only |
| Slice | Parent unchanged; child is a new ID and may start shorter |
| Release/recreate | Generation changes prevent same-handle ID aliasing |
| Normal successful append | Pending and committed lengths agree at retirement |

## Correctness consequence

A fetch-max cache would retain a length that no longer exists after discard,
abort, or explicit empty-metadata commit. The next submit would treat that
stale high-water value as its containment floor and could advance its token
cursor past the actual working-set extent.

An exact lock-free replacement would need downward publication with
version/reset semantics. That is not the monotonic design authorized by B5 and
is outside this work order, so no implementation was attempted.

## Provenance

| Item | Value |
|---|---|
| Branch base | `cb661ba8` |
| B4 implementation | `ae3292d6`, `5bc4500b` |
| Machine report | `profiling-artifacts/b5-visible-bound/stop-report.json` |
