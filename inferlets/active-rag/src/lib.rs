//! Active retrieval-augmented generation (FLARE-style).
//!
//! Most RAG retrieves once, up front, from the *question*. That wastes a
//! lookup when the model already knows the answer, and misses the moment
//! mid-answer when it starts to guess. FLARE (Jiang et al., 2023,
//! "Active Retrieval Augmented Generation") instead lets the model retrieve
//! *on demand*, driven by its own confidence: generate a sentence, and if any
//! token in it was low-confidence, throw the sentence away, search the web
//! using that tentative sentence as the query, and regenerate it grounded in
//! what came back.
//!
//! This is a natural fit for Pie and awkward everywhere else. It needs three
//! things fused in one decode loop, all of which are inferlet host APIs:
//!
//!   1. **Token-level uncertainty** — an [`Entropy`] probe attached to every
//!      decode step reads the Shannon entropy of the next-token distribution
//!      straight from the forward pass. No logits round-trip to the client.
//!   2. **In-engine HTTP** — [`inferlet::http::fetch`] hits the Wikipedia
//!      search API from inside the engine, next to the KV cache, so a
//!      mid-generation retrieval is a local `await`, not a client round-trip.
//!   3. **Rewind + regenerate** — a low-confidence sentence is discarded and
//!      the answer-so-far is replayed into a fresh context alongside the new
//!      evidence, so generation resumes exactly where it paused.
//!
//! On vLLM / the OpenAI API this same loop means streaming logprobs to the
//! client, detecting the boundary there, pausing the stream, retrieving, and
//! re-priming the server with a hand-built prefix — several network hops per
//! sentence. Here it is one function.
//!
//! ## Why replay instead of `ctx.fork()` / KV truncation
//!
//! The rewind is done by rebuilding a fresh [`Context`] and replaying the
//! confirmed answer tokens after the generation cue. That is deliberate.
//! `Context::truncate` only reaches *working* pages — once a sentence spans a
//! committed page boundary it can't be rolled back through that API — and
//! `ctx.fork()` currently corrupts KV pages on the Vulkan backend
//! (pie-project/pie#418). Replaying confirmed text into a new context is the
//! backend-portable rollback: it works on CUDA, Metal, and Vulkan alike. A
//! zero-copy snapshot variant is possible on backends where fork is sound;
//! see the README.

use inferlet::{
    Context, Result,
    chat,
    model::Model,
    runtime,
    sample::{Entropy, Sampler},
};
use serde::Deserialize;

#[derive(Deserialize)]
struct Input {
    #[serde(default = "default_question")]
    question: String,
    #[serde(default = "default_threshold")]
    threshold: f32,
    #[serde(default = "default_max_tokens")]
    max_tokens: usize,
    #[serde(default = "default_max_retrievals")]
    max_retrievals: usize,
    #[serde(default)]
    baseline: bool,
}

fn default_question() -> String {
    // Single-hop and entity-named: a small model is genuinely uncertain about
    // the birthplace (Qwen3-0.6B guesses "London"), but because the entity is
    // in the tentative sentence, the retrieval query lands on the right article
    // and the evidence corrects the answer to "Canada". Multi-hop questions
    // where the key entity is *unknown* to the model retrieve less reliably —
    // it can't search for a name it hasn't guessed.
    "In which country was the film director James Cameron born?".to_string()
}
fn default_threshold() -> f32 { 2.0 }
fn default_max_tokens() -> usize { 256 }
fn default_max_retrievals() -> usize { 4 }

#[inferlet::main]
async fn main(input: Input) -> Result<String> {
    let models = runtime::models();
    let model = Model::load(models.first().ok_or("No models available")?)?;
    let tokenizer = model.tokenizer();
    let stop = chat::stop_tokens(&model);

    // Deterministic greedy decoding. `top_p` with temperature 0 lowers to the
    // same host call as argmax, but (unlike `Sampler::Argmax`) it does *not*
    // enable system speculation — so every step yields exactly one token and
    // one entropy value, keeping uncertainty attributable to that token.
    let sampler = Sampler::top_p(0.0, 1.0);

    // Evidence gathered so far (Wikipedia snippets), injected into the prompt.
    let mut retrieved: Vec<String> = Vec::new();
    // Confirmed answer tokens — replayed after the cue on every rebuild.
    let mut confirmed: Vec<u32> = Vec::new();
    // Queries already issued — so a sentence that stays uncertain after its
    // evidence lands isn't searched for over and over.
    let mut used_queries: Vec<String> = Vec::new();
    let mut retrievals = 0usize;

    // Each `'round` rebuilds the context (prompt + evidence + confirmed
    // answer) and generates forward. A confident sentence extends `confirmed`
    // and we keep going on the same context; a low-confidence sentence
    // triggers a retrieval and restarts the round with the new evidence.
    'round: loop {
        let remaining = input.max_tokens.saturating_sub(confirmed.len());
        if remaining == 0 {
            break;
        }

        let mut ctx = Context::new(&model)?;
        ctx.system(&system_prompt(&retrieved))
            .user(&input.question)
            .cue();
        if !confirmed.is_empty() {
            // Replay the confirmed answer as the start of the assistant turn,
            // so generation resumes mid-answer with the KV cache warm.
            ctx.append(&confirmed);
        }
        // Do NOT flush here: `generate()` drains the buffered prompt (and the
        // replayed answer) as the first step's input and samples the next
        // token at the final position. Flushing first would leave the
        // generator with no pending input, and it would halt immediately.

        let mut generator = ctx.generate(sampler.clone()).max_tokens(remaining).stop(&stop);
        let ent = generator.probe_each_step(0, Entropy);

        let mut sentence: Vec<u32> = Vec::new();
        let mut sentence_max_ent = 0.0f32;

        while let Some(step) = generator.next()? {
            let out = step.execute().await?;
            let e = out.entropy(ent).unwrap_or(0.0);
            sentence_max_ent = sentence_max_ent.max(e);
            sentence.extend_from_slice(&out.tokens);

            let sentence_text = tokenizer.decode(&sentence).unwrap_or_default();
            // Work on the *answer* text only: while the model is inside a
            // `<think>` block this is empty, so we neither retrieve nor close a
            // sentence on the model's private reasoning.
            let visible = visible_answer(&sentence_text);
            if !ends_sentence(visible) {
                continue;
            }

            let uncertain = !input.baseline
                && sentence_max_ent > input.threshold
                && retrievals < input.max_retrievals;

            if uncertain {
                let query = truncate_query(visible.trim()).to_string();
                if used_queries.contains(&query) {
                    // This same uncertain sentence was already searched; its
                    // evidence didn't lower the model's uncertainty. Searching
                    // again would just loop — accept it and move on.
                    println!("[retrieve] repeat query, accepting ungrounded: {:?}", query);
                } else {
                    println!(
                        "[retrieve] uncertain sentence (H_max={:.2} nats > {:.2}); searching: {:?}",
                        sentence_max_ent, input.threshold, query
                    );
                    let snippets = wiki_search(&query).await?;
                    used_queries.push(query);
                    if !snippets.is_empty() {
                        for s in &snippets {
                            println!("[evidence] {}", s);
                        }
                        retrieved.extend(snippets);
                        retrievals += 1;
                        // Discard the tentative sentence and regenerate it
                        // grounded in the evidence we just pulled.
                        continue 'round;
                    }
                    // No results — accept the sentence rather than loop forever.
                    println!("[retrieve] no results; accepting sentence ungrounded");
                }
            }

            // Accept the sentence and continue on the same context.
            confirmed.extend_from_slice(&sentence);
            sentence.clear();
            sentence_max_ent = 0.0;
        }

        // Generation halted (stop token / budget). Keep any trailing partial
        // sentence and finish.
        confirmed.extend_from_slice(&sentence);
        break;
    }

    let answer = tokenizer.decode(&confirmed).unwrap_or_default();
    println!(
        "[done] {} retrieval(s), {} answer tokens",
        retrievals,
        confirmed.len()
    );
    Ok(strip_think(&answer).trim().to_string())
}

/// Drop a leading `<think>…</think>` reasoning block if the model emitted one.
/// With thinking disabled (see [`system_prompt`]) this is usually empty, but a
/// residual block would otherwise clutter the returned answer.
fn strip_think(s: &str) -> String {
    match (s.find("<think>"), s.find("</think>")) {
        (Some(_), Some(end)) => s[end + "</think>".len()..].to_string(),
        _ => s.to_string(),
    }
}

/// The visible answer portion of a generated span, excluding any reasoning
/// block. Returns `""` while a `<think>` block is still open (unclosed), so the
/// confidence/retrieval logic never fires on the model's private scratch-work.
fn visible_answer(s: &str) -> &str {
    match (s.find("<think>"), s.find("</think>")) {
        // Closed reasoning block: everything after it is the answer.
        (_, Some(end)) => &s[end + "</think>".len()..],
        // Reasoning block still open: no answer text yet.
        (Some(_), None) => "",
        // No reasoning block at all.
        (None, None) => s,
    }
}

/// Build the system prompt, folding in any retrieved evidence.
fn system_prompt(retrieved: &[String]) -> String {
    let mut s = String::from(
        // `/no_think` is Qwen3's soft switch to skip its private reasoning
        // block. It keeps active retrieval focused on the *answer's* factual
        // claims rather than the model's exploratory scratch-work (which is
        // legitimately high-entropy and would trigger useless searches). The
        // token is inert on models that don't recognize it.
        "/no_think\n\
         You are a precise, factual assistant. Answer the question directly. \
         If reference information is provided, rely on it and do not contradict it.",
    );
    if !retrieved.is_empty() {
        s.push_str("\n\nReference information:\n");
        for (i, r) in retrieved.iter().enumerate() {
            s.push_str(&format!("[{}] {}\n", i + 1, r));
        }
    }
    s
}

/// True once `text` looks like it ends a sentence: terminal punctuation (or a
/// newline) after enough content that we aren't tripping on an abbreviation
/// at the very start.
fn ends_sentence(text: &str) -> bool {
    let trimmed = text.trim_end();
    if trimmed.chars().count() < 12 {
        return false;
    }
    if text.ends_with('\n') {
        return true;
    }
    matches!(trimmed.chars().last(), Some('.') | Some('!') | Some('?'))
}

/// Keep retrieval queries short — the tentative sentence can be long, and the
/// search API only needs the salient phrase.
fn truncate_query(q: &str) -> &str {
    const MAX: usize = 200;
    if q.len() <= MAX {
        return q;
    }
    match q.char_indices().nth(MAX) {
        Some((byte_idx, _)) => &q[..byte_idx],
        None => q,
    }
}

/// Search Wikipedia and return up to two `Title: intro` strings.
///
/// Uses the MediaWiki `extracts` prop with a `search` generator, so a single
/// GET both finds the best-matching articles *and* returns each one's plain-text
/// intro — the factual lead paragraph (who/what/when/where), not a keyword-match
/// fragment. That distinction matters: search snippets often omit the very fact
/// the answer needs, whereas the intro reliably carries dates and places.
/// `inferlet::http::fetch` supplies the `User-Agent` Wikimedia requires and
/// follows redirects.
async fn wiki_search(query: &str) -> Result<Vec<String>> {
    let url = format!(
        "https://en.wikipedia.org/w/api.php?action=query&format=json\
         &prop=extracts&exintro=1&explaintext=1&exsentences=3\
         &generator=search&gsrsearch={}&gsrlimit=2",
        percent_encode(query)
    );
    let bytes = inferlet::http::fetch(&url).await?;
    let json: serde_json::Value =
        serde_json::from_slice(&bytes).map_err(|e| format!("wiki json: {e}"))?;

    // `query.pages` is an object keyed by page id; each value has `title`,
    // `extract`, and a generator `index` giving search rank.
    let mut ranked: Vec<(i64, String)> = Vec::new();
    if let Some(pages) = json["query"]["pages"].as_object() {
        for page in pages.values() {
            let title = page["title"].as_str().unwrap_or("");
            let extract = page["extract"].as_str().unwrap_or("").trim();
            let index = page["index"].as_i64().unwrap_or(i64::MAX);
            if !title.is_empty() && !extract.is_empty() {
                ranked.push((index, format!("{title}: {}", collapse_ws(extract))));
            }
        }
    }
    ranked.sort_by_key(|(i, _)| *i);
    Ok(ranked.into_iter().map(|(_, s)| s).collect())
}

/// Collapse runs of whitespace (incl. newlines) into single spaces.
fn collapse_ws(s: &str) -> String {
    s.split_whitespace().collect::<Vec<_>>().join(" ")
}

/// Percent-encode a query string for use in a URL query parameter.
fn percent_encode(s: &str) -> String {
    let mut out = String::with_capacity(s.len() * 3);
    for &b in s.as_bytes() {
        match b {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'_' | b'.' | b'~' => {
                out.push(b as char)
            }
            _ => out.push_str(&format!("%{:02X}", b)),
        }
    }
    out
}

