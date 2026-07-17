//! Text completion inferlet for benchmarking — PTIR bridge rewrite.
//!
//! Same harness contract as the classic version (exact token counts in the
//! final `Return` envelope, no per-token streaming, `ignore_eos` forces the
//! full `max_tokens` budget), expressed in the current architecture: an
//! N-wide prompt-prefill fire, then ONE decode pass whose sampled token is
//! device loop-carried, submitted `DEFAULT_RUNAHEAD_DEPTH` fires ahead of the
//! host drain — the sampler runs in-graph (argmax at temperature 0, otherwise
//! temperature-scaled TopP Gumbel-max), so the host never round-trips per
//! token.
//!
//! Behavioral note vs the classic sequential loop: with stop tokens active
//! (`ignore_eos = false`) up to depth-1 fires past the stop are already
//! submitted when the host observes it; they are drained and discarded. Token
//! COUNTS are unchanged. The benchmark presets run `ignore_eos = true`, where
//! the loop is exact.

use inferlet::ptir::prelude::*;
use inferlet::{Result, chat, model as wit_model, session};
use serde::{Deserialize, Serialize};

#[derive(Deserialize)]
struct Input {
    #[serde(default)]
    prompt: String,
    #[serde(default)]
    prompt_tokens: Option<Vec<u32>>,
    #[serde(default)]
    prompts: Vec<String>,
    #[serde(default)]
    prompt_tokens_batch: Vec<Vec<u32>>,
    #[serde(default = "default_max_tokens")]
    max_tokens: usize,
    #[serde(default = "default_system")]
    system: String,
    #[serde(default = "default_temperature")]
    temperature: f32,
    #[serde(default = "default_top_p")]
    top_p: f32,
    /// When true, drop the chat-template stop tokens so the generator runs to
    /// `max_tokens` regardless of model emit.
    #[serde(default)]
    ignore_eos: bool,
    /// Busy-wait inside WASM for this many microseconds per drained token —
    /// simulates per-token inferlet work.
    #[serde(default)]
    wasm_delay_us: u64,
    /// Decode and return generated text (the throughput benchmark only needs
    /// counts unless it dumps a sample).
    #[serde(default = "default_return_text")]
    return_text: bool,
    #[serde(default)]
    wait_for_start: bool,
    /// Accepted for input-compat; speculation is driver-side now.
    #[serde(default)]
    #[allow(dead_code)]
    system_speculation: Option<bool>,
    #[serde(default)]
    batch_concurrency: Option<usize>,
    /// Report first-token and inter-token timing: send a `t0` session
    /// message when the first sampled token reaches guest code (the client
    /// stamps its arrival for launch-inclusive TTFT) and return per-token
    /// drain gaps in the envelope. Single-request mode only.
    #[serde(default)]
    report_timing: bool,
}

fn default_max_tokens() -> usize {
    256
}
fn default_system() -> String {
    "You are a helpful, respectful and honest assistant.".into()
}
fn default_temperature() -> f32 {
    0.6
}
fn default_top_p() -> f32 {
    0.95
}
fn default_return_text() -> bool {
    true
}

#[derive(Serialize)]
struct Output {
    /// Tokens in the chat-templated prompt that fed the prefill.
    num_prompt_tokens: usize,
    /// Tokens the sampler actually emitted — authoritative, no harness-side
    /// re-tokenisation.
    num_output_tokens: usize,
    /// Decoded text — for spot-checking output quality.
    text: String,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    token_ids: Vec<u32>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    request_prompt_tokens: Vec<usize>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    request_output_tokens: Vec<usize>,
    /// Guest-clock first-token latency from run start (report_timing only).
    /// The client-stamped `t0` message is the launch-inclusive number; this
    /// one excludes instantiation and locates where the time went.
    #[serde(skip_serializing_if = "Option::is_none")]
    ttft_us: Option<u64>,
    /// Gaps between successive accepted-token drains (report_timing only).
    #[serde(skip_serializing_if = "Vec::is_empty")]
    intertoken_us: Vec<u32>,
    /// Guest prologue step durations in µs, ordered
    /// [main_pre (configure+stop_tokens), tokenize, setup (vocab/rng/ws),
    /// reserve, build_submit] (report_timing only) — locates pre-bind time.
    #[serde(skip_serializing_if = "Vec::is_empty")]
    prologue_us: Vec<u64>,
}

fn bx<T>(v: T) -> &'static T {
    Box::leak(Box::new(v))
}

/// In-graph sample from `logits`: argmax at `temperature <= 0`, otherwise
/// temperature-scaled TopP Gumbel-max (`keep = pivot_threshold(softmax(l/T),
/// cummass_le(p)); argmax(select(keep, l/T, -inf) + gumbel(r))`).
fn sample(
    logits: Tensor,
    vocab: u32,
    temperature: f32,
    top_p: f32,
    rng: Option<&'static Channel>,
) -> Tensor {
    match rng {
        None => reduce_argmax(logits),
        Some(rng) => {
            let scaled = div(logits, temperature);
            let probs = softmax(&scaled);
            let keep = pivot_threshold(probs, cummass_le(top_p));
            let neg_inf = broadcast(Tensor::constant(f32::NEG_INFINITY), [vocab]);
            let masked = select(&keep, &scaled, &neg_inf);
            let r = rng.take();
            let g = gumbel(&r, [vocab]);
            let r_next = add(&r, iota(2));
            rng.put(&r_next);
            reduce_argmax(add(masked, g))
        }
    }
}

struct RunResult {
    num_prompt_tokens: usize,
    num_output_tokens: usize,
    tokens: Vec<u32>,
    ttft_us: Option<u64>,
    intertoken_us: Vec<u32>,
    prologue_us: Vec<u64>,
}

async fn run_one(
    input: &Input,
    prompt: &str,
    prompt_tokens: Option<&[u32]>,
    stop_tokens: &[u32],
    honor_wait_for_start: bool,
    rng_seed: u32,
    main_pre_us: Option<u64>,
) -> Result<RunResult> {
    let mut prologue_us: Vec<u64> = Vec::new();
    if input.report_timing {
        prologue_us.push(main_pre_us.unwrap_or(0)); // [0] main_pre
    }
    let mut step_clock = std::time::Instant::now();
    let mut step = |v: &mut Vec<u64>, on: bool| {
        if on {
            v.push(step_clock.elapsed().as_micros() as u64);
        }
        step_clock = std::time::Instant::now();
    };
    // Prompt: explicit pre-tokenized tokens (the batch path) or chat-template
    // system+user+cue.
    let prompt_vec: Vec<u32> = if let Some(tokens) = prompt_tokens {
        tokens.to_vec()
    } else {
        let mut p = chat::system_user(&input.system, prompt);
        p.extend(chat::cue());
        p
    };
    step(&mut prologue_us, input.report_timing); // [1] tokenize
    let num_prompt_tokens = prompt_vec.len();
    if prompt_vec.is_empty() {
        return Err("empty prompt".into());
    }

    if honor_wait_for_start && input.wait_for_start {
        session::send("ready");
        let _ = session::receive().await;
    }
    // Timing origin: after the optional start handshake, mirroring the
    // harness's client-side clock reset on `start`.
    let run_start = std::time::Instant::now();

    let vocab = wit_model::output_vocab_size();
    let sampled_rng = (input.temperature > 0.0)
        .then(|| bx(Channel::from(vec![rng_seed, 0u32]).named("rng")));
    let prefill_rng = (input.temperature > 0.0)
        .then(|| bx(Channel::from(vec![rng_seed ^ 0x9e37_79b9, 0u32]).named("rng_p")));
    let temperature = input.temperature;
    let top_p = input.top_p;

    let ws: &'static WorkingSet = bx(WorkingSet::new());
    let n = prompt_vec.len() as u32;
    let max_pages = (n + input.max_tokens as u32 + 1).div_ceil(ws.page_size());
    step(&mut prologue_us, input.report_timing); // [2] setup (vocab/rng/ws)
    ws.reserve(max_pages)
        .map_err(|e| format!("ws.reserve: {e}"))?;
    step(&mut prologue_us, input.report_timing); // [3] reserve

    // ── 1. PREFILL FIRE (N-wide): sample token #1 from the prompt's logits.
    let prompt_i32: Vec<i32> = prompt_vec.iter().map(|&t| t as i32).collect();
    let toks_p = bx(Channel::from(prompt_i32).named("toks_p"));
    let g0_ch = bx(Channel::new([1], dtype::i32).named("g0"));

    let fwd_p: &'static ForwardPass<'static> = bx(ForwardPass::new());
    fwd_p.embed(toks_p, Tensor::constant(vec![0u32, n]));
    fwd_p.attn_working_set(ws, 0, max_pages);
    fwd_p.epilogue(move || {
        let t = sample(intrinsics::logits(), vocab, temperature, top_p, prefill_rng);
        g0_ch.put(&reshape(t, [1]));
    });

    let prefill = Pipeline::new();
    fwd_p
        .submit(&prefill)
        .map_err(|e| format!("prefill submit: {e}"))?;
    step(&mut prologue_us, input.report_timing); // [4] build_submit
    let g0 = g0_ch
        .take()
        .get::<i32>()
        .await
        .map_err(|e| format!("g0 take: {e}"))?[0];
    // Close AFTER the take, not at submit: a close is a quorum leave, and
    // a prefill that leaves before its fire is credited rides untracked —
    // the wave barrier then gathers NO prefills and the entry ramp fires
    // thin waves (measured with the W1 accounting fix: steady batch p50
    // 256 -> 180, +26% waves, -16% tput). The one fire has retired by
    // here, so this close holds nothing. The DECODE pipeline still closes
    // at its last submit — that half of iteration 62 is where the win is.
    prefill.close();

    let ttft_us = input
        .report_timing
        .then(|| run_start.elapsed().as_micros() as u64);
    if input.report_timing && honor_wait_for_start {
        session::send("t0");
    }
    let mut intertoken_us: Vec<u32> = Vec::new();
    let mut last_tick = run_start.elapsed();

    let wasm_delay = std::time::Duration::from_micros(input.wasm_delay_us);
    let mut generated: Vec<u32> = Vec::with_capacity(input.max_tokens);
    let mut emitted = 0usize; // sampler emissions counted (stop excluded)

    let mut stopped = stop_tokens.contains(&(g0 as u32));
    if !stopped {
        emitted += 1;
        generated.push(g0 as u32);
    }
    // Decode fires still allowed: the prefill sample already spent one of
    // the `max_tokens` sampler activations.
    let budget = input.max_tokens - 1;

    // ── 2. DECODE LOOP (1-wide, device loop-carried, depth-pipelined).
    if !stopped && budget > 0 {
        let depth = DEFAULT_RUNAHEAD_DEPTH;
        let tok_in = bx(Channel::from(vec![g0]).named("tok_in"));
        let out = bx(
            Channel::new([1], dtype::i32)
                .capacity(depth as u32)
                .named("out"),
        );

        let fwd: &'static ForwardPass<'static> = bx(ForwardPass::new());
        fwd.embed(tok_in, Tensor::constant(vec![0u32, 1u32]));
        // SDK-owned cursor: the prefill committed n tokens; this pass embeds
        // from position n and the generated prologue advances it 1/fire.
        fwd.attn_working_set(ws, n, max_pages);
        fwd.epilogue(move || {
            let t = reshape(
                sample(intrinsics::logits(), vocab, temperature, top_p, sampled_rng),
                [1],
            );
            tok_in.put(&t);
            out.put(&t);
        });

        let decode = Pipeline::new();
        let mut submitted = 0usize;
        let mut in_flight = 0usize;
        while in_flight < depth && submitted < budget {
            fwd.submit(&decode)
                .map_err(|e| format!("decode submit: {e}"))?;
            submitted += 1;
            in_flight += 1;
        }
        // Close at the LAST submit, not after the drain: the guest knows
        // "no further submissions" the moment the budget is spent, and
        // holding the signal through the tail drain makes the wave barrier
        // await a pipeline that will never submit again — pinning every
        // wave a finishing request overlaps.
        if submitted == budget {
            decode.close();
        }
        while in_flight > 0 {
            let t = out
                .take()
                .get::<i32>()
                .await
                .map_err(|e| format!("out.take: {e}"))?;
            in_flight -= 1;
            let Some(&t0) = t.first() else {
                return Err("out.take: empty tensor".into());
            };
            if stopped {
                continue; // drain a fire submitted before the stop landed
            }
            if stop_tokens.contains(&(t0 as u32)) {
                stopped = true;
                continue;
            }
            emitted += 1;
            generated.push(t0 as u32);
            if input.report_timing {
                let now = run_start.elapsed();
                intertoken_us.push((now - last_tick).as_micros() as u32);
                last_tick = now;
            }
            if input.wasm_delay_us > 0 {
                std::thread::sleep(wasm_delay);
            }
            if submitted < budget {
                fwd.submit(&decode)
                    .map_err(|e| format!("decode submit: {e}"))?;
                submitted += 1;
                in_flight += 1;
                if submitted == budget {
                    decode.close();
                }
            }
        }
        if submitted < budget {
            // Stop-token exit: the budget was never spent, so the in-loop
            // close never ran.
            decode.close();
        }
    }

    Ok(RunResult {
        num_prompt_tokens,
        num_output_tokens: emitted,
        tokens: generated,
        ttft_us,
        intertoken_us,
        prologue_us,
    })
}

#[inferlet::main]
async fn main(input: Input) -> Result<Output> {
    let main_start = std::time::Instant::now();
    let vocab = wit_model::output_vocab_size();
    // Real-driver metadata (Qwen3 page size / depth; inert on the mock).
    model::configure(vocab, 16, 28);

    let stop_tokens: Vec<u32> = if input.ignore_eos {
        Vec::new()
    } else {
        chat::stop_tokens()
    };

    let batch_len = input.prompt_tokens_batch.len().max(input.prompts.len());
    if batch_len > 0 {
        let mut prepared_prompt_tokens: Vec<Vec<u32>> = Vec::new();
        if input.wait_for_start {
            prepared_prompt_tokens.reserve(batch_len);
            if input.prompt_tokens_batch.is_empty() {
                for i in 0..batch_len {
                    let prompt = input
                        .prompts
                        .get(i)
                        .map(String::as_str)
                        .unwrap_or(input.prompt.as_str());
                    let mut pt = chat::system_user(&input.system, prompt);
                    pt.extend(chat::cue());
                    prepared_prompt_tokens.push(pt);
                }
            }
            session::send("ready");
            let _ = session::receive().await;
        }
        let mut request_prompt_tokens = Vec::with_capacity(batch_len);
        let mut request_output_tokens = Vec::with_capacity(batch_len);
        let mut first_tokens: Vec<u32> = Vec::new();
        let batch_concurrency = input
            .batch_concurrency
            .unwrap_or(batch_len)
            .clamp(1, batch_len);
        let mut offset = 0usize;
        while offset < batch_len {
            let end = (offset + batch_concurrency).min(batch_len);
            let futures = (offset..end).map(|i| {
                let prompt = input
                    .prompts
                    .get(i)
                    .map(String::as_str)
                    .unwrap_or(input.prompt.as_str());
                let prompt_tokens = if !prepared_prompt_tokens.is_empty() {
                    prepared_prompt_tokens.get(i).map(Vec::as_slice)
                } else {
                    input.prompt_tokens_batch.get(i).map(Vec::as_slice)
                };
                run_one(
                    &input,
                    prompt,
                    prompt_tokens,
                    &stop_tokens,
                    false,
                    0x51ed_0001u32.wrapping_add(i as u32),
                    None,
                )
            });
            for (j, result) in futures::future::join_all(futures)
                .await
                .into_iter()
                .enumerate()
            {
                let result = result?;
                if offset + j == 0 {
                    first_tokens = result.tokens.clone();
                }
                request_prompt_tokens.push(result.num_prompt_tokens);
                request_output_tokens.push(result.num_output_tokens);
            }
            offset = end;
        }
        let text = if input.return_text {
            wit_model::decode(&first_tokens).unwrap_or_default()
        } else {
            String::new()
        };
        return Ok(Output {
            num_prompt_tokens: request_prompt_tokens.iter().sum(),
            num_output_tokens: request_output_tokens.iter().sum(),
            text,
            token_ids: first_tokens,
            request_prompt_tokens,
            request_output_tokens,
            ttft_us: None,
            intertoken_us: Vec::new(),
            prologue_us: Vec::new(),
        });
    }

    let result = run_one(
        &input,
        &input.prompt,
        input.prompt_tokens.as_deref(),
        &stop_tokens,
        true,
        0x51ed_0000,
        Some(main_start.elapsed().as_micros() as u64),
    )
    .await?;
    let text = if input.return_text {
        wit_model::decode(&result.tokens).unwrap_or_default()
    } else {
        String::new()
    };

    Ok(Output {
        num_prompt_tokens: result.num_prompt_tokens,
        num_output_tokens: result.num_output_tokens,
        text,
        token_ids: result.tokens,
        request_prompt_tokens: Vec::new(),
        request_output_tokens: Vec::new(),
        ttft_us: result.ttft_us,
        intertoken_us: result.intertoken_us,
        prologue_us: result.prologue_us,
    })
}
