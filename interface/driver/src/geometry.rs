use serde::{Deserialize, Serialize};

pub const DEVICE_PORT_EMBED_TOKENS: u32 = 1 << 0;
pub const DEVICE_PORT_POSITIONS: u32 = 1 << 2;
pub const DEVICE_PORT_KV_LEN: u32 = 1 << 5;

pub const CUDA_DECODE_ENVELOPE_PORTS: u32 =
    DEVICE_PORT_EMBED_TOKENS | DEVICE_PORT_POSITIONS | DEVICE_PORT_KV_LEN;

/// Runtime-derived execution-geometry contract acknowledged at instance bind.
#[repr(u32)]
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Hash, Serialize, Deserialize)]
pub enum GeometryClass {
    /// Geometry and values are supplied through the ordinary host wire.
    #[default]
    Host = 0,
    /// Decode slots come from declared shapes; token/length values are device-carried.
    DecodeEnvelope = 1,
}

impl TryFrom<u32> for GeometryClass {
    type Error = u32;

    fn try_from(value: u32) -> Result<Self, Self::Error> {
        match value {
            0 => Ok(Self::Host),
            1 => Ok(Self::DecodeEnvelope),
            value => Err(value),
        }
    }
}
