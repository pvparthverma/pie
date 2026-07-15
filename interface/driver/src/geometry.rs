use serde::{Deserialize, Serialize};

pub const PIE_DEVICE_PORT_EMBED_TOKENS: u32 = 1 << 0;
pub const PIE_DEVICE_PORT_POSITIONS: u32 = 1 << 2;
pub const PIE_DEVICE_PORT_KV_LEN: u32 = 1 << 5;

/// Full device-resolved port mask of the `DecodeEnvelope` geometry class.
/// Driver-neutral: any backend that executes the class resolves exactly these
/// ports on device.
pub const PIE_DECODE_ENVELOPE_PORTS: u32 =
    PIE_DEVICE_PORT_EMBED_TOKENS | PIE_DEVICE_PORT_POSITIONS | PIE_DEVICE_PORT_KV_LEN;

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
