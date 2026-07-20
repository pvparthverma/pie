# active-rag

**FLARE-style active retrieval: the model watches its own token-level
uncertainty and searches the web only when it is about to guess.**

Most retrieval-augmented generation retrieves once, up front, from the
*question*. That wastes a lookup when the model already knows the answer, and
misses the moment mid-answer when it starts to guess. [FLARE][flare] (Jiang et
al., 2023) instead lets the model retrieve *on demand*, driven by its own
confidence: generate a sentence, and if any token in it was low-confidence,
throw the sentence away, search using that tentative sentence as the query, and
regenerate it grounded in what came back.

This example implements that loop as a single inferlet.

[flare]: https://arxiv.org/abs/2305.06983

## Why this belongs in Pie

Active retrieval needs three things fused into one decode loop — and all three
are inferlet host APIs:

| Need | Host API |
|---|---|
| **Token-level uncertainty** — know *when* the model is guessing | an [`Entropy`] probe on every decode step reads the Shannon entropy of the next-token distribution straight from the forward pass |
| **In-engine retrieval** — search without leaving the engine | [`inferlet::http::fetch`] hits the Wikipedia API from next to the KV cache, so a mid-generation lookup is a local `await` |
| **Rewind + regenerate** — undo a bad sentence and redo it grounded | replay the confirmed answer into a fresh context alongside the new evidence |

On vLLM or the OpenAI API the same loop means streaming logprobs to the client,
detecting the sentence boundary there, pausing the stream, retrieving, and
re-priming the server with a hand-built prefix — several network round-trips per
sentence. Here it is one function that never leaves the engine.

[`Entropy`]: ../../sdk/rust/inferlet/src/sample.rs
[`inferlet::http::fetch`]: ../../sdk/rust/inferlet/src/http.rs

## How it works

```
build prompt (+ any evidence gathered so far)
└─ generate sentence by sentence, entropy-probing every token
   ├─ sentence confident (max entropy ≤ threshold)  → keep it, continue
   └─ sentence uncertain  (max entropy >  threshold) → discard it,
        search Wikipedia with the tentative sentence as the query,
        inject the result, and regenerate the sentence grounded
```

The rewind is done by rebuilding a fresh `Context` and replaying the confirmed
answer tokens after the generation cue — see [the design note](#design-note-why-replay-instead-of-fork--truncate).

## Run it

The default question is one a small model gets wrong from memory:

```bash
# From the repo root, build the inferlet:
cd inferlets/active-rag
cargo build --release --target wasm32-wasip2

# Baseline — retrieval OFF (the model answers from memory):
pie run --path target/wasm32-wasip2/release/active_rag.wasm \
        --manifest Pie.toml -- --baseline --max-tokens 80

# Active — retrieval ON, with the decision trace on stdout:
pie run --path target/wasm32-wasip2/release/active_rag.wasm \
        --manifest Pie.toml --stdout -- --max-tokens 120 --threshold 2.0
```

### Observed on Qwen3-0.6B (portable/Vulkan)

**Baseline (retrieval off):**

```
James Cameron was born in the United Kingdom.
```

**Active (retrieval on):**

```
[retrieve] uncertain sentence (H_max=10.64 nats > 2.00); searching:
           "James Cameron was born in the United Kingdom."
[evidence] James Cameron: James Francis Cameron (born August 16, 1954) is a
           Canadian filmmaker and deep-sea explorer. ...
[retrieve] uncertain sentence (H_max=10.64 nats > 2.00); searching:
           "The film director James Cameron was born in Canada."
[evidence] James Cameron: ... is a Canadian filmmaker ...
[done] 2 retrieval(s), 14 answer tokens

The film director James Cameron was born in Canada.
```

The model's first attempt ("United Kingdom") is confidently wrong; the entropy
probe flags it, the inferlet searches, and the retrieved intro flips the answer
to Canada — without the caller ever orchestrating a retrieval.

## Parameters

| Name | Type | Default | Description |
|---|---|---|---|
| `question` | string | *James Cameron birthplace* | The question to answer |
| `threshold` | float | `2.0` | Entropy (nats) above which a sentence triggers retrieval |
| `max_tokens` | int | `256` | Overall generation budget |
| `max_retrievals` | int | `4` | Cap on web lookups before answering ungrounded |
| `baseline` | bool | `false` | Disable retrieval — plain generation, for A/B comparison |

Raising `threshold` retrieves less (only on severe uncertainty); lowering it
retrieves more.

## Design note: why replay instead of `fork()` / truncate

The rewind rebuilds a fresh `Context` and replays the confirmed answer tokens,
rather than forking the context or truncating the KV cache in place. That is
deliberate and backend-portable:

- `Context::truncate` only reaches *working* pages. Once a sentence spans a
  committed page boundary it can no longer be rolled back through that API.
- `ctx.fork()` currently corrupts KV pages on the Vulkan backend
  ([pie-project/pie#418][418]) — the `CopyD2D` path round-trips through a
  partial `ggml_backend_tensor_get`, which ggml-Vulkan doesn't support.

Replaying confirmed text into a new context sidesteps both and works identically
on CUDA, Metal, and Vulkan (this example was developed and verified on
portable/Vulkan/Windows). On backends where fork is sound, a zero-copy
`ctx.snapshot()` / `Context::open` variant would avoid the re-prefill; the
replay approach is chosen here for portability.

[418]: https://github.com/pie-project/pie/issues/418

## Limitations

- **Query quality is bounded by the guess.** FLARE searches with the model's
  *tentative* sentence, so it works best when the entity is named in the
  question (single-hop). For multi-hop questions whose key entity the model
  can't name, it can't search for what it never guessed.
- **Evidence is the article intro.** Retrieval pulls the lead paragraph via the
  MediaWiki `extracts` API, which reliably carries who/what/when/where but not
  every detail — so the example may correct a country without pinning the city.
- **Reasoning models.** The prompt sends Qwen3's `/no_think` switch so retrieval
  triggers on the answer, not the model's private scratch-work; the token is
  inert on models that don't recognize it.
