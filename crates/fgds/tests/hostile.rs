//! Whatever bytes the link delivers, no framing layer and no decoder of the stock binary panics:
//! they are discarded or reported as a decode error.

use fgds_core::bytes::BytesMut;
use fgds_core::{Config, Dictionary, PacketMeta, PeerInfo, PluginConfig, Registry};
use proptest::prelude::*;

const DICTIONARY: &str = include_str!("../../../tests/data/dictionary.json");

fn stock() -> (Registry, Dictionary) {
    let mut registry = Registry::new();
    for plugin in fgds::default_plugins() {
        registry.register(plugin.as_ref()).unwrap();
    }
    (registry, Dictionary::parse("dictionary.json", DICTIONARY).unwrap())
}

/// Bytes that are mostly noise, with the words framers and decoders look for mixed in.
fn hostile() -> impl Strategy<Value = Vec<u8>> {
    let piece = prop_oneof![
        proptest::collection::vec(any::<u8>(), 0..64),
        Just(vec![0xDE, 0xAD, 0xBE, 0xEF]),
        Just(vec![0x1A, 0xCF, 0xFC, 0x1D]),
        (0u8..6).prop_map(|packet_type| vec![0, packet_type]),
        Just(vec![0xFF; 6]),
        Just(vec![0; 8]),
    ];
    proptest::collection::vec(piece, 0..40).prop_map(|pieces| pieces.concat())
}

proptest! {
    #[test]
    fn no_framing_layer_panics_on_bytes_from_the_link(input in hostile(), step in 1usize..300) {
        let (registry, dictionary) = stock();
        for (name, (_, layer)) in &registry.framing_layers {
            let layer = layer.with_dictionary(&dictionary).unwrap_or_else(|| layer.clone());
            let mut deframer = layer.deframer(&PluginConfig::default(), &PeerInfo::default());
            let (mut buffer, mut out) = (BytesMut::new(), Vec::new());
            for piece in input.chunks(step) {
                buffer.extend_from_slice(piece);
                // An error is an answer; a panic is not.
                let _ = deframer.deframe(&mut buffer, &mut out);
                prop_assert!(buffer.len() <= input.len(), "{name} grows its input");
            }
        }
    }

    #[test]
    fn no_decoder_panics_on_a_packet_from_the_link(packet in hostile()) {
        let (registry, dictionary) = stock();
        for (_, decoder) in registry.build_decoders(&Config::default()).unwrap() {
            let _ = decoder.decode(&packet, &PacketMeta::default(), &dictionary);
        }
    }
}
