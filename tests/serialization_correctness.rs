//! The same round-trip checks for every protocol: decoding must restore every
//! field, and the access path used in the benchmark must accept the same bytes.

use rust_trading_serialization_bench::evaluation::scenarios::{Message, Scenario};
use rust_trading_serialization_bench::messages::{
    Order, OrderBook, OrderType, PriceLevel, Side, Tick,
};
use rust_trading_serialization_bench::protocols;

fn generated_messages() -> Vec<Message> {
    let mut messages = Scenario::MixedWorkload.generate_messages_with_seed(7);
    messages.truncate(3_000);
    messages
}

/// Every enum value, integer limits, empty and non-ASCII strings.
fn extreme_messages() -> Vec<Message> {
    let mut messages = Vec::new();
    for side in [Side::Unspecified, Side::Buy, Side::Sell] {
        messages.push(Message::Tick(Tick {
            instrument_id: 0,
            exchange_ts_ns: u64::MAX,
            ingest_ts_ns: 0,
            seq_num: 1,
            price: -1,
            quantity: i64::MIN,
            side,
            trade_id: u64::MAX,
        }));
        for order_type in [OrderType::Unspecified, OrderType::Limit, OrderType::Market] {
            messages.push(Message::Order(Order {
                instrument_id: u64::MAX,
                symbol: "ΔΨ€".into(),
                order_id: 0,
                client_order_id: String::new(),
                client_ts_ns: u64::MAX,
                side,
                order_type,
                price: i64::MIN,
                quantity: i64::MAX,
            }));
        }
    }
    messages
}

/// Empty, one-sided, uneven and very deep order books.
fn unusual_order_books() -> Vec<Message> {
    let levels = |n: i64| -> Vec<PriceLevel> {
        (0..n)
            .map(|i| PriceLevel {
                price: i64::MAX - i,
                quantity: -i,
            })
            .collect()
    };
    [(0, 0), (1, 0), (0, 1), (1, 2), (2_000, 1_500)]
        .into_iter()
        .map(|(bids, asks)| {
            Message::OrderBook(OrderBook {
                instrument_id: 9,
                exchange_ts_ns: 1,
                ingest_ts_ns: 2,
                seq_num: 3,
                bids: levels(bids),
                asks: levels(asks),
            })
        })
        .collect()
}

macro_rules! round_trip_tests {
    ($($protocol:ident),+) => {$(
        mod $protocol {
            use super::*;
            use protocols::$protocol as codec;

            fn check(messages: Vec<Message>) {
                for message in &messages {
                    match message {
                        Message::Tick(tick) => {
                            let bytes = codec::encode_tick(tick);
                            assert_eq!(*tick, codec::decode_tick(&bytes));
                            assert_eq!(tick.instrument_id, codec::access_tick(&bytes));
                        }
                        Message::Order(order) => {
                            let bytes = codec::encode_order(order);
                            assert_eq!(*order, codec::decode_order(&bytes));
                            assert_eq!(order.order_id, codec::access_order(&bytes));
                        }
                        Message::OrderBook(book) => {
                            let bytes = codec::encode_order_book(book);
                            assert_eq!(*book, codec::decode_order_book(&bytes));
                            assert_eq!(book.instrument_id, codec::access_order_book(&bytes));
                            let top_ask = book.asks.first().map(|l| l.price);
                            assert_eq!(top_ask, codec::access_top_ask(&bytes));
                        }
                    }
                }
            }

            #[test]
            fn generated_messages_round_trip() {
                check(generated_messages());
            }

            #[test]
            fn extreme_messages_round_trip() {
                check(extreme_messages());
            }

            #[test]
            fn unusual_order_books_round_trip() {
                check(unusual_order_books());
            }
        }
    )+};
}

round_trip_tests!(json, bincode, rkyv, protobuf, flatbuffers, sbe);

/// Pins the SBE wire layout: 8-byte header, little-endian fixed-offset fields.
#[test]
fn sbe_tick_wire_layout() {
    let bytes = protocols::sbe::encode_tick(&Tick {
        instrument_id: 0x0102,
        exchange_ts_ns: 0,
        ingest_ts_ns: 0,
        seq_num: 0,
        price: -2,
        quantity: 0,
        side: Side::Sell,
        trade_id: 5,
    });
    assert_eq!(bytes.len(), 8 + 57);
    // blockLength = 57, templateId = 1, schemaId = 1, version = 0
    assert_eq!(bytes[..8], [57, 0, 1, 0, 1, 0, 0, 0]);
    assert_eq!(bytes[8..16], 0x0102u64.to_le_bytes());
    assert_eq!(bytes[40..48], (-2i64).to_le_bytes());
    assert_eq!(bytes[56], 2);
    assert_eq!(bytes[57..65], 5u64.to_le_bytes());
}
