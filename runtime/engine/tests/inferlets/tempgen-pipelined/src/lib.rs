//! **Pipelined ① copy of `tempgen`** — pure-temperature (`Multinomial`-shaped)
//! decode with SUBMIT-AHEAD depth, on the `inferlet::ptir` bridge. Where
//! `tempgen`'s decode loop is synchronous (submit → take per fire), this copy
//! keeps `DEPTH` fires in flight: the loop-carried `tok_in`/`rng` channels are
//! device-side (each fire's epilogue puts the values the next fire takes — no
//! host round-trip), so the host submits fire `t+1` BEFORE draining fire `t`'s
//! token. The host-facing `out` ring is widened to `DEPTH` cells to absorb the
//! run-ahead (the `runahead` idiom).
//!
//! A COPY (the original `tempgen` is a load-bearing temperature-dispatch
//! baseline): this validates that the temperature epilogue shape survives
//! run-ahead submission, not just the synchronous drain.

use inferlet::ptir::prelude::*;
use inferlet::{Result, model as wit_model};

const TEMPERATURE: f32 = 0.8;
const MAX_TOKENS: usize = 8;
/// Submit-ahead window: fire `t+DEPTH-1` is submitted before fire `t`'s token
/// is drained. Also the host-read `out` ring capacity.
const DEPTH: usize = 2;

fn bx<T>(v: T) -> &'static T {
    Box::leak(Box::new(v))
}

#[inferlet::main]
async fn main(_input: String) -> Result<String> {
    let vocab = wit_model::output_vocab_size();
    let ws: &'static WorkingSet = bx(WorkingSet::new());
    model::configure(vocab, ws.page_size(), 1);

    let prompt_tokens = wit_model::encode("hello world");
    let prompt: Vec<u32> = if prompt_tokens.is_empty() {
        vec![0]
    } else {
        prompt_tokens
    };
    let n = prompt.len() as u32;
    let max_pages = (n + MAX_TOKENS as u32 + 1).div_ceil(ws.page_size());
    ws.reserve(max_pages)
        .map_err(|e| format!("ws.reserve: {e}"))?;

    // ──────────────── ONE PIPELINE, ONE STREAM (R4-4) ───────────────────────
    // Prefill then decode on a single pipeline: the prefill epilogue seeds
    // the decode's loop-carried `tok_in` ON-DEVICE (no g0 host round-trip)
    // and mirrors the token to the host via `out`. The last submit carries
    // the final-submit marker (R4-2) — the in-tree e2e regression for the
    // leave-at-last-dispatch books (R4-3, superseding the W1 straddle).
    let prompt_i32: Vec<i32> = prompt.iter().map(|&t| t as i32).collect();
    let toks_p = bx(Channel::from(prompt_i32).named("toks_p"));
    let rng_p = bx(Channel::from(vec![0x9e37_u32, 0]).named("rng_p"));
    // Device-carried handoff: unseeded, DEVICE-ONLY, attached to both
    // passes — the prefill's put fills it. Host copies ride separate
    // per-pass channels (`g0` for the prefill, `out` for the decode): a
    // host-visible channel cannot attach to two passes.
    let tok_in = bx(Channel::new([1], dtype::i32).chained().named("tok_in"));
    let g0_ch = bx(Channel::new([1], dtype::i32).named("g0"));
    let rng = bx(Channel::from(vec![0x51ed_u32, 0]).named("rng"));
    // Host-read ring widened to the submit-ahead window.
    let out = bx(Channel::new([1], dtype::i32)
        .capacity(DEPTH as u32)
        .named("out"));

    let fwd_p: &'static ForwardPass<'static> = bx(ForwardPass::new());
    fwd_p.embed(toks_p, Tensor::constant(vec![0u32, n]));
    fwd_p.attn_working_set(ws, 0, max_pages);
    fwd_p.epilogue(move || {
        let r = rng_p.take(); // [2] u32 rng state (key, ctr)
        let logits = intrinsics::logits(); // [vocab] f32
        let scaled = div(logits, TEMPERATURE);
        let g = gumbel(&r, [vocab]);
        let t = reduce_argmax(add(scaled, g)); // [1] i32 categorical draw
        let r_next = add(&r, iota(2)); // advance ctr: [key, ctr+1]
        tok_in.put(&t);
        g0_ch.put(&t);
        rng_p.put(&r_next);
    });

    let pipe = Pipeline::new();
    let budget = MAX_TOKENS - 1;
    if budget == 0 {
        fwd_p
            .submit_final(&pipe)
            .map_err(|e| format!("prefill submit: {e}"))?;
    } else {
        fwd_p
            .submit(&pipe)
            .map_err(|e| format!("prefill submit: {e}"))?;
    }

    // ──────────────── PIPELINED DECODE (1-wide, depth-DEPTH) ────────────────
    // Submitted run-ahead immediately behind the prefill: its geometry needs
    // only the cursor (from n, +1/fire); the token VALUE rides `tok_in`.
    let lane1 = Tensor::constant(vec![0u32, 1u32]);
    let fwd: &'static ForwardPass<'static> = bx(ForwardPass::new());
    fwd.embed(tok_in, lane1);
    // SDK-owned cursor: prefill committed n tokens; this pass embeds from
    // position n and the generated prologue advances it 1/fire.
    fwd.attn_working_set(ws, n, max_pages);
    fwd.epilogue(move || {
        let r = rng.take(); // [2] u32 rng state
        let logits = intrinsics::logits(); // [vocab] f32 (single read-out row)
        let scaled = div(logits, TEMPERATURE);
        let g = gumbel(&r, [vocab]);
        let t = reduce_argmax(add(scaled, g)); // [1] i32 categorical draw

        let r_next = add(&r, iota(2));

        tok_in.put(&t);
        out.put(&t);
        rng.put(&r_next);
    });

    // Prime + fill: up to DEPTH chain-linked fires upfront (none awaited),
    // the LAST budget fire marked final; then FIFO drain + refill one fire
    // per drained decode token.
    let mut submitted = 0usize;
    while submitted < DEPTH.min(budget) {
        let r = if submitted + 1 == budget {
            fwd.submit_final(&pipe)
        } else {
            fwd.submit(&pipe)
        };
        r.map_err(|e| format!("decode submit @{submitted}: {e}"))?;
        submitted += 1;
    }

    // Host drain: the g0 copy first (the decode burst is already in the
    // engine while this take waits), then the decode ring with refill.
    let g0 = g0_ch
        .take()
        .get::<i32>()
        .await
        .map_err(|e| format!("g0 take: {e}"))?[0];
    let mut generated: Vec<u32> = Vec::with_capacity(MAX_TOKENS);
    eprintln!("[TEMPGEN_PIPELINED] got token: {g0}");
    generated.push(g0 as u32);

    let mut taken = 0usize;
    while taken < submitted {
        let t = out
            .take()
            .get::<i32>()
            .await
            .map_err(|e| format!("out.take @{}: {e}", generated.len()))?;
        taken += 1;
        let Some(&t0) = t.first() else {
            return Err(format!("out.take @{}: empty tensor", generated.len()));
        };
        eprintln!("[TEMPGEN_PIPELINED] got token: {t0}");
        generated.push(t0 as u32);
        if submitted < budget {
            let r = if submitted + 1 == budget {
                fwd.submit_final(&pipe)
            } else {
                fwd.submit(&pipe)
            };
            r.map_err(|e| format!("decode submit @{submitted}: {e}"))?;
            submitted += 1;
        }
    }

    let text = wit_model::decode(&generated);
    eprintln!(
        "[TEMPGEN_PIPELINED] generated {} tokens: {:?}",
        generated.len(),
        text
    );
    Ok(format!("{{\"tokens\": {generated:?}, \"text\": {text:?}}}"))
}
