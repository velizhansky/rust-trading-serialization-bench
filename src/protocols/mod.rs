pub mod bincode;
pub mod flatbuffers;
pub mod json;
pub mod protobuf;
pub mod rkyv;
pub mod sbe;

use ::rkyv::util::AlignedVec;
use std::ops::Deref;

/// An encoded message in the buffer its library wrote it to. Turning every
/// buffer into a `Vec` would add a copy that only rkyv and FlatBuffers pay for.
pub enum EncodedMessage {
    Vec(Vec<u8>),
    /// rkyv allocates with its own alignment.
    Aligned(AlignedVec),
    /// FlatBuffers fills its buffer from the end: the message starts at `start`.
    Tail {
        buffer: Vec<u8>,
        start: usize,
    },
}

impl Deref for EncodedMessage {
    type Target = [u8];

    fn deref(&self) -> &[u8] {
        match self {
            Self::Vec(buffer) => buffer,
            Self::Aligned(buffer) => buffer,
            Self::Tail { buffer, start } => &buffer[*start..],
        }
    }
}

impl From<Vec<u8>> for EncodedMessage {
    fn from(buffer: Vec<u8>) -> Self {
        Self::Vec(buffer)
    }
}
