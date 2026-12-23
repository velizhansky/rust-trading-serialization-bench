//! Simple Binary Encoding (SBE), using codecs generated from
//! schemas/trading.xml (see "SBE codecs" in README.md).
//!
//! Every message carries the standard 8-byte SBE message header. The generated
//! decoders bounds-check each read but do not validate the message as a whole.

use crate::messages::{Order, OrderBook, OrderType, PriceLevel, Side, Tick};
use std::hint::black_box;
use trading_sbe::message_header_codec::{ENCODED_LENGTH as HEADER_LEN, MessageHeaderDecoder};
use trading_sbe::order_book_codec::encoder::{AsksEncoder, BidsEncoder};
use trading_sbe::order_book_codec::{self, OrderBookDecoder, OrderBookEncoder};
use trading_sbe::order_codec::{self, OrderDecoder, OrderEncoder};
use trading_sbe::tick_codec::{self, TickDecoder, TickEncoder};
use trading_sbe::{Decoder, ReadBuf, Reader, WriteBuf};

const GROUP_HEADER_LEN: usize = 4;
const LEVEL_LEN: usize = 16;
const VAR_DATA_HEADER_LEN: usize = 2;

fn to_sbe_side(side: Side) -> trading_sbe::side::Side {
    match side {
        Side::Unspecified => trading_sbe::side::Side::Unspecified,
        Side::Buy => trading_sbe::side::Side::Buy,
        Side::Sell => trading_sbe::side::Side::Sell,
    }
}

fn from_sbe_side(side: trading_sbe::side::Side) -> Side {
    match side {
        trading_sbe::side::Side::Buy => Side::Buy,
        trading_sbe::side::Side::Sell => Side::Sell,
        _ => Side::Unspecified,
    }
}

fn to_sbe_order_type(order_type: OrderType) -> trading_sbe::order_type::OrderType {
    match order_type {
        OrderType::Unspecified => trading_sbe::order_type::OrderType::Unspecified,
        OrderType::Limit => trading_sbe::order_type::OrderType::Limit,
        OrderType::Market => trading_sbe::order_type::OrderType::Market,
    }
}

fn from_sbe_order_type(order_type: trading_sbe::order_type::OrderType) -> OrderType {
    match order_type {
        trading_sbe::order_type::OrderType::Limit => OrderType::Limit,
        trading_sbe::order_type::OrderType::Market => OrderType::Market,
        _ => OrderType::Unspecified,
    }
}

// --- Exact encoded sizes ---

const TICK_LEN: usize = HEADER_LEN + tick_codec::SBE_BLOCK_LENGTH as usize;

fn order_len(order: &Order) -> usize {
    HEADER_LEN
        + order_codec::SBE_BLOCK_LENGTH as usize
        + 2 * VAR_DATA_HEADER_LEN
        + order.symbol.len()
        + order.client_order_id.len()
}

fn order_book_len(book: &OrderBook) -> usize {
    HEADER_LEN
        + order_book_codec::SBE_BLOCK_LENGTH as usize
        + 2 * GROUP_HEADER_LEN
        + (book.bids.len() + book.asks.len()) * LEVEL_LEN
}

// --- Writers: `buf` must be at least as long as the encoded message ---

fn write_tick(buf: &mut [u8], tick: &Tick) {
    let mut enc = TickEncoder::default()
        .wrap(WriteBuf::new(buf), HEADER_LEN)
        .header(0)
        .parent()
        .expect("SBE header parent");
    enc.instrument_id(tick.instrument_id)
        .exchange_ts_ns(tick.exchange_ts_ns)
        .ingest_ts_ns(tick.ingest_ts_ns)
        .seq_num(tick.seq_num)
        .price(tick.price)
        .quantity(tick.quantity)
        .side(to_sbe_side(tick.side))
        .trade_id(tick.trade_id);
}

fn write_order(buf: &mut [u8], order: &Order) {
    assert!(
        order.symbol.len() <= u16::MAX as usize && order.client_order_id.len() <= u16::MAX as usize,
        "SBE string field too long"
    );
    let mut enc = OrderEncoder::default()
        .wrap(WriteBuf::new(buf), HEADER_LEN)
        .header(0)
        .parent()
        .expect("SBE header parent");
    enc.instrument_id(order.instrument_id)
        .order_id(order.order_id)
        .client_ts_ns(order.client_ts_ns)
        .side(to_sbe_side(order.side))
        .order_type(to_sbe_order_type(order.order_type))
        .price(order.price)
        .quantity(order.quantity)
        .symbol(&order.symbol)
        .client_order_id(&order.client_order_id);
}

fn write_order_book(buf: &mut [u8], book: &OrderBook) {
    let mut enc = OrderBookEncoder::default()
        .wrap(WriteBuf::new(buf), HEADER_LEN)
        .header(0)
        .parent()
        .expect("SBE header parent");
    enc.instrument_id(book.instrument_id)
        .exchange_ts_ns(book.exchange_ts_ns)
        .ingest_ts_ns(book.ingest_ts_ns)
        .seq_num(book.seq_num);

    let count = u16::try_from(book.bids.len()).expect("too many bids for SBE group");
    let mut bids = enc.bids_encoder(count, BidsEncoder::default());
    for level in &book.bids {
        bids.advance().expect("SBE bids advance");
        bids.price(level.price).quantity(level.quantity);
    }
    let enc = bids.parent().expect("SBE bids parent");

    let count = u16::try_from(book.asks.len()).expect("too many asks for SBE group");
    let mut asks = enc.asks_encoder(count, AsksEncoder::default());
    for level in &book.asks {
        asks.advance().expect("SBE asks advance");
        asks.price(level.price).quantity(level.quantity);
    }
}

// --- Encoding ---

pub fn encode_tick(tick: &Tick) -> Vec<u8> {
    let mut buf = vec![0; TICK_LEN];
    write_tick(&mut buf, tick);
    buf
}

pub fn encode_order(order: &Order) -> Vec<u8> {
    let mut buf = vec![0; order_len(order)];
    write_order(&mut buf, order);
    buf
}

pub fn encode_order_book(book: &OrderBook) -> Vec<u8> {
    let mut buf = vec![0; order_book_len(book)];
    write_order_book(&mut buf, book);
    buf
}

// --- Decoding ---

fn tick_decoder(bytes: &[u8]) -> TickDecoder<'_> {
    let header = MessageHeaderDecoder::default().wrap(ReadBuf::new(bytes), 0);
    assert_eq!(header.template_id(), tick_codec::SBE_TEMPLATE_ID);
    TickDecoder::default().header(header, 0)
}

fn order_decoder(bytes: &[u8]) -> OrderDecoder<'_> {
    let header = MessageHeaderDecoder::default().wrap(ReadBuf::new(bytes), 0);
    assert_eq!(header.template_id(), order_codec::SBE_TEMPLATE_ID);
    OrderDecoder::default().header(header, 0)
}

fn order_book_decoder(bytes: &[u8]) -> OrderBookDecoder<'_> {
    let header = MessageHeaderDecoder::default().wrap(ReadBuf::new(bytes), 0);
    assert_eq!(header.template_id(), order_book_codec::SBE_TEMPLATE_ID);
    OrderBookDecoder::default().header(header, 0)
}

/// Materializes an owned Tick. Used for correctness checks.
pub fn decode_tick(bytes: &[u8]) -> Tick {
    let dec = tick_decoder(bytes);
    Tick {
        instrument_id: dec.instrument_id(),
        exchange_ts_ns: dec.exchange_ts_ns(),
        ingest_ts_ns: dec.ingest_ts_ns(),
        seq_num: dec.seq_num(),
        price: dec.price(),
        quantity: dec.quantity(),
        side: from_sbe_side(dec.side()),
        trade_id: dec.trade_id(),
    }
}

pub fn decode_order(bytes: &[u8]) -> Order {
    let mut dec = order_decoder(bytes);
    let symbol = dec.symbol_decoder();
    let client_order_id = dec.client_order_id_decoder();
    let string = |at| {
        std::str::from_utf8(at)
            .expect("SBE string is not UTF-8")
            .to_owned()
    };
    Order {
        instrument_id: dec.instrument_id(),
        symbol: string(dec.symbol_slice(symbol)),
        order_id: dec.order_id(),
        client_order_id: string(dec.client_order_id_slice(client_order_id)),
        client_ts_ns: dec.client_ts_ns(),
        side: from_sbe_side(dec.side()),
        order_type: from_sbe_order_type(dec.order_type()),
        price: dec.price(),
        quantity: dec.quantity(),
    }
}

pub fn decode_order_book(bytes: &[u8]) -> OrderBook {
    let dec = order_book_decoder(bytes);
    let mut book = OrderBook {
        instrument_id: dec.instrument_id(),
        exchange_ts_ns: dec.exchange_ts_ns(),
        ingest_ts_ns: dec.ingest_ts_ns(),
        seq_num: dec.seq_num(),
        bids: Vec::new(),
        asks: Vec::new(),
    };
    let mut bids = dec.bids_decoder();
    book.bids.reserve_exact(bids.count() as usize);
    while bids.advance().expect("SBE bids advance").is_some() {
        book.bids.push(PriceLevel {
            price: bids.price(),
            quantity: bids.quantity(),
        });
    }
    let mut asks = bids.parent().expect("SBE bids parent").asks_decoder();
    book.asks.reserve_exact(asks.count() as usize);
    while asks.advance().expect("SBE asks advance").is_some() {
        book.asks.push(PriceLevel {
            price: asks.price(),
            quantity: asks.quantity(),
        });
    }
    book
}

// --- Zero-copy access: reads every field in place, without owned structures ---

pub fn access_tick(bytes: &[u8]) -> u64 {
    let dec = tick_decoder(bytes);
    black_box(dec.instrument_id());
    black_box(dec.exchange_ts_ns());
    black_box(dec.ingest_ts_ns());
    black_box(dec.seq_num());
    black_box(dec.price());
    black_box(dec.quantity());
    black_box(dec.side());
    black_box(dec.trade_id());
    dec.instrument_id()
}

/// Strings are checked as UTF-8 so that, as with rkyv and FlatBuffers, the
/// caller gets a `&str`.
pub fn access_order(bytes: &[u8]) -> u64 {
    let mut dec = order_decoder(bytes);
    let symbol = dec.symbol_decoder();
    let client_order_id = dec.client_order_id_decoder();
    black_box(dec.instrument_id());
    black_box(std::str::from_utf8(dec.symbol_slice(symbol)).expect("SBE symbol"));
    black_box(dec.order_id());
    black_box(
        std::str::from_utf8(dec.client_order_id_slice(client_order_id))
            .expect("SBE client_order_id"),
    );
    black_box(dec.client_ts_ns());
    black_box(dec.side());
    black_box(dec.order_type());
    black_box(dec.price());
    black_box(dec.quantity());
    dec.order_id()
}

pub fn access_order_book(bytes: &[u8]) -> u64 {
    let dec = order_book_decoder(bytes);
    let instrument_id = dec.instrument_id();
    black_box(instrument_id);
    black_box(dec.exchange_ts_ns());
    black_box(dec.ingest_ts_ns());
    black_box(dec.seq_num());
    let mut bids = dec.bids_decoder();
    while bids.advance().expect("SBE bids advance").is_some() {
        black_box(bids.price());
        black_box(bids.quantity());
    }
    let mut asks = bids.parent().expect("SBE bids parent").asks_decoder();
    while asks.advance().expect("SBE asks advance").is_some() {
        black_box(asks.price());
        black_box(asks.quantity());
    }
    instrument_id
}

/// Reads only the first ask price. SBE groups are sequential, so the bids group
/// is skipped in one step using the block length and count in its header.
pub fn access_top_ask(bytes: &[u8]) -> Option<i64> {
    let mut dec = order_book_decoder(bytes);
    let bids_header = dec.get_limit();
    let block_length = dec.get_buf().get_u16_at(bids_header) as usize;
    let count = dec.get_buf().get_u16_at(bids_header + 2) as usize;
    dec.set_limit(bids_header + GROUP_HEADER_LEN + block_length * count);

    let mut asks = dec.asks_decoder();
    asks.advance()
        .expect("SBE asks advance")
        .map(|_| asks.price())
}
