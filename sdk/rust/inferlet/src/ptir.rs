//! `inferlet::ptir` — the author-facing PTIR bridge over the WIT `ptir` surface.
//!
//! This is the only home of the overview §3/§5 author surface
//! (`ForwardPass`/`Pipeline`/`WorkingSet`/`Channel`). It wraps the WIT
//! resources (`channel`, `forward-pass`, `kv-working-set`, `pipeline`) and
//! drives the neutral [`Builder`](ptir_dsl::Builder) from the `ptir-dsl`
//! crate: the author writes stage closures + port bindings, the bridge lowers
//! them to the canonical PTIR container, orders the WIT channel handles by the
//! builder↔bridge contract
//! ([`Traced::channel_order`](ptir_dsl::Traced::channel_order)), and calls
//! `forward-pass.new` (which binds against the model — the guest does not bind,
//! D6). Program identity, dedup, and validation happen host-side inside
//! `forward-pass.new`/`forward-pass.submit`.
//!
//! A [`Channel`] owns BOTH sides: the `ptir-dsl` trace declaration (its `take`/
//! `put`/`read` record ops inside a stage closure, and host `put`s record the
//! host-role endpoint) and the WIT `channel` resource (the host transport). The
//! two are constructed from the same `(shape, dtype, capacity)` so the decl
//! validates against the container by construction.

use std::cell::RefCell;
use std::collections::HashMap;
use std::rc::Rc;

use ptir_dsl::builder::{Builder, PortInput};
use ptir_dsl::channel::PutValue;
use ptir_dsl::value::{Arg, ConstData};
use ptir_dsl::{
    AsTensor, Channel as DslChannel, DType, IntoConst, IntoPut, IntoShape, Port, Shape, Stage,
    Tensor,
};

use crate::pie::inferlet::forward as wit;
use crate::pie::inferlet::pipeline as wit_pipeline;
use crate::pie::inferlet::types::Dtype as WitDtype;
use crate::working_set::{KvWorkingSet, PageRange};

pub use ptir_dsl::intrinsics;

// Re-export the eDSL vocabulary so an author writes stage closures with a single
// `use inferlet::ptir::prelude::*;` (mirrors the old `ptir::prelude`).
pub use ptir_dsl::{DType as Dtype, model};
pub use ptir_dsl::{
    add, and, broadcast, cast, causal_mask, cummass_le, cumprod, cumsum, div, dtype, entropy,
    entropy_from_logprobs, eq, exp, gather, gather_row, ge, gt, gumbel, gumbel_max, iota, l2norm,
    le, log, log_softmax, lt, mask_apply, masked_argmax, matmul, max_elem, min_elem, mul, ne, neg,
    not, nucleus_sample, or, pivot_threshold, prob_ge, rank_le, reduce_argmax, reduce_max,
    reduce_min, reduce_sum, rem, reshape, rng, row_membership, scalar_gather, scatter_add,
    scatter_set, select, sink_window_mask, sliding_window_mask, softmax, sub, top_k, transpose,
};

// ---------------------------------------------------------------------------
// gid -> WIT channel registry
// ---------------------------------------------------------------------------
//
// A stage trace interns channels and yields dense channel ids keyed by the
// dsl channel's gid; `forward-pass.new` wants the WIT handles in that dense
// order. Every channel the author can reference is created via `Channel::new`/
// `from`/`seeded`, so registering (gid -> Rc<wit::Channel>) at construction
// lets a `ForwardPass` resolve each `Traced.channel_order` entry. Inferlets are
// single-threaded (wasm), so a thread-local registry is sound.

thread_local! {
    static WIT_CHANNELS: RefCell<HashMap<u64, Rc<wit::Channel>>> = RefCell::new(HashMap::new());
}

fn register_channel(gid: u64, wit: Rc<wit::Channel>) {
    WIT_CHANNELS.with(|m| {
        m.borrow_mut().insert(gid, wit);
    });
}

fn lookup_channel(gid: u64) -> Option<Rc<wit::Channel>> {
    WIT_CHANNELS.with(|m| m.borrow().get(&gid).cloned())
}

fn to_wit_dtype(d: DType) -> WitDtype {
    match d {
        DType::F32 => WitDtype::F32,
        DType::I32 => WitDtype::I32,
        DType::U32 => WitDtype::U32,
        DType::Bool => WitDtype::Bool,
    }
}

fn dims_of(shape: Shape) -> Vec<u32> {
    shape.dims().to_vec()
}

// ---------------------------------------------------------------------------
// Channel
// ---------------------------------------------------------------------------

/// F8 eager descriptor claim: record the port's endpoint claim on the shared
/// channel state AT PASS CONSTRUCTION (not at first-submit build), so a
/// channel consumed by a later-constructed sibling pass is visible to every
/// pass's host-role derivation. Cross-pass handoffs therefore need only
/// construction order — build every pass sharing a channel before the first
/// submit that touches it — and no annotation. `bound()` binds with
/// `Builder::bind_port_recorded` so the claim is not double-counted.
fn claim_port(port: Port, ch: &Channel) -> DslChannel {
    let dsl = ch.dsl();
    dsl.note_desc_claim(port.consumes());
    dsl
}

/// A GPU-resident bounded queue (overview §1). Owns the `ptir-dsl` trace
/// declaration and the WIT `channel` resource. In a stage closure `take`/`read`/
/// `put` record IR ops; on the host `put` stages a value (seed / host-writer
/// cell) and `Taken::get().await`/`Taken::bytes().await` materialize a committed value.
/// A registry-backed COPY TOKEN (F9): the channel's shared state (DSL trace
/// state + WIT handle) lives in thread-local registries keyed by gid, and
/// this token holds only the gid plus immutable metadata. Stage closures
/// capture tokens by value, so closures are `'static`, [`ForwardPass`] has
/// no lifetime parameter, and inferlets need no `Box::leak` to satisfy it.
/// Handle lifetime is owned by the registries — which is what makes an
/// explicit endpoint release at finish/close-settle possible later (the W2
/// endpoint-release follow-up; flagged, not implemented).
#[derive(Clone, Copy)]
pub struct Channel {
    gid: u64,
    shape: Shape,
    dtype: DType,
}

/// Default number of decode fires kept submitted ahead of host consumption.
/// Matches the engine scheduler's run-ahead depth (`MAX_IN_FLIGHT` in
/// quorum.rs) so a single pipeline can keep every scheduler wave slot fed.
pub const DEFAULT_RUNAHEAD_DEPTH: usize = 2;

/// In-band validity sentinel: a token slot holding `-1` does not exist —
/// it embeds nothing, appends no KV, and advances no position. Envelope
/// shapes stay fixed while `-1` decides which slots are real (shape decides
/// slots, `-1` decides existence, loop-carry decides position).
pub const TOKEN_PAD: i32 = -1;

/// Pad a token window to its fixed envelope with [`TOKEN_PAD`] sentinels.
///
/// Every fire of an envelope-shaped pass must supply exactly the envelope's
/// slot count; the sentinel slots ride along as non-existent. Panics if the
/// window is larger than the envelope — that is a programming error, not a
/// runtime condition.
pub fn pad_tokens(tokens: &[u32], envelope: usize) -> Vec<i32> {
    assert!(
        tokens.len() <= envelope,
        "window of {} tokens exceeds its envelope of {envelope}",
        tokens.len(),
    );
    tokens
        .iter()
        .map(|&token| token as i32)
        .chain(std::iter::repeat(TOKEN_PAD))
        .take(envelope)
        .collect()
}

/// Recover the live tokens from an envelope read back from the device,
/// dropping every [`TOKEN_PAD`] slot (interior or trailing).
pub fn unpad_tokens(window: &[i32]) -> Vec<u32> {
    window
        .iter()
        .filter(|&&token| token != TOKEN_PAD)
        .map(|&token| token as u32)
        .collect()
}

impl Channel {
    /// `Channel::new([shape], dtype)` at capacity 1 (overview §1).
    pub fn new(shape: impl IntoShape, dtype: DType) -> Channel {
        Channel::build(shape.into_shape(), dtype, 1, false)
    }

    /// An initially empty channel whose producer is the host.
    ///
    /// Unlike [`Channel::new`], this declares the host-writer endpoint before
    /// the first value is available, so a consuming pass may be submitted
    /// run-ahead and receive the value later.
    pub fn writer(shape: impl IntoShape, dtype: DType) -> Channel {
        let channel = Channel::build(shape.into_shape(), dtype, 1, false);
        channel.dsl().note_host_put();
        channel
    }

    /// The registry-resolved DSL trace state (panics on an unregistered
    /// token — construction always registers, so that is a frontend bug).
    fn dsl(&self) -> DslChannel {
        DslChannel::by_gid(self.gid).expect("channel token resolves in the DSL registry")
    }

    /// The registry-resolved WIT handle.
    fn wit(&self) -> Rc<wit::Channel> {
        lookup_channel(self.gid).expect("channel token resolves in the WIT registry")
    }

    /// Widen the ring to `n` cells (deeper run-ahead).
    pub fn capacity(self, n: u32) -> Channel {
        let dsl = self.dsl().capacity(n);
        let wit = Rc::new(wit::Channel::new(
            &dims_of(self.shape),
            to_wit_dtype(self.dtype),
            n,
        ));
        register_channel(dsl.gid(), wit);
        self
    }

    /// Name the channel (improves trace-error messages).
    pub fn named(self, name: &str) -> Channel {
        let _ = self.dsl().named(name);
        self
    }

    /// `Channel::from(v)` — a channel seeded full with the per-instance value
    /// `v` (overview §1). The seed is instance data (D2): it rides the WIT
    /// channel as a pre-submit `put`, never the container.
    pub fn from(v: impl IntoConst) -> Channel {
        let data: ConstData = v.into_const();
        let ch = Channel::build(data.shape, data.dtype, 1, true);
        ch.wit()
            .put(&data.bytes)
            .expect("stage seed on a fresh channel");
        ch
    }

    /// A seeded channel of a given shape whose seed value is supplied at
    /// instantiation (device loop-carried multi-dim channels, D2).
    pub fn seeded(shape: impl IntoShape, dtype: DType) -> Channel {
        Channel::build(shape.into_shape(), dtype, 1, true)
    }

    /// `Channel::from_shaped([shape], v)` — like [`from`], but reinterprets the
    /// flat seed `v` with the explicit multi-dim `shape` (element counts must
    /// match). `IntoConst` only produces flat 1-D seeds, so use this for a
    /// concrete multi-dim seed (e.g. a `[B, POOL]` bool attention mask) that
    /// downstream ops type against as rank-2.
    pub fn from_shaped(shape: impl IntoShape, v: impl IntoConst) -> Channel {
        let data: ConstData = v.into_const();
        let shape = shape.into_shape();
        assert_eq!(
            shape.numel(),
            data.shape.numel(),
            "from_shaped: element count mismatch"
        );
        let ch = Channel::build(shape, data.dtype, 1, true);
        ch.wit()
            .put(&data.bytes)
            .expect("stage seed on a fresh channel");
        ch
    }

    fn build(shape: Shape, dtype: DType, capacity: u32, seeded: bool) -> Channel {
        let dsl = if seeded {
            DslChannel::seeded(shape, dtype)
        } else {
            DslChannel::new(shape, dtype)
        };
        let dsl = if capacity != 1 {
            dsl.capacity(capacity)
        } else {
            dsl
        };
        let wit = Rc::new(wit::Channel::new(
            &dims_of(shape),
            to_wit_dtype(dtype),
            capacity,
        ));
        let gid = dsl.gid();
        register_channel(gid, wit);
        Channel { gid, shape, dtype }
    }

    pub fn dtype(&self) -> DType {
        self.dtype
    }
    pub fn shape(&self) -> Shape {
        self.shape
    }

    /// `take()` — consume a cell. In a stage closure: records a `ChanTake` and
    /// yields an in-program value ([`AsTensor`]). On the host: [`Taken::get`]
    /// awaits the committed value (awaits until a fire fills it; poison ⇒
    /// `Err`).
    pub fn take(&self) -> Taken {
        Taken {
            dsl: self.dsl().take(),
            wit: self.wit(),
            mode: TakenMode::Take,
            dtype: self.dtype,
        }
    }

    /// `read()` — peek a cell (leaves it full). Same dual as [`take`](Self::take).
    pub fn read(&self) -> Taken {
        Taken {
            dsl: self.dsl().read(),
            wit: self.wit(),
            mode: TakenMode::Read,
            dtype: self.dtype,
        }
    }

    /// `put(v)` — in a stage closure `v` is an in-program [`Tensor`] (device
    /// side, records a `ChanPut`); on the host `v` is data (staged on the WIT
    /// channel as the next cell / a seed, and the host-writer endpoint is
    /// recorded on the trace side for host-role derivation). Fire-and-forget
    /// (D1: staged puts coalesce into the next submit); a fire that fails
    /// surfaces downstream as poison at [`Taken::get`]/[`Taken::bytes`].
    pub fn put(&self, v: impl IntoPut) {
        match v.into_put() {
            PutValue::Tensor(t) => {
                self.dsl().put(t);
            }
            PutValue::Data(data) => {
                self.dsl().note_host_put();
                let _ = self.wit().put(&data.bytes);
            }
        }
    }
}

/// The result of [`Channel::take`]/[`Channel::read`]. In a stage closure it is
/// an in-program value (via [`AsTensor`]); on the host [`get`](Self::get) /
/// [`bytes`](Self::bytes) await the committed value.
pub struct Taken {
    dsl: ptir_dsl::Taken,
    wit: Rc<wit::Channel>,
    mode: TakenMode,
    dtype: DType,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
enum TakenMode {
    Take,
    Read,
}

impl Taken {
    /// The in-program [`Tensor`] (panics on a host take — a frontend bug).
    pub fn tensor(self) -> Tensor {
        self.dsl.tensor()
    }

    /// Materialize the committed value to the host as raw little-endian bytes.
    /// Awaits in-flight fires; a poisoned channel returns `Err`.
    pub async fn bytes(self) -> Result<Vec<u8>, String> {
        match self.mode {
            TakenMode::Take => self.wit.take().await,
            TakenMode::Read => self.wit.read().await,
        }
    }

    /// Materialize the committed value to the host, decoded to `T`.
    pub async fn get<T: HostElem>(self) -> Result<Vec<T>, String> {
        let raw = self.bytes().await?;
        let _ = self.dtype;
        Ok(T::decode(&raw))
    }
}

impl AsTensor for Taken {
    fn to_arg(&self) -> Arg {
        self.dsl.to_arg()
    }
}
impl AsTensor for &Taken {
    fn to_arg(&self) -> Arg {
        (*self).to_arg()
    }
}

/// A host-readable element type (little-endian, 4 bytes/elem; `bool` is 1 byte).
pub trait HostElem: Copy {
    fn decode(raw: &[u8]) -> Vec<Self>;
}
impl HostElem for i32 {
    fn decode(raw: &[u8]) -> Vec<i32> {
        raw.chunks_exact(4)
            .map(|c| i32::from_le_bytes([c[0], c[1], c[2], c[3]]))
            .collect()
    }
}
impl HostElem for u32 {
    fn decode(raw: &[u8]) -> Vec<u32> {
        raw.chunks_exact(4)
            .map(|c| u32::from_le_bytes([c[0], c[1], c[2], c[3]]))
            .collect()
    }
}
impl HostElem for f32 {
    fn decode(raw: &[u8]) -> Vec<f32> {
        raw.chunks_exact(4)
            .map(|c| f32::from_le_bytes([c[0], c[1], c[2], c[3]]))
            .collect()
    }
}

// ---------------------------------------------------------------------------
// WorkingSet
// ---------------------------------------------------------------------------

/// The attention working set (overview §5.2) — a logical page address space
/// over the runtime's KV mapping trie (kv_refact.md). Wraps the WIT
/// `kv-working-set`. Every page reference on this surface is a
/// WorkingSet-RELATIVE index (never a physical page id); the runtime
/// translates at the kernel through the working set's flattened table.
/// `reserve` is purely logical — no memory is held until a forward writes.
pub struct WorkingSet {
    kv: Rc<KvWorkingSet>,
}

impl WorkingSet {
    pub fn new() -> WorkingSet {
        WorkingSet {
            kv: Rc::new(KvWorkingSet::new()),
        }
    }

    /// Tokens per KV page for this working set's model.
    pub fn page_size(&self) -> u32 {
        self.kv.page_size()
    }

    /// Current logical extent in pages, including reserved-but-unwritten space.
    pub fn page_len(&self) -> u32 {
        self.kv.page_len()
    }

    /// Extend the logical address space by `pages`; returns the granted index
    /// range. Purely logical (physical pages are allocated only when a
    /// forward writes them). The grant is per-instance data that flows
    /// through a channel (`fresh.put(ws.reserve(B)?)`), never a trace
    /// constant (D2).
    pub fn reserve(&self, pages: u32) -> Result<PageGrant, String> {
        let range = self.kv.reserve(pages)?;
        Ok(PageGrant {
            start: range.start,
            ids: (range.start..range.start + range.len).collect(),
        })
    }

    /// Remove `ranges` (pre-discard indexes, applied atomically), ordered on
    /// `on`. Suffix indexes shift down — publish new PTIR geometry after. A
    /// shared-path interior range errs (growth-boundary invariant).
    pub fn discard(&self, on: &Pipeline, ranges: &[PageRange]) -> Result<(), String> {
        self.kv.discard(&on.wit, ranges)
    }

    /// O(1) copy-on-write child over the complete logical address space,
    /// ordered on `on` — the branching primitive (beam/MCTS/self-correct).
    pub fn fork(&self, on: &Pipeline) -> Result<WorkingSet, String> {
        Ok(WorkingSet {
            kv: Rc::new(self.kv.fork(&on.wit)?),
        })
    }

    /// Structurally shared child over `[start, start+len)`, rebased to page
    /// zero in the child, ordered on `on`.
    pub fn slice(&self, on: &Pipeline, start: u32, len: u32) -> Result<WorkingSet, String> {
        let child = self.kv.slice(&on.wit, PageRange { start, len })?;
        Ok(WorkingSet { kv: Rc::new(child) })
    }

    /// Ordered KV cell move within this working set (Design-B lazy KV
    /// compaction): move `n` token cells, for ALL layers, from
    /// (`src_page_ids[i]`, `src_tok_idx[i]`) to (`dst_page_ids[i]`,
    /// `dst_tok_idx[i]`); the four lists are parallel. Page ids are
    /// WorkingSet-relative indexes; token indices are in-page offsets. Rides
    /// the same run-ahead FIFO as submits on `on` (ordered after prior fires'
    /// writes, before later fires' reads — no barrier). The caller guarantees
    /// disjoint src/dst spans and computes the post-move layout itself.
    pub fn copy_into(
        &self,
        on: &Pipeline,
        dst_page_ids: &[u32],
        dst_tok_idx: &[u32],
        src_page_ids: &[u32],
        src_tok_idx: &[u32],
    ) -> Result<(), String> {
        self.kv.copy_into(
            &on.wit,
            dst_page_ids,
            dst_tok_idx,
            src_page_ids,
            src_tok_idx,
        )
    }
}

impl Default for WorkingSet {
    fn default() -> Self {
        WorkingSet::new()
    }
}

/// A grant of fresh logical page indexes from [`WorkingSet::reserve`] —
/// per-instance data (D2). Puttable into a channel.
pub struct PageGrant {
    start: u32,
    ids: Vec<u32>,
}

impl PageGrant {
    /// First granted index.
    pub fn start(&self) -> u32 {
        self.start
    }

    /// The granted WorkingSet-relative page indexes (contiguous).
    pub fn ids(&self) -> &[u32] {
        &self.ids
    }

    /// The grant as a WIT `page-range` (e.g. to `discard` it later).
    pub fn range(&self) -> PageRange {
        PageRange {
            start: self.start,
            len: self.ids.len() as u32,
        }
    }
}

impl IntoPut for PageGrant {
    fn into_put(self) -> PutValue {
        PutValue::Data(self.ids.into_const())
    }
}

// ---------------------------------------------------------------------------
// RsWorkingSet
// ---------------------------------------------------------------------------

/// The runtime's recurrent-state slots for hybrid / linear-attention models
/// (GDN, Mamba2). Wraps the WIT `rs-working-set`. Bind via
/// [`ForwardPass::set_rs_working_sets`] for models whose
/// `model::rs_state_size()` is nonzero; pure-attention models bind none.
pub struct RsWorkingSet {
    rs: Rc<crate::working_set::RsWorkingSet>,
}

impl RsWorkingSet {
    pub fn new() -> RsWorkingSet {
        RsWorkingSet {
            rs: Rc::new(crate::working_set::RsWorkingSet::new()),
        }
    }

    /// Size in bytes of one folded recurrent-state object for this model.
    pub fn state_size(&self) -> u64 {
        self.rs.state_size()
    }

    /// Current number of buffered page slots.
    pub fn buffer_size(&self) -> u32 {
        self.rs.buffer_size()
    }

    /// Tokens per buffered RS page for this working set's model/driver.
    pub fn buffer_page_size(&self) -> u32 {
        self.rs.buffer_page_size()
    }

    /// Copy-on-write child sharing the current folded state and buffered
    /// suffix, ordered on `on`.
    pub fn fork(&self, on: &Pipeline) -> Result<RsWorkingSet, String> {
        Ok(RsWorkingSet {
            rs: Rc::new(self.rs.fork(&on.wit)?),
        })
    }
}

impl Default for RsWorkingSet {
    fn default() -> Self {
        RsWorkingSet::new()
    }
}

// ---------------------------------------------------------------------------
// ForwardPass
// ---------------------------------------------------------------------------

/// A descriptor-port binding staged on the [`ForwardPass`] until submit.
enum PortSpec {
    Channel(Port, DslChannel),
    Const(Port, Tensor),
}

type StageClosure = Box<dyn Fn()>;

/// The forward pass (overview §5). Attach descriptor ports + stage closures,
/// submit through a [`Pipeline`]. On first submit the bridge drives the builder,
/// lowers to the container, and calls `forward-pass.new`; the bound WIT resource
/// is memoized. The lifetime lets stage closures borrow the channels they touch.
pub struct ForwardPass {
    inner: RefCell<ForwardInner>,
}

struct ForwardInner {
    ports: Vec<PortSpec>,
    stages: Vec<(Stage, StageClosure)>,
    auto_geometry: Option<AutoGeometry>,
    pending_geometry: Option<PendingGeometry>,
    embed_lanes: Option<u32>,
    embed_seeded: bool,
    working_sets: Vec<Rc<KvWorkingSet>>,
    rs_working_sets: Vec<Rc<crate::working_set::RsWorkingSet>>,
    bound: Option<Rc<wit::ForwardPass>>,
}

struct PendingGeometry {
    len: DslChannel,
    /// SDK-owned cursor: the generated prologue takes the cursor and puts
    /// it back advanced by the window's live token count. Author-owned
    /// cursors are only peeked — the author's stages advance (or rewind)
    /// them.
    owned_cursor: bool,
    page_count: u32,
    page_size: u32,
}

struct AutoGeometry {
    tokens: DslChannel,
    len: DslChannel,
    owned_cursor: bool,
    per_token_lanes: bool,
    positions: DslChannel,
    pages: DslChannel,
    page_indptr: DslChannel,
    kv_len: DslChannel,
    w_slot: DslChannel,
    w_off: DslChannel,
    token_count: u32,
    page_count: u32,
    page_size: u32,
    token_dtype: DType,
}

impl AutoGeometry {
    fn trace(&self) {
        self.positions.take();
        self.pages.take();
        self.page_indptr.take();
        self.kv_len.take();
        self.w_slot.take();
        self.w_off.take();

        let tokens = self.tokens.read().tensor();
        let base_len = if self.owned_cursor {
            self.len.take().tensor()
        } else {
            self.len.read().tensor()
        };
        let sentinel = match self.token_dtype {
            DType::I32 => Tensor::constant(-1i32),
            DType::U32 => Tensor::constant(u32::MAX),
            _ => unreachable!("embed tokens are integer"),
        };
        let valid = ne(&tokens, &sentinel);
        let valid_u32 = cast(&valid, DType::U32);
        // Exclusive prefix-sum of validity via the F32 scan: exact only while
        // the running count stays below 2^24 (f32 integer precision). Token
        // envelopes are bounded far under that; an integer scan op would lift
        // the bound if envelopes ever grow past it.
        let valid_f32 = cast(&valid, DType::F32);
        let rank = cast(sub(cumsum(&valid_f32), &valid_f32), DType::U32);
        let base = broadcast(&base_len, [self.token_count]);
        let positions = add(&base, &rank);
        let write_len = add(&positions, &valid_u32);
        let committed = cast(reduce_sum(&valid_f32), DType::U32);
        let final_len = add(&base_len, reshape(&committed, [1]));
        let (page_indptr, pages, kv_len) = if self.per_token_lanes {
            let page_counts = div(add(&write_len, self.page_size - 1), self.page_size);
            let cumulative_pages = cast(cumsum(cast(&page_counts, DType::F32)), DType::U32);
            (
                scatter_set(
                    Tensor::constant(vec![0u32; self.token_count as usize + 1]),
                    add(iota(self.token_count), 1u32),
                    cumulative_pages,
                ),
                broadcast(
                    reshape(iota(self.page_count), [1, self.page_count]),
                    [self.token_count, self.page_count],
                ),
                write_len,
            )
        } else {
            let page_count = div(add(&final_len, self.page_size - 1), self.page_size);
            (
                scatter_set(
                    Tensor::constant(vec![0u32; 2]),
                    add(iota(1), 1u32),
                    &page_count,
                ),
                reshape(iota(self.page_count), [1, self.page_count]),
                final_len.clone(),
            )
        };

        self.positions.put(positions);
        self.pages.put(pages);
        self.page_indptr.put(page_indptr);
        self.kv_len.put(&kv_len);
        self.w_slot.put(div(add(&base, &rank), self.page_size));
        self.w_off.put(rem(add(base, rank), self.page_size));
        if self.owned_cursor {
            // Advance the cursor by the window's LIVE token count (`-1`
            // slots do not exist and advance nothing). Authors that need a
            // different advance — e.g. speculative decoding rewinding over
            // rejected drafts — own the cursor via
            // `attn_working_set_cursor` instead.
            self.len.put(final_len);
        }
    }
}

impl ForwardInner {
    fn materialize_geometry(&mut self) {
        let Some(pending) = self.pending_geometry.take() else {
            return;
        };
        // Author-bound geometry ports conflict with the generated family —
        // a silent rewrite here cost real debugging time, so it is a trace
        // error now. Authors with their own geometry bind the full family
        // and use `attn_working_set_explicit`.
        for spec in &self.ports {
            let (port, channel_bound) = match spec {
                PortSpec::Channel(port, _) => (*port, true),
                PortSpec::Const(port, _) => (*port, false),
            };
            assert!(
                !matches!(
                    port,
                    Port::Positions
                        | Port::Pages
                        | Port::PageIndptr
                        | Port::KvLen
                        | Port::WSlot
                        | Port::WOff
                ),
                "author-bound {port:?} conflicts with attn_working_set's generated \
                 geometry; bind the whole family and use attn_working_set_explicit",
            );
            assert!(
                !(channel_bound && port == Port::EmbedIndptr),
                "a channel-fed EmbedIndptr conflicts with attn_working_set's \
                 generated geometry; use attn_working_set_explicit",
            );
        }
        self.lower_explicit_geometry(pending);
    }

    fn lower_explicit_geometry(&mut self, pending: PendingGeometry) {
        let PendingGeometry {
            len,
            owned_cursor,
            page_count,
            page_size,
        } = pending;
        // Ordinary host-known SDK-owned [0,N] passes stay one causal prefill
        // lane. Device/loop-carried tokens and author-owned cursors retain the
        // explicit one-token-per-lane geometry for rewind/skip.
        let per_token_lanes = !owned_cursor || self.embed_lanes != Some(1) || !self.embed_seeded;
        let tokens = self
            .ports
            .iter()
            .find_map(|spec| match spec {
                PortSpec::Channel(Port::EmbedTokens, channel) => Some(channel.clone()),
                _ => None,
            })
            .expect("embed must be bound before attn_working_set");
        let token_count = tokens.shape().numel() as u32;
        let token_dtype = tokens.dtype();
        assert!(token_count > 0, "embed token envelope must be non-empty");
        assert_eq!(
            len.shape().numel(),
            1,
            "lowered attention len must be one scalar sequence cursor"
        );
        let positions =
            Channel::from(vec![0u32; token_count as usize]).named("__geometry_positions");
        let lane_count = if per_token_lanes { token_count } else { 1 };
        let pages = Channel::from_shaped(
            [lane_count, page_count],
            vec![0u32; (lane_count * page_count) as usize],
        )
        .named("__geometry_pages");
        let page_indptr =
            Channel::from(vec![0u32; lane_count as usize + 1]).named("__geometry_page_indptr");
        let kv_len = Channel::from(vec![0u32; lane_count as usize]).named("__geometry_kv_len");
        let w_slot = Channel::from(vec![0u32; token_count as usize]).named("__geometry_w_slot");
        let w_off = Channel::from(vec![0u32; token_count as usize]).named("__geometry_w_off");
        if !self
            .ports
            .iter()
            .any(|spec| matches!(spec, PortSpec::Const(Port::Readout, _)))
        {
            self.ports.push(PortSpec::Const(
                Port::Readout,
                Tensor::constant(vec![token_count - 1]),
            ));
        }

        if per_token_lanes {
            self.ports
                .retain(|spec| !matches!(spec, PortSpec::Const(Port::EmbedIndptr, _)));
            self.ports.push(PortSpec::Const(
                Port::EmbedIndptr,
                Tensor::constant((0..=token_count).collect::<Vec<_>>()),
            ));
        }
        self.ports.push(PortSpec::Channel(
            Port::Positions,
            claim_port(Port::Positions, &positions),
        ));
        self.ports.push(PortSpec::Channel(
            Port::Pages,
            claim_port(Port::Pages, &pages),
        ));
        self.ports.push(PortSpec::Channel(
            Port::PageIndptr,
            claim_port(Port::PageIndptr, &page_indptr),
        ));
        self.ports.push(PortSpec::Channel(
            Port::KvLen,
            claim_port(Port::KvLen, &kv_len),
        ));
        self.ports.push(PortSpec::Channel(
            Port::WSlot,
            claim_port(Port::WSlot, &w_slot),
        ));
        self.ports.push(PortSpec::Channel(
            Port::WOff,
            claim_port(Port::WOff, &w_off),
        ));
        self.auto_geometry = Some(AutoGeometry {
            tokens,
            len,
            owned_cursor,
            per_token_lanes,
            positions: positions.dsl(),
            pages: pages.dsl(),
            page_indptr: page_indptr.dsl(),
            kv_len: kv_len.dsl(),
            w_slot: w_slot.dsl(),
            w_off: w_off.dsl(),
            token_count,
            page_count,
            page_size,
            token_dtype,
        });
    }
}

impl ForwardPass {
    pub fn new() -> ForwardPass {
        ForwardPass {
            inner: RefCell::new(ForwardInner {
                ports: Vec::new(),
                stages: Vec::new(),
                auto_geometry: None,
                pending_geometry: None,
                embed_lanes: None,
                embed_seeded: false,
                working_sets: Vec::new(),
                rs_working_sets: Vec::new(),
                bound: None,
            }),
        }
    }

    fn invalidate(&self) {
        self.inner.borrow_mut().bound = None;
    }

    /// `embed(&toks, indptr)` — token ids per lane; consumes (take). `indptr`
    /// is a trace-known constant for rectangular batches, or a channel.
    pub fn embed(&self, toks: &Channel, indptr: impl Indptr) {
        {
            let mut inner = self.inner.borrow_mut();
            inner.embed_seeded = toks.dsl().is_seeded();
            inner.ports.push(PortSpec::Channel(
                Port::EmbedTokens,
                claim_port(Port::EmbedTokens, toks),
            ));
            match indptr.resolve() {
                IndptrSpec::Const(t) => {
                    inner.embed_lanes = (t.shape().dims().len() == 1)
                        .then(|| u32::try_from(t.shape().numel().saturating_sub(1)).ok())
                        .flatten();
                    inner.ports.push(PortSpec::Const(Port::EmbedIndptr, t));
                }
                IndptrSpec::Channel(c) => {
                    inner.embed_lanes = None;
                    inner.ports.push(PortSpec::Channel(Port::EmbedIndptr, c));
                }
            }
        }
        self.invalidate();
    }

    /// `positions(&pos)` — explicit RoPE positions; consumes (take).
    pub fn positions(&self, pos: &Channel) {
        self.inner.borrow_mut().ports.push(PortSpec::Channel(
            Port::Positions,
            claim_port(Port::Positions, pos),
        ));
        self.invalidate();
    }

    /// `attn_working_set(&ws, start_len, max_pages)` — binds attention's
    /// memory with an SDK-OWNED sequence cursor.
    ///
    /// The cursor starts at `start_len` (tokens committed before this pass's
    /// first fire) and the generated Prologue advances it by each fire's
    /// LIVE token count (`-1` slots do not exist and advance nothing) — the
    /// author never touches it. `max_pages` is the page-envelope width the
    /// generated geometry spans; the working set's lease must cover it by
    /// fire time (an explicit argument, so a later `reserve` cannot silently
    /// under-size the envelope).
    ///
    /// The lowering's contract, in full:
    /// - A seeded one-sequence `[0,N]` embed remains one native causal-prefill
    ///   lane. Device-produced or author-owned cursor forms retain per-token
    ///   lanes for loop-carry/rewind/skip.
    /// - `Positions`/`Pages`/`PageIndptr`/`KvLen`/`WSlot`/`WOff` are
    ///   generated; author-binding any of them is a trace error (use
    ///   [`attn_working_set_explicit`](Self::attn_working_set_explicit)).
    /// - Absent an explicit [`readout`](Self::readout), the envelope's LAST
    ///   row is read out; override it when the tail can be a `-1` slot.
    pub fn attn_working_set(&self, ws: &WorkingSet, start_len: u32, max_pages: u32) {
        let len = Channel::from(vec![start_len]).named("__geometry_len");
        self.pending_attn_geometry(ws, len.dsl(), true, max_pages);
    }

    /// `attn_working_set_cursor(&ws, &len, max_pages)` — like
    /// [`attn_working_set`](Self::attn_working_set), but the AUTHOR owns the
    /// sequence cursor: `len` carries the committed token count BEFORE each
    /// fire (the generated geometry peeks it, never consumes it), and the
    /// author's stages advance — or rewind — it. This is the form for flows
    /// whose commit count is decided in-stage, e.g. speculative decoding
    /// rolling the cursor back over rejected drafts.
    pub fn attn_working_set_cursor(&self, ws: &WorkingSet, len: &Channel, max_pages: u32) {
        self.pending_attn_geometry(ws, len.dsl(), false, max_pages);
    }

    /// `attn_working_set_explicit(&ws, &kv_len)` — the author binds the FULL
    /// geometry family themselves ([`port_channel`](Self::port_channel) /
    /// [`port_const`](Self::port_const)); this registers only the working-set
    /// lease and the per-lane `KvLen` port. No geometry is generated and
    /// nothing is rewritten.
    pub fn attn_working_set_explicit(&self, ws: &WorkingSet, kv_len: &Channel) {
        {
            let mut inner = self.inner.borrow_mut();
            inner.ports.push(PortSpec::Channel(
                Port::KvLen,
                claim_port(Port::KvLen, &kv_len),
            ));
            inner.working_sets.push(ws.kv.clone());
        }
        self.invalidate();
    }

    fn pending_attn_geometry(
        &self,
        ws: &WorkingSet,
        len: DslChannel,
        owned_cursor: bool,
        max_pages: u32,
    ) {
        assert!(max_pages > 0, "attention page envelope must be non-empty");
        {
            let mut inner = self.inner.borrow_mut();
            assert!(
                inner.pending_geometry.is_none(),
                "attn_working_set may lower generated geometry only once per pass"
            );
            inner.pending_geometry = Some(PendingGeometry {
                len,
                owned_cursor,
                page_count: max_pages,
                page_size: ws.page_size(),
            });
            inner.working_sets.push(ws.kv.clone());
        }
        self.invalidate();
    }

    /// Add one recurrent-state working set in resolved request order.
    ///
    /// This additive convenience is for initial construction. Use
    /// [`set_rs_working_sets`](Self::set_rs_working_sets) after the pass has
    /// been bound.
    pub fn rs_working_set(&self, rs: &RsWorkingSet) {
        let mut inner = self.inner.borrow_mut();
        assert!(
            inner.bound.is_none(),
            "rs_working_set is construction-only after binding; use set_rs_working_sets"
        );
        inner.rs_working_sets.push(rs.rs.clone());
    }

    /// Replace the recurrent-state bindings in resolved request order.
    ///
    /// Hybrid / linear-attention forwards bind one working set per request
    /// row; pure-attention forwards pass an empty slice. Replacing the list
    /// updates the already-bound host pass in-place; it never recreates the
    /// native instance or resets seeds/KV/device geometry.
    pub fn set_rs_working_sets(&self, working_sets: &[RsWorkingSet]) -> Result<(), String> {
        let replacement: Vec<Rc<crate::working_set::RsWorkingSet>> =
            working_sets.iter().map(|rs| rs.rs.clone()).collect();
        let mut inner = self.inner.borrow_mut();
        if let Some(bound) = inner.bound.as_ref() {
            let borrows: Vec<&crate::working_set::RsWorkingSet> =
                replacement.iter().map(Rc::as_ref).collect();
            bound.set_rs_working_sets(&borrows)?;
        }
        inner.rs_working_sets = replacement;
        Ok(())
    }

    /// `attn_mask(&m)` — masks this pass's queries over the KV axis (peeked).
    pub fn attn_mask(&self, m: &Channel) {
        self.inner.borrow_mut().ports.push(PortSpec::Channel(
            Port::AttnMask,
            claim_port(Port::AttnMask, m),
        ));
        self.invalidate();
    }

    /// Bind a descriptor [`Port`] directly to a channel — the escape hatch for
    /// device-geometry ports (e.g. `PageIndptr`/`Pages` fed by device-computed
    /// wire-form channels) that the `attn_working_set` sugar (which takes a const
    /// `page_indptr`) cannot express. Records the port's endpoint claim per its
    /// consumption discipline, exactly like the other port setters.
    pub fn port_channel(&self, port: Port, ch: &Channel) {
        self.inner
            .borrow_mut()
            .ports
            .push(PortSpec::Channel(port, claim_port(port, ch)));
        self.invalidate();
    }

    /// Bind a descriptor [`Port`] to a trace-known constant — the const
    /// companion of [`port_channel`](Self::port_channel) for explicit
    /// geometry (e.g. a fixed `PageIndptr` alongside channel-fed `Pages`).
    pub fn port_const(&self, port: Port, value: &Tensor) {
        self.inner
            .borrow_mut()
            .ports
            .push(PortSpec::Const(port, value.clone()));
        self.invalidate();
    }

    /// `readout(&out_idx)` — which positions are read out. A constant `out_idx`
    /// fixes the read-out row count.
    pub fn readout(&self, out_idx: &Tensor) {
        self.port_const(Port::Readout, out_idx);
    }

    /// Attach the `prologue` stage (overview §5.3).
    pub fn prologue(&self, body: impl Fn() + 'static) {
        self.set_stage(Stage::Prologue, body);
    }
    /// Attach the `on_attn_proj` stage (per layer, before attention).
    pub fn on_attn_proj(&self, body: impl Fn() + 'static) {
        self.set_stage(Stage::OnAttnProj, body);
    }
    /// Attach the `on_attn` stage (per layer, after attention).
    pub fn on_attn(&self, body: impl Fn() + 'static) {
        self.set_stage(Stage::OnAttn, body);
    }
    /// Attach the `epilogue` stage (sampling programs; after the forward).
    pub fn epilogue(&self, body: impl Fn() + 'static) {
        self.set_stage(Stage::Epilogue, body);
    }

    fn set_stage(&self, stage: Stage, body: impl Fn() + 'static) {
        {
            let mut inner = self.inner.borrow_mut();
            if let Some(slot) = inner.stages.iter_mut().find(|(s, _)| *s == stage) {
                slot.1 = Box::new(body);
            } else {
                inner.stages.push((stage, Box::new(body)));
            }
        }
        self.invalidate();
    }

    /// `submit(&pipeline)` — enqueue this pass run-ahead on `on`. RS-bound
    /// passes serialize preparation behind prior FIFO operations; pure
    /// attention remains non-blocking. The first submit lowers + binds
    /// (`forward-pass.new`); bind errors surface here.
    pub fn submit(&self, on: &Pipeline) -> Result<(), String> {
        let bound = self.bound()?;
        bound.submit(&on.wit)
    }

    /// Lower + bind, memoized. Traces the stage closures once into the canonical
    /// container, orders the WIT channel handles by the builder↔bridge contract,
    /// and calls `forward-pass.new` (bind errors surface here as the validator's
    /// message).
    fn bound(&self) -> Result<Rc<wit::ForwardPass>, String> {
        if let Some(fp) = &self.inner.borrow().bound {
            return Ok(fp.clone());
        }
        self.inner.borrow_mut().materialize_geometry();

        let fp = {
            let inner = self.inner.borrow();
            let mut builder = Builder::new();
            for spec in &inner.ports {
                match spec {
                    PortSpec::Channel(port, ch) => {
                        builder.bind_port_recorded(*port, PortInput::Channel(ch.clone()))
                    }
                    PortSpec::Const(port, t) => {
                        builder.bind_port(*port, PortInput::Const(t.clone()))
                    }
                }
            }
            for (stage, body) in &inner.stages {
                if *stage == Stage::Prologue && inner.auto_geometry.is_some() {
                    continue;
                }
                builder.stage(*stage, body);
            }
            if let Some(geometry) = inner.auto_geometry.as_ref() {
                builder.stage(Stage::Prologue, || {
                    if let Some((_, body)) = inner
                        .stages
                        .iter()
                        .find(|(stage, _)| *stage == Stage::Prologue)
                    {
                        body();
                    }
                    geometry.trace();
                });
            }
            let traced = builder.build().map_err(|e| e.to_string())?;
            drop(builder);

            let handles: Vec<Rc<wit::Channel>> = traced
                .channel_order()
                .iter()
                .map(|gid| lookup_channel(*gid).expect("channel registered before submit"))
                .collect();
            let borrows: Vec<&wit::Channel> = handles.iter().map(|rc| rc.as_ref()).collect();
            let kv_borrows: Vec<&KvWorkingSet> =
                inner.working_sets.iter().map(|rc| rc.as_ref()).collect();
            let rs_borrows: Vec<&crate::working_set::RsWorkingSet> =
                inner.rs_working_sets.iter().map(|rc| rc.as_ref()).collect();
            let bytes = traced.encode();
            Rc::new(wit::ForwardPass::new(
                &bytes,
                &borrows,
                &kv_borrows,
                &rs_borrows,
            )?)
        };

        self.inner.borrow_mut().bound = Some(fp.clone());
        Ok(fp)
    }
}

impl Default for ForwardPass {
    fn default() -> Self {
        ForwardPass::new()
    }
}

// ---------------------------------------------------------------------------
// Pipeline
// ---------------------------------------------------------------------------

/// A run-ahead ordering domain (overview §3, pipeline.wit) — every command on
/// it linearizes in submission order through the per-driver sequencer.
/// Ordering across fires is carried by the channels' full/empty bits, not
/// host code. Working-set mutators ([`WorkingSet::fork`]/`slice`/`discard`/
/// `copy_into`) and [`ForwardPass::submit`] take `&Pipeline`.
///
/// # Canonical usage (one pipeline per sequential stream)
///
/// A `Pipeline` is an ordering domain, not a program: heterogeneous passes
/// (an N-wide prefill, then a loop-carried decode) are ONE sequential
/// stream and belong on ONE pipeline — never split phases of the same
/// stream across pipelines. Call [`Pipeline::finish`] right after the last
/// submit; on an early stop (stop token), call [`Pipeline::close`], which
/// CANCELS everything still unexecuted — takes of cancelled fires error,
/// so a drain loop must tolerate that. Separate pipelines are for
/// genuinely CONCURRENT streams only (draft vs target model in speculative
/// decoding, parallel beam branches, independent requests) — each such
/// stream still ends with its own `finish()`.
pub struct Pipeline {
    wit: wit_pipeline::Pipeline,
}

impl Pipeline {
    pub fn new() -> Pipeline {
        Pipeline {
            wit: wit_pipeline::Pipeline::new(),
        }
    }

    /// `finish()` — graceful END OF STREAM: no further submissions; queued
    /// fires drain normally. Sequenced with the submissions (same FIFO),
    /// so calling it right after the last submit is exact — the engine
    /// stops awaiting the pipeline the moment its last fire dispatches,
    /// and the drain tail never holds the wave barrier. Later submits
    /// error; `close()` stays legal afterwards.
    pub fn finish(&self) {
        self.wit.finish();
    }

    /// `close()` — CANCEL the pipeline (implied by drop; close and drop
    /// mean the same thing): queued/preparing fires are cancelled and
    /// discarded, already-dispatched fires run to settlement. This is the
    /// early-stop/abort path — the normal end of a stream is
    /// [`Pipeline::finish`] after its last submission.
    pub fn close(&self) {
        self.wit.close();
    }
}

impl Default for Pipeline {
    fn default() -> Self {
        Pipeline::new()
    }
}

// ---------------------------------------------------------------------------
// Port argument traits (mirrors the ptir-dsl author surface)
// ---------------------------------------------------------------------------

/// An `embed` indptr: a trace-known constant, or a channel.
pub enum IndptrSpec {
    Const(Tensor),
    Channel(DslChannel),
}

/// Anything usable as an `embed` indptr.
pub trait Indptr {
    fn resolve(self) -> IndptrSpec;
}
impl Indptr for Tensor {
    fn resolve(self) -> IndptrSpec {
        IndptrSpec::Const(self)
    }
}
impl Indptr for &Channel {
    fn resolve(self) -> IndptrSpec {
        IndptrSpec::Channel(self.dsl())
    }
}

// ---------------------------------------------------------------------------
// prelude
// ---------------------------------------------------------------------------

/// Glob-import surface for PTIR inferlet authors: the eDSL vocabulary plus the
/// four author-facing wrapper types.
pub mod prelude {
    pub use super::{
        Channel, DEFAULT_RUNAHEAD_DEPTH, ForwardPass, PageGrant, Pipeline, RsWorkingSet, TOKEN_PAD,
        WorkingSet, pad_tokens, unpad_tokens,
    };
    pub use ptir_dsl::dtype;
    pub use ptir_dsl::intrinsics;
    pub use ptir_dsl::model;
    pub use ptir_dsl::value::{
        AsTensor, Tensor, add, and, broadcast, cast, causal_mask, cummass_le, cumprod, cumsum, div,
        entropy, entropy_from_logprobs, eq, exp, gather, gather_row, ge, gt, gumbel, gumbel_max,
        iota, l2norm, le, log, log_softmax, lt, mask_apply, masked_argmax, matmul, max_elem,
        min_elem, mul, ne, neg, not, nucleus_sample, or, pivot_threshold, prob_ge, rank_le,
        reduce_argmax, reduce_max, reduce_min, reduce_sum, rem, reshape, rng, row_membership,
        scalar_gather, scatter_add, scatter_set, select, sink_window_mask, sliding_window_mask,
        softmax, sub, top_k, transpose,
    };
    pub use ptir_dsl::{DType, Port, Stage};
}
