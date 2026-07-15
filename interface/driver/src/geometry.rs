use serde::{Deserialize, Serialize};

/// Runtime-derived execution-geometry contract acknowledged at instance bind.
#[repr(u32)]
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Hash, Serialize, Deserialize)]
pub enum GeometryClass {
    /// Geometry and values are supplied through the ordinary host wire.
    #[default]
    Host = 0,
    /// Decode layout is submission-fixed while token contents are device-carried.
    SubmissionFixedToken = 1,
}

impl TryFrom<u32> for GeometryClass {
    type Error = u32;

    fn try_from(value: u32) -> Result<Self, Self::Error> {
        match value {
            0 => Ok(Self::Host),
            1 => Ok(Self::SubmissionFixedToken),
            value => Err(value),
        }
    }
}
