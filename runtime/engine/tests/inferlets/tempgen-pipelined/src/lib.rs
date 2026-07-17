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

    // ──────────────── 1. PREFILL FIRE (N-wide, awaited) ─────────────────────
    // Identical to `tempgen`: the prefill→decode handoff rides the host (g0).
    let prompt_i32: Vec<i32> = prompt.iter().map(|&t| t as i32).collect();
    let toks_p = bx(Channel::from(prompt_i32).named("toks_p"));
    let rng_p = bx(Channel::from(vec![0x9e37_u32, 0]).named("rng_p"));
    let g0_ch = bx(Channel::new([1], dtype::i32).named("g0"));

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
        g0_ch.put(&t);
        rng_p.put(&r_next);
    });

    let prefill = Pipeline::new();
    fwd_p
        .submit(&prefill)
        .map_err(|e| format!("prefill submit: {e}"))?;
    // Close at the LAST submit, before the take: the wave barrier drops the
    // pipeline while its fire still flies (close-at-last-submit, the
    // documented usage since V6 iteration 62) — this e2e is the in-tree
    // regression for the straddling-close quorum accounting (W1).
    prefill.close();
    let g0 = g0_ch
        .take()
        .get::<i32>()
        .await
        .map_err(|e| format!("g0 take: {e}"))?[0];

    let mut generated: Vec<u32> = Vec::with_capacity(MAX_TOKENS);
    generated.push(g0 as u32);
    eprintln!("[TEMPGEN_PIPELINED] got token: {g0}");

    // ──────────────── 2. PIPELINED DECODE (1-wide, depth-DEPTH) ─────────────
    if generated.len() < MAX_TOKENS {
        let tok_in = bx(Channel::from(vec![g0; 1]).named("tok_in"));
        let rng = bx(Channel::from(vec![0x51ed_u32, 0]).named("rng"));
        // Host-read ring widened to the submit-ahead window.
        let out = bx(Channel::new([1], dtype::i32)
            .capacity(DEPTH as u32)
            .named("out"));
        let lane1 = Tensor::constant(vec![0u32, 1u32]);

        let fwd: &'static ForwardPass<'static> = bx(ForwardPass::new());
        fwd.embed(tok_in, lane1);
        // SDK-owned cursor: prefill committed n tokens plus the g0 this pass
        // embeds from position n; the generated prologue advances it 1/fire.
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

        // Prime + fill: launch up to DEPTH chain-linked fires upfront (none
        // awaited), then FIFO drain + refill one fire per drained token.
        let decode = Pipeline::new();
        let budget = MAX_TOKENS - 1;
        let mut submitted = 0usize;
        let mut inflight = 0usize;
        while inflight < DEPTH && submitted < budget {
            fwd.submit(&decode)
                .map_err(|e| format!("decode submit @{submitted}: {e}"))?;
            submitted += 1;
            inflight += 1;
        }
        // Close at the last submit (see the prefill note): with the whole
        // budget primed, "no further submissions" is already true here.
        if submitted == budget {
            decode.close();
        }
        while inflight > 0 {
            let t = out
                .take()
                .get::<i32>()
                .await
                .map_err(|e| format!("out.take @{}: {e}", generated.len()))?;
            inflight -= 1;
            let Some(&t0) = t.first() else {
                return Err(format!("out.take @{}: empty tensor", generated.len()));
            };
            eprintln!("[TEMPGEN_PIPELINED] got token: {t0}");
            generated.push(t0 as u32);
            if submitted < budget {
                fwd.submit(&decode)
                    .map_err(|e| format!("decode submit @{submitted}: {e}"))?;
                submitted += 1;
                inflight += 1;
                if submitted == budget {
                    decode.close();
                }
            }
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
