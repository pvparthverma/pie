//! Descriptor-ports → `LaunchPlan` geometry mapping (thrust-3 P2c-fire).
//!
//! A **pure function** from a trace container's descriptor ports (+ the current
//! per-channel values at fire time) to the request's forward geometry: the
//! token family (`embed_tokens`/`positions`/`embed_indptr`/`readout` →
//! `token_ids`/`position_ids`/`qo_indptr`/`sampling_*`) and the port-provided KV
//! family (`pages`/`page_indptr`/`kv_len` → `kv_page_indices`/`kv_page_indptr`/
//! `kv_last_page_lens`). Unit-testable in isolation against the locked
//! bound program contract — no driver decode, no GPU.
//!
//! The one geometry piece that is NOT pure-from-ports is the **sugar** KV arity
//! (`attn_working_set(&ws, &len)`, only `kv_len` bound): the page indices come
//! from the instance's `WorkingSet` allocation, not a port — that derivation is
//! staged for the fire wiring (needs the ws page map). This mapper fills every
//! field the ports DO provide; absent-port fields stay empty for the caller.
//!
//! Complete pipeline domain API: some methods here (relaxed geometry
//! variants, per-channel introspection, the pure `instantiate`/registry
//! probe entry points, device-geometry lease internals) are not yet
//! called by the current single-model/mock-driver fire path, but are
//! exercised by this module's own unit tests and reserved for upcoming
//! wiring (multi-pass channels, device-geometry beams) — kept rather
//! than deleted, allowed rather than silently masked.
#![allow(dead_code)]

use pie_ptir::container::{PortSource, TraceContainer};
use pie_ptir::op::Op;
use pie_ptir::registry::Port;
use pie_ptir::types::DType;

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct DecodeEnvelope {
    pub token_count: u32,
    pub lane_count: u32,
    pub token_indptr: Vec<u32>,
    pub loop_carried: bool,
}

impl DecodeEnvelope {
    pub fn template(&self, container: &TraceContainer) -> Result<ReqGeometry, GeometryError> {
        let token_count = self.token_count;
        let qo_indptr = match const_port(container, Port::EmbedIndptr) {
            Some(bytes) => as_u32(Port::EmbedIndptr, bytes)?,
            None => vec![0, token_count],
        };
        let position_ids = match const_port(container, Port::Positions) {
            Some(bytes) => as_u32(Port::Positions, bytes)?,
            None => vec![0; token_count as usize],
        };
        let readout = match const_port(container, Port::Readout) {
            Some(bytes) => as_u32(Port::Readout, bytes)?,
            None => qo_indptr
                .windows(2)
                .map(|lane| lane[1].saturating_sub(1))
                .collect(),
        };
        let mut sampling_indices = Vec::with_capacity(readout.len());
        let mut sampling_indptr = Vec::with_capacity(qo_indptr.len());
        sampling_indptr.push(0);
        for lane in qo_indptr.windows(2) {
            for &index in &readout {
                if index >= lane[0] && index < lane[1] {
                    sampling_indices.push(index - lane[0]);
                }
            }
            sampling_indptr.push(sampling_indices.len() as u32);
        }
        if sampling_indices.len() != readout.len() {
            return Err(GeometryError::BadCsr {
                port: Port::Readout,
            });
        }
        Ok(ReqGeometry {
            token_ids: vec![0; token_count as usize],
            position_ids,
            qo_indptr,
            sampling_indptr,
            sampling_indices,
            ..ReqGeometry::default()
        })
    }
}

pub fn classify_decode_envelope(
    container: &TraceContainer,
    device_port_mask: u32,
) -> Result<Option<DecodeEnvelope>, String> {
    if !container.externs.is_empty() {
        return Ok(None);
    }
    let channel_for = |port| {
        container
            .ports
            .iter()
            .find_map(|binding| (binding.port == port).then_some(&binding.source))
    };
    let channel_index = |port| match channel_for(port) {
        Some(PortSource::Channel(channel)) => Some(*channel as usize),
        _ => None,
    };
    let Some(token_channel) = channel_index(Port::EmbedTokens) else {
        return Ok(None);
    };
    let Some(kv_len_channel) = channel_index(Port::KvLen) else {
        return Ok(None);
    };
    let puts_channel = |channel: usize| {
        container.stages.iter().any(|stage| {
            stage
                .ops
                .iter()
                .any(|op| matches!(op, Op::ChanPut { chan, .. } if *chan as usize == channel))
        })
    };
    let loop_carried = puts_channel(token_channel);
    let token = container
        .channels
        .get(token_channel)
        .ok_or_else(|| "decode envelope token channel is out of range".to_string())?;
    let kv_len = container
        .channels
        .get(kv_len_channel)
        .ok_or_else(|| "decode envelope KV-length channel is out of range".to_string())?;
    if (!token.seeded && !loop_carried) || !puts_channel(kv_len_channel) {
        return Ok(None);
    }
    for port in [
        Port::Positions,
        Port::Pages,
        Port::PageIndptr,
        Port::WSlot,
        Port::WOff,
    ] {
        if channel_for(port).is_none() {
            return Err(format!(
                "decode envelope requires explicit {port:?} geometry"
            ));
        }
    }
    let token_dims = token.shape.dims();
    if token_dims.len() != 1
        || token_dims[0] == 0
        || !matches!(
            token.dtype,
            pie_ptir::container::ChanDType::Concrete(DType::I32)
                | pie_ptir::container::ChanDType::Concrete(DType::U32)
        )
    {
        return Err("decode envelope tokens must be a non-empty i32/u32 vector".to_string());
    }
    let token_count = token_dims[0];
    let qo_indptr = match channel_for(Port::EmbedIndptr) {
        None => vec![0, token_count],
        Some(PortSource::Const { dtype, shape, data })
            if *dtype == DType::U32 && shape.dims().len() == 1 =>
        {
            if data.len() % 4 != 0 {
                return Err("decode envelope EmbedIndptr has a partial u32".to_string());
            }
            data.chunks_exact(4)
                .map(|bytes| u32::from_le_bytes(bytes.try_into().unwrap()))
                .collect()
        }
        Some(_) => {
            return Err("decode envelope EmbedIndptr must be trace-constant".to_string());
        }
    };
    if qo_indptr.len() < 2
        || qo_indptr[0] != 0
        || qo_indptr.last().copied() != Some(token_count)
        || qo_indptr.windows(2).any(|pair| pair[1] != pair[0] + 1)
    {
        return Err("decode envelope EmbedIndptr must declare one token per lane".to_string());
    }
    let lane_count = (qo_indptr.len() - 1) as u32;
    if kv_len.shape.dims() != [lane_count]
        || !matches!(
            kv_len.dtype,
            pie_ptir::container::ChanDType::Concrete(DType::U32)
        )
    {
        return Err(format!(
            "decode envelope KV length must be a [{lane_count}] u32 vector"
        ));
    }

    let required = pie_driver_abi::PIE_DEVICE_PORT_EMBED_TOKENS | pie_driver_abi::PIE_DEVICE_PORT_KV_LEN;
    if device_port_mask & required != required {
        return Err("bound driver cannot resolve loop-carried token/KV length".to_string());
    }

    for binding in &container.ports {
        match (&binding.port, &binding.source) {
            (Port::EmbedTokens | Port::KvLen, PortSource::Channel(_)) => {}
            (Port::EmbedIndptr, PortSource::Const { dtype, shape, data })
                if *dtype == DType::U32
                    && shape.dims() == [lane_count + 1]
                    && data.len() == (lane_count as usize + 1) * 4 => {}
            (Port::Positions, PortSource::Const { dtype, shape, .. })
                if *dtype == DType::U32 && shape.dims() == [token_count] => {}
            (Port::Readout, PortSource::Const { dtype, shape, data })
                if *dtype == DType::U32
                    && shape.dims().len() == 1
                    && data.len() == shape.dims()[0] as usize * 4
                    && data.chunks_exact(4).all(|bytes| {
                        u32::from_le_bytes(bytes.try_into().unwrap()) < token_count
                    }) => {}
            (Port::Positions, PortSource::Channel(channel)) => {
                if device_port_mask & pie_driver_abi::PIE_DEVICE_PORT_POSITIONS == 0 {
                    return Err("bound driver cannot resolve device-carried positions".to_string());
                }
                let declaration = container.channels.get(*channel as usize).ok_or_else(|| {
                    "decode envelope position channel is out of range".to_string()
                })?;
                if declaration.shape.dims() != [token_count]
                    || !matches!(
                        declaration.dtype,
                        pie_ptir::container::ChanDType::Concrete(DType::U32)
                    )
                {
                    return Err(format!(
                        "device-carried positions must be a [{token_count}] u32 vector"
                    ));
                }
            }
            (Port::Pages, PortSource::Channel(channel)) => {
                let declaration = container
                    .channels
                    .get(*channel as usize)
                    .ok_or_else(|| "decode envelope pages channel is out of range".to_string())?;
                if declaration.shape.dims().len() != 2
                    || declaration.shape.dims()[0] != lane_count
                    || declaration.shape.dims()[1] == 0
                    || !matches!(
                        declaration.dtype,
                        pie_ptir::container::ChanDType::Concrete(DType::U32)
                    )
                {
                    return Err(
                        "device pages must be a non-empty [lanes,pages] u32 matrix".to_string()
                    );
                }
            }
            (Port::PageIndptr, PortSource::Channel(channel)) => {
                let declaration = container.channels.get(*channel as usize).ok_or_else(|| {
                    "decode envelope page-indptr channel is out of range".to_string()
                })?;
                if declaration.shape.dims() != [lane_count + 1]
                    || !matches!(
                        declaration.dtype,
                        pie_ptir::container::ChanDType::Concrete(DType::U32)
                    )
                {
                    return Err("device PageIndptr must be a [lanes+1] u32 vector".to_string());
                }
            }
            (Port::WSlot | Port::WOff, PortSource::Channel(channel)) => {
                let declaration = container
                    .channels
                    .get(*channel as usize)
                    .ok_or_else(|| "decode envelope write channel is out of range".to_string())?;
                if declaration.shape.dims() != [token_count]
                    || !matches!(
                        declaration.dtype,
                        pie_ptir::container::ChanDType::Concrete(DType::U32)
                    )
                {
                    return Err("device WSlot/WOff must be a [tokens] u32 vector".to_string());
                }
            }
            (Port::AttnMask, _) => {
                return Ok(None);
            }
            _ => {
                return Err(format!(
                    "decode envelope cannot resolve {:?} from this source",
                    binding.port
                ));
            }
        }
    }
    Ok(Some(DecodeEnvelope {
        token_count,
        lane_count,
        token_indptr: qo_indptr,
        loop_carried,
    }))
}

fn const_port(container: &TraceContainer, port: Port) -> Option<&[u8]> {
    container.ports.iter().find_map(|binding| {
        if binding.port != port {
            return None;
        }
        match &binding.source {
            PortSource::Const { data, .. } => Some(data.as_slice()),
            PortSource::Channel(_) => None,
        }
    })
}

/// The forward geometry a PTIR pass contributes to a `LaunchPlan`.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct ReqGeometry {
    /// Input token ids (from `embed_tokens`).
    pub token_ids: Vec<u32>,
    /// RoPE positions (from `positions`, else append-order `0..nnz`).
    pub position_ids: Vec<u32>,
    /// Per-lane token CSR (from `embed_indptr`, else one lane over all tokens).
    pub qo_indptr: Vec<u32>,
    /// KV page slot ids (from `pages`; empty for the sugar arity — ws-derived).
    pub kv_page_indices: Vec<u32>,
    /// Per-lane page CSR (from `page_indptr`; empty for the sugar arity).
    pub kv_page_indptr: Vec<u32>,
    /// Valid tokens in each lane's last KV page (derived from `kv_len`).
    pub kv_last_page_lens: Vec<u32>,
    /// Read-out positions (from `readout`, else the last token of each lane).
    pub sampling_indices: Vec<u32>,
    /// Per-lane read-out CSR.
    pub sampling_indptr: Vec<u32>,
}

/// A geometry-mapping failure.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum GeometryError {
    /// A port bound to a channel had no value at fire time (unfilled cell).
    MissingChannelValue { port: Port, channel: u32 },
    /// A port's byte payload isn't a whole number of `u32`s.
    BadPayload { port: Port, bytes: usize },
    /// A trace-constant CSR does not partition its declared rows.
    BadCsr { port: Port },
    /// No `embed_tokens` port — every pass embeds tokens (§5.1).
    NoEmbed,
}

impl ReqGeometry {
    /// Write this geometry into a [`LaunchPlan`]'s forward-geometry fields
    /// (the host-known prefill for a PTIR fire). One-to-one with the request's
    /// `token_ids`/`position_ids`/`qo_indptr`/`kv_page_*`/`kv_last_page_lens`/
    /// `sampling_*` — leaves every other field (samplers, masks, carrier) intact.
    pub fn apply_to(&self, req: &mut crate::driver::LaunchPlan) {
        req.token_ids = self.token_ids.clone();
        req.position_ids = self.position_ids.clone();
        req.qo_indptr = self.qo_indptr.clone();
        req.kv_page_indices = self.kv_page_indices.clone();
        req.kv_page_indptr = self.kv_page_indptr.clone();
        req.kv_last_page_lens = self.kv_last_page_lens.clone();
        req.sampling_indices = self.sampling_indices.clone();
        req.sampling_indptr = self.sampling_indptr.clone();
    }
}

/// Per-channel values at fire time: `values[i]` is channel `i`'s current cell
/// bytes (little-endian, per its dtype), or `None` if unfilled.
pub type ChannelValues<'a> = &'a [Option<Vec<u8>>];

/// Map a container's ports to the forward geometry (P2c-fire, pure).
pub fn map_geometry(
    container: &TraceContainer,
    values: ChannelValues<'_>,
    page_size: u32,
) -> Result<ReqGeometry, GeometryError> {
    map_geometry_impl(container, values, page_size, false)
}

/// **Relaxed** geometry map for a DEVICE-GEOMETRY fire (plan W3.4): a descriptor
/// port bound to a device-produced channel that has no host-known value at fire
/// time leaves its wire field EMPTY instead of erroring
/// ([`GeometryError::MissingChannelValue`]). The driver resolves those ports
/// pre-forward from the channel cells (W1.1); the host still prefills whatever
/// const / host-known ports it can. `NoEmbed` is likewise relaxed (empty
/// tokens). `BadPayload` still errors — a malformed const is a real bug.
pub fn map_geometry_relaxed(
    container: &TraceContainer,
    values: ChannelValues<'_>,
    page_size: u32,
) -> Result<ReqGeometry, GeometryError> {
    map_geometry_impl(container, values, page_size, true)
}

fn map_geometry_impl(
    container: &TraceContainer,
    values: ChannelValues<'_>,
    page_size: u32,
    relaxed: bool,
) -> Result<ReqGeometry, GeometryError> {
    let mut g = ReqGeometry::default();

    // -- token family --
    // In relaxed mode a missing embed channel leaves tokens empty (the driver
    // reads them pre-forward); strict mode errors as before.
    let tokens = match resolve_opt(container, values, Port::EmbedTokens, relaxed)? {
        Some(t) => t,
        None if relaxed => Vec::new(),
        None => return Err(GeometryError::NoEmbed),
    };
    g.token_ids = as_u32(Port::EmbedTokens, &tokens)?;
    let nnz = g.token_ids.len() as u32;

    g.qo_indptr = match resolve_opt(container, values, Port::EmbedIndptr, relaxed)? {
        Some(b) => as_u32(Port::EmbedIndptr, &b)?,
        None => vec![0, nnz], // one lane over all tokens
    };
    let lanes = g.qo_indptr.len().saturating_sub(1);

    g.position_ids = match resolve_opt(container, values, Port::Positions, relaxed)? {
        Some(b) => as_u32(Port::Positions, &b)?,
        None => (0..nnz).collect(), // append order (caller rebases by seq_len)
    };

    // read-out: explicit positions, else the last token of each lane.
    match resolve_opt(container, values, Port::Readout, relaxed)? {
        Some(b) => {
            g.sampling_indices = as_u32(Port::Readout, &b)?;
            let n = g.sampling_indices.len() as u32;
            g.sampling_indptr = vec![0, n];
        }
        None => {
            g.sampling_indices = (0..lanes)
                .map(|l| g.qo_indptr[l + 1].saturating_sub(1))
                .collect();
            g.sampling_indptr = (0..=lanes as u32).collect();
        }
    }

    // -- KV family (port-provided; sugar arity leaves indices/indptr empty) --
    if let Some(b) = resolve_opt(container, values, Port::Pages, relaxed)? {
        g.kv_page_indices = as_u32(Port::Pages, &b)?;
    }
    if let Some(b) = resolve_opt(container, values, Port::PageIndptr, relaxed)? {
        g.kv_page_indptr = as_u32(Port::PageIndptr, &b)?;
    }
    if let Some(b) = resolve_opt(container, values, Port::KvLen, relaxed)? {
        let kv_len = as_u32(Port::KvLen, &b)?;
        g.kv_last_page_lens = kv_len
            .iter()
            .map(|&len| last_page_len(len, page_size))
            .collect();
    }

    Ok(g)
}

/// Valid tokens in the last KV page for a physical span `len` (§5.1): a full
/// span ends the page exactly (`page_size`), else the remainder; `0` for empty.
fn last_page_len(len: u32, page_size: u32) -> u32 {
    if len == 0 || page_size == 0 {
        0
    } else {
        ((len - 1) % page_size) + 1
    }
}

/// Resolve a port's value: its const payload, or the current value of the
/// channel it binds. `None` if the container has no such port.
fn resolve(
    container: &TraceContainer,
    values: ChannelValues<'_>,
    port: Port,
) -> Result<Option<Vec<u8>>, GeometryError> {
    resolve_opt(container, values, port, false)
}

/// Like [`resolve`] but, in `relaxed` mode, a port bound to a channel with no
/// host-known value returns `None` (the driver resolves it pre-forward, W1.1)
/// instead of erroring [`GeometryError::MissingChannelValue`].
fn resolve_opt(
    container: &TraceContainer,
    values: ChannelValues<'_>,
    port: Port,
    relaxed: bool,
) -> Result<Option<Vec<u8>>, GeometryError> {
    let Some(binding) = container.ports.iter().find(|p| p.port == port) else {
        return Ok(None);
    };
    match &binding.source {
        PortSource::Const { data, .. } => Ok(Some(data.clone())),
        PortSource::Channel(c) => match values.get(*c as usize).and_then(|v| v.clone()) {
            Some(v) => Ok(Some(v)),
            None if relaxed => Ok(None),
            None => Err(GeometryError::MissingChannelValue { port, channel: *c }),
        },
    }
}

/// Reinterpret a little-endian byte payload as `u32`s (4 bytes each). Token ids
/// stored `i32` reinterpret bit-for-bit (the driver's `token_ids` is `u32`).
fn as_u32(port: Port, bytes: &[u8]) -> Result<Vec<u32>, GeometryError> {
    if bytes.len() % 4 != 0 {
        return Err(GeometryError::BadPayload {
            port,
            bytes: bytes.len(),
        });
    }
    Ok(bytes
        .chunks_exact(4)
        .map(|c| u32::from_le_bytes([c[0], c[1], c[2], c[3]]))
        .collect())
}

#[cfg(test)]
mod tests {
    use super::*;
    use pie_ptir::container::{
        ChanDType, ChannelDecl, HostRole, PortBinding, PortSource, StageProgram, TraceContainer,
    };
    use pie_ptir::op::Op;
    use pie_ptir::registry::Stage;
    use pie_ptir::types::{DType, Shape};

    fn u32_bytes(v: &[u32]) -> Vec<u8> {
        v.iter().flat_map(|w| w.to_le_bytes()).collect()
    }
    fn const_port(port: Port, words: &[u32]) -> PortBinding {
        PortBinding {
            port,
            source: PortSource::Const {
                dtype: DType::U32,
                shape: Shape::vector(words.len() as u32),
                data: u32_bytes(words),
            },
        }
    }
    fn chan(shape: Shape, dtype: DType) -> ChannelDecl {
        ChannelDecl {
            shape,
            dtype: ChanDType::Concrete(dtype),
            capacity: 1,
            host_role: HostRole::None,
            seeded: true,
        }
    }

    /// §3 sugar: embed tok (chan 0) + embed_indptr const [0,1] + kv_len (chan 1).
    fn section3_container() -> TraceContainer {
        TraceContainer {
            names: vec![],
            externs: vec![],
            channels: vec![
                chan(Shape::vector(1), DType::I32), // 0 tok
                chan(Shape::vector(1), DType::U32), // 1 len
            ],
            ports: vec![
                PortBinding {
                    port: Port::EmbedTokens,
                    source: PortSource::Channel(0),
                },
                const_port(Port::EmbedIndptr, &[0, 1]),
                PortBinding {
                    port: Port::KvLen,
                    source: PortSource::Channel(1),
                },
            ],
            stages: vec![StageProgram {
                stage: Stage::Epilogue,
                ops: vec![Op::ChanTake(0)],
            }],
        }
    }

    fn add_explicit_geometry(container: &mut TraceContainer, tokens: u32, lanes: u32) {
        let position = container.channels.len() as u32;
        container
            .channels
            .push(chan(Shape::vector(tokens), DType::U32));
        let pages = container.channels.len() as u32;
        container
            .channels
            .push(chan(Shape::matrix(lanes, 2), DType::U32));
        let page_indptr = container.channels.len() as u32;
        container
            .channels
            .push(chan(Shape::vector(lanes + 1), DType::U32));
        let w_slot = container.channels.len() as u32;
        container
            .channels
            .push(chan(Shape::vector(tokens), DType::U32));
        let w_off = container.channels.len() as u32;
        container
            .channels
            .push(chan(Shape::vector(tokens), DType::U32));
        for (port, channel) in [
            (Port::Positions, position),
            (Port::Pages, pages),
            (Port::PageIndptr, page_indptr),
            (Port::WSlot, w_slot),
            (Port::WOff, w_off),
        ] {
            container.ports.push(PortBinding {
                port,
                source: PortSource::Channel(channel),
            });
        }
    }

    #[test]
    fn section3_single_seq_decode_geometry() {
        let c = section3_container();
        // tok = [42] (i32), len = [5] (u32); page_size 16.
        let values: Vec<Option<Vec<u8>>> = vec![
            Some(42i32.to_le_bytes().to_vec()),
            Some(5u32.to_le_bytes().to_vec()),
        ];
        let g = map_geometry(&c, &values, 16).unwrap();

        assert_eq!(g.token_ids, vec![42]);
        assert_eq!(g.qo_indptr, vec![0, 1], "one lane, one token");
        assert_eq!(g.position_ids, vec![0], "append order, one token");
        assert_eq!(
            g.sampling_indices,
            vec![0],
            "read out the lane's last (only) token"
        );
        assert_eq!(g.sampling_indptr, vec![0, 1]);
        assert_eq!(
            g.kv_last_page_lens,
            vec![5],
            "len 5 in a 16-page → last page holds 5"
        );
        assert!(
            g.kv_page_indices.is_empty(),
            "sugar arity: page indices are ws-derived (staged)"
        );
    }

    #[test]
    fn decode_envelope_accepts_shape_equivalent_variants() {
        let mut container = section3_container();
        container.stages[0].ops = vec![
            Op::ChanTake(0),
            Op::ChanPut { chan: 0, value: 0 },
            Op::ChanTake(1),
            Op::ChanPut { chan: 1, value: 1 },
        ];
        add_explicit_geometry(&mut container, 1, 1);
        let capabilities = pie_driver_abi::PIE_DECODE_ENVELOPE_PORTS;
        let envelope = classify_decode_envelope(&container, capabilities)
            .unwrap()
            .expect("plain loop-carried decode");
        assert_eq!(envelope.token_count, 1);
        assert!(envelope.loop_carried);

        let mut readout = container;
        readout.ports.push(const_port(Port::Readout, &[0]));
        let envelope = classify_decode_envelope(&readout, capabilities)
            .unwrap()
            .expect("const readout decode");
        assert_eq!(
            envelope.template(&readout).unwrap().sampling_indices,
            vec![0]
        );
    }

    #[test]
    fn decode_envelope_accepts_seeded_prefill_tokens() {
        let mut container = section3_container();
        container.channels[0].seeded = true;
        container.stages[0].ops = vec![
            Op::ChanTake(0),
            Op::ChanTake(1),
            Op::ChanPut { chan: 1, value: 1 },
        ];
        add_explicit_geometry(&mut container, 1, 1);

        let envelope =
            classify_decode_envelope(&container, pie_driver_abi::PIE_DECODE_ENVELOPE_PORTS)
                .unwrap()
                .expect("seeded prefill envelope");
        assert!(!envelope.loop_carried);
    }

    #[test]
    fn decode_envelope_rejects_missing_device_capability_at_bind() {
        let mut container = section3_container();
        container.stages[0].ops = vec![
            Op::ChanPut { chan: 0, value: 0 },
            Op::ChanPut { chan: 1, value: 1 },
        ];
        assert!(classify_decode_envelope(&container, 0).is_err());
    }

    #[test]
    fn decode_envelope_derives_multitoken_and_multilane_shapes() {
        let capabilities = pie_driver_abi::PIE_DECODE_ENVELOPE_PORTS;
        let mut multi_token = section3_container();
        multi_token.channels[0].shape = Shape::vector(4);
        multi_token.ports[1] = const_port(Port::EmbedIndptr, &[0, 4]);
        multi_token.stages[0].ops = vec![
            Op::ChanPut { chan: 0, value: 0 },
            Op::ChanPut { chan: 1, value: 1 },
        ];
        add_explicit_geometry(&mut multi_token, 4, 1);
        assert!(classify_decode_envelope(&multi_token, capabilities).is_err());

        let mut multi_lane = section3_container();
        multi_lane.channels[0].shape = Shape::vector(4);
        multi_lane.channels[1].shape = Shape::vector(4);
        multi_lane.ports[1] = const_port(Port::EmbedIndptr, &[0, 1, 2, 3, 4]);
        multi_lane.stages[0].ops = vec![
            Op::ChanPut { chan: 0, value: 0 },
            Op::ChanPut { chan: 1, value: 1 },
        ];
        add_explicit_geometry(&mut multi_lane, 4, 4);
        let envelope = classify_decode_envelope(&multi_lane, capabilities)
            .unwrap()
            .unwrap();
        assert_eq!((envelope.token_count, envelope.lane_count), (4, 4));
        assert_eq!(
            envelope.template(&multi_lane).unwrap().qo_indptr,
            vec![0, 1, 2, 3, 4]
        );
        let template = envelope.template(&multi_lane).unwrap();
        assert_eq!(template.sampling_indices, vec![0, 0, 0, 0]);
        assert_eq!(template.sampling_indptr, vec![0, 1, 2, 3, 4]);
    }

    /// §6.2 rectangular batch: B=2 lanes, full KV arity from ports.
    fn beam_container(b: u32, p: u32) -> TraceContainer {
        TraceContainer {
            names: vec![],
            externs: vec![],
            channels: vec![
                chan(Shape::vector(b), DType::I32),    // 0 toks
                chan(Shape::vector(b), DType::U32),    // 1 pos
                chan(Shape::matrix(b, p), DType::U32), // 2 pages
                chan(Shape::vector(b), DType::U32),    // 3 klen
            ],
            ports: vec![
                PortBinding {
                    port: Port::EmbedTokens,
                    source: PortSource::Channel(0),
                },
                const_port(Port::EmbedIndptr, &(0..=b).collect::<Vec<_>>()),
                PortBinding {
                    port: Port::Positions,
                    source: PortSource::Channel(1),
                },
                PortBinding {
                    port: Port::Pages,
                    source: PortSource::Channel(2),
                },
                const_port(
                    Port::PageIndptr,
                    &(0..=b).map(|i| i * p).collect::<Vec<_>>(),
                ),
                PortBinding {
                    port: Port::KvLen,
                    source: PortSource::Channel(3),
                },
            ],
            stages: vec![StageProgram {
                stage: Stage::Epilogue,
                ops: vec![Op::ChanTake(0)],
            }],
        }
    }

    #[test]
    fn beam_rectangular_batch_geometry() {
        let c = beam_container(2, 3);
        let values: Vec<Option<Vec<u8>>> = vec![
            Some(u32_bytes(&[100, 200])), // 0 toks (reinterpret i32→u32)
            Some(u32_bytes(&[7, 9])),     // 1 pos
            Some(u32_bytes(&[10, 11, 12, 20, 21, 22])), // 2 pages [B,P] flat
            Some(u32_bytes(&[20, 33])),   // 3 klen (physical spans)
        ];
        let g = map_geometry(&c, &values, 16).unwrap();

        assert_eq!(g.token_ids, vec![100, 200]);
        assert_eq!(g.qo_indptr, vec![0, 1, 2], "one token per lane");
        assert_eq!(g.position_ids, vec![7, 9]);
        assert_eq!(
            g.sampling_indices,
            vec![0, 1],
            "last token of each of 2 lanes"
        );
        assert_eq!(g.sampling_indptr, vec![0, 1, 2]);
        assert_eq!(g.kv_page_indices, vec![10, 11, 12, 20, 21, 22]);
        assert_eq!(g.kv_page_indptr, vec![0, 3, 6]);
        // len 20 in 16-page → last page holds 4; len 33 → 1.
        assert_eq!(g.kv_last_page_lens, vec![4, 1]);
    }

    #[test]
    fn missing_channel_value_errors() {
        let c = section3_container();
        let values: Vec<Option<Vec<u8>>> = vec![None, Some(5u32.to_le_bytes().to_vec())];
        let e = map_geometry(&c, &values, 16).unwrap_err();
        assert_eq!(
            e,
            GeometryError::MissingChannelValue {
                port: Port::EmbedTokens,
                channel: 0
            }
        );
    }

    /// W3.4 relaxed gate: a device-geometry fire whose port channels are unfilled
    /// leaves the wire fields EMPTY (the driver resolves them pre-forward, W1.1)
    /// instead of erroring — but const/host-known ports still prefill.
    #[test]
    fn relaxed_leaves_device_ports_empty() {
        let c = beam_container(2, 3);
        // Nothing produced yet (all device channels unfilled).
        let values: Vec<Option<Vec<u8>>> = vec![None, None, None, None];
        let g = map_geometry_relaxed(&c, &values, 16).unwrap();
        assert!(g.token_ids.is_empty(), "device embed_tokens left empty");
        assert!(g.kv_page_indices.is_empty(), "device pages left empty");
        assert!(g.kv_last_page_lens.is_empty(), "device kv_len left empty");
        // The const embed_indptr port ([0,1,2]) still prefills.
        assert_eq!(
            g.qo_indptr,
            vec![0, 1, 2],
            "const port prefilled even in relaxed mode"
        );
        // strict mode still errors on the same input.
        assert!(
            map_geometry(&c, &values, 16).is_err(),
            "strict gate still errors"
        );
    }

    #[test]
    fn last_page_len_boundaries() {
        assert_eq!(last_page_len(0, 16), 0);
        assert_eq!(last_page_len(1, 16), 1);
        assert_eq!(last_page_len(16, 16), 16, "a full page ends exactly");
        assert_eq!(last_page_len(17, 16), 1);
        assert_eq!(last_page_len(32, 16), 16);
    }
}
