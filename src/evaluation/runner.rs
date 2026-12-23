//! Benchmark runner implementing the three-phase measurement procedure
//! from Section IV-D:
//!
//!   Phase 1 — Warmup (5,000 messages, excluded from measurement)
//!   Phase 2 — Throughput (single forward pass, up to 5-second window, immediately after warmup)
//!   Phase 3 — Latency (per-message encode/decode/round-trip timing)
//!
//! Each invocation of `evaluate_single_run` measures one (protocol, scenario, seed)
//! combination. The shell orchestrator (scripts/run_experiment.sh) restarts the
//! process between runs for clean allocator state (Section IV-C.1).

use crate::evaluation::metrics::{
    LatencyRecorder, MessageTypeStats, ProtocolMetrics, RunResult, SizeRecorder,
};
use crate::evaluation::scenarios::{Message, Scenario};
use crate::messages::{Order, OrderBook, Tick};
use crate::protocols::{self, EncodedMessage};
use std::hint::black_box;
use std::time::{Duration, Instant};

/// Warmup iterations excluded from measurement (Section IV-C.2).
/// Pilot experiments confirmed stabilization within first 5,000 iterations.
const WARMUP_MESSAGES: usize = 5_000;

/// Throughput measurement window in seconds (Section IV-A.6).
/// Single forward pass; corpus may be exhausted before deadline for small scenarios.
const THROUGHPUT_DURATION_SECS: u64 = 5;

/// Messages between two checks of the throughput deadline. Reading the clock on
/// every message takes about a quarter of the time of the fastest protocol on ticks.
const THROUGHPUT_CLOCK_INTERVAL: usize = 1_000;

pub struct EvaluationConfig {
    pub protocols: Vec<ProtocolType>,
    pub scenarios: Vec<Scenario>,
    pub baseline_protocol: ProtocolType,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ProtocolType {
    Json,
    Bincode,
    Rkyv,
    Protobuf,
    FlatBuffers,
    Sbe,
}

impl ProtocolType {
    pub fn name(&self) -> &'static str {
        match self {
            ProtocolType::Json => "JSON",
            ProtocolType::Bincode => "Bincode",
            ProtocolType::Rkyv => "Rkyv",
            ProtocolType::Protobuf => "Protobuf",
            ProtocolType::FlatBuffers => "FlatBuffers",
            ProtocolType::Sbe => "SBE",
        }
    }

    pub fn short_name(&self) -> &'static str {
        match self {
            ProtocolType::Json => "json",
            ProtocolType::Bincode => "bincode",
            ProtocolType::Rkyv => "rkyv",
            ProtocolType::Protobuf => "protobuf",
            ProtocolType::FlatBuffers => "flatbuffers",
            ProtocolType::Sbe => "sbe",
        }
    }

    pub fn from_short_name(name: &str) -> Option<Self> {
        match name {
            "json" => Some(ProtocolType::Json),
            "bincode" => Some(ProtocolType::Bincode),
            "rkyv" => Some(ProtocolType::Rkyv),
            "protobuf" => Some(ProtocolType::Protobuf),
            "flatbuffers" => Some(ProtocolType::FlatBuffers),
            "sbe" => Some(ProtocolType::Sbe),
            _ => None,
        }
    }

    pub fn all() -> Vec<ProtocolType> {
        vec![
            ProtocolType::Json,
            ProtocolType::Bincode,
            ProtocolType::Rkyv,
            ProtocolType::Protobuf,
            ProtocolType::FlatBuffers,
            ProtocolType::Sbe,
        ]
    }
}

/// How much of a message the decode phase reads.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum AccessMode {
    /// Every field.
    #[default]
    Full,
    /// Only the first ask price. Defined for order book scenarios.
    Partial,
}

impl AccessMode {
    pub fn short_name(&self) -> &'static str {
        match self {
            AccessMode::Full => "full",
            AccessMode::Partial => "partial",
        }
    }

    pub fn from_short_name(name: &str) -> Option<Self> {
        match name {
            "full" => Some(AccessMode::Full),
            "partial" => Some(AccessMode::Partial),
            _ => None,
        }
    }

    pub fn supports(&self, scenario: &Scenario) -> bool {
        *self == AccessMode::Full
            || matches!(
                scenario,
                Scenario::OrderBookSmall | Scenario::OrderBookMedium | Scenario::OrderBookLarge
            )
    }
}

/// Which reader an encoded message needs. The network frame carries it.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
#[repr(u8)]
pub enum MessageKind {
    Tick,
    Order,
    OrderBook,
}

impl MessageKind {
    pub fn from_u8(value: u8) -> Option<Self> {
        [Self::Tick, Self::Order, Self::OrderBook]
            .into_iter()
            .find(|kind| *kind as u8 == value)
    }
}

impl From<&Message> for MessageKind {
    fn from(message: &Message) -> Self {
        match message {
            Message::Tick(_) => MessageKind::Tick,
            Message::Order(_) => MessageKind::Order,
            Message::OrderBook(_) => MessageKind::OrderBook,
        }
    }
}

pub struct EvaluationRunner {
    config: EvaluationConfig,
    access_mode: AccessMode,
}

impl EvaluationRunner {
    pub fn new(config: EvaluationConfig) -> Self {
        Self {
            config,
            access_mode: AccessMode::default(),
        }
    }

    pub fn with_access_mode(mut self, access_mode: AccessMode) -> Self {
        self.access_mode = access_mode;
        self
    }

    /// Legacy method: runs all (protocol, scenario) pairs with seed=42.
    /// Kept for backward compatibility with existing tests.
    pub fn run(&self) -> Vec<ProtocolMetrics> {
        let mut all_metrics = Vec::new();
        let mut baseline_metrics = std::collections::HashMap::new();

        for scenario in &self.config.scenarios {
            println!("\n{}", "=".repeat(60));
            println!("Scenario: {}", scenario.name());
            println!("{}", "=".repeat(60));

            for protocol in &self.config.protocols {
                println!(
                    "\nEvaluating {} with {}...",
                    protocol.name(),
                    scenario.name()
                );

                let run_result = self.evaluate_single_run(*protocol, scenario, 42, 0);

                let metrics = ProtocolMetrics {
                    protocol_name: protocol.name().to_string(),
                    scenario_name: scenario.name().to_string(),
                    encode_latency: run_result.encode_latency,
                    decode_latency: run_result.decode_latency,
                    message_size: run_result.message_size,
                    throughput_msg_per_sec: run_result.throughput_msg_per_sec,
                    throughput_bytes_per_sec: run_result.throughput_bytes_per_sec,
                    encode_latency_amplification: None,
                    decode_latency_amplification: None,
                };

                if *protocol == self.config.baseline_protocol {
                    baseline_metrics.insert(scenario.name().to_string(), metrics.clone());
                }

                all_metrics.push(metrics);
            }
        }

        self.compute_amplifications(&mut all_metrics, &baseline_metrics);
        all_metrics
    }

    /// Evaluate a single (protocol, scenario, seed) combination.
    ///
    /// Measurement order (Section IV-D, Figure 2):
    ///   1. Warmup — first `WARMUP_MESSAGES` messages, encode+decode, results discarded
    ///   2. Throughput — immediately after warmup (Section IV-A.6), 5s continuous window
    ///   3. Latency — remaining messages, per-message timing into 3 HDR histograms
    ///
    /// The throughput phase runs BEFORE latency to match the paper specification:
    /// "measured over the first continuous T-second interval following warmup completion."
    pub fn evaluate_single_run(
        &self,
        protocol: ProtocolType,
        scenario: &Scenario,
        seed: u64,
        run_index: usize,
    ) -> RunResult {
        assert!(
            self.access_mode.supports(scenario),
            "Partial access is only defined for order book scenarios, not {}",
            scenario.name()
        );
        let messages = scenario.generate_messages_with_seed(seed);
        assert!(
            WARMUP_MESSAGES < messages.len(),
            "Scenario {} has {} messages, need at least {} for warmup",
            scenario.name(),
            messages.len(),
            WARMUP_MESSAGES + 1
        );

        // Phase 1: Warmup — first WARMUP_MESSAGES messages
        self.warmup(protocol, &messages[..WARMUP_MESSAGES]);

        // Phase 2: Throughput — immediately after warmup (per Section IV-A.6).
        // Single forward pass over post-warmup messages, no wrap-around.
        let post_warmup = &messages[WARMUP_MESSAGES..];
        let (
            throughput_msg_per_sec,
            throughput_bytes_per_sec,
            throughput_corpus_exhausted,
            throughput_processed,
        ) = self.measure_throughput(protocol, post_warmup);
        debug_assert!(
            throughput_processed <= post_warmup.len(),
            "throughput processed {} messages but corpus has only {}",
            throughput_processed,
            post_warmup.len()
        );

        // Phase 3: Latency measurement — messages after warmup.
        // Three separate HDR histograms per Section IV-D.3.
        // Round-trip recorder stores raw values for exact LSC (MAD/median) computation.
        // Every message is measured individually (no subsampling — Section IV-D.4).
        let mut encode_latency = LatencyRecorder::new();
        let mut decode_latency = LatencyRecorder::new();
        let mut roundtrip_latency = LatencyRecorder::new_with_raw();
        let mut size_recorder = SizeRecorder::new();

        // Mixed scenarios also keep each (encode, decode) pair. The per-type
        // histograms are built after the loop so they do not disturb it.
        let mut samples: Vec<(u64, u64)> = if scenario.is_mixed() {
            Vec::with_capacity(post_warmup.len())
        } else {
            Vec::new()
        };

        for (i, message) in post_warmup.iter().enumerate() {
            let (encoded, encode_time, decode_time) = match message {
                Message::Tick(tick) => self.bench_tick(protocol, tick, i),
                Message::Order(order) => self.bench_order(protocol, order, i),
                Message::OrderBook(book) => self.bench_order_book(protocol, book, i),
            };

            encode_latency.record(encode_time);
            decode_latency.record(decode_time);
            roundtrip_latency
                .record_nanos(encode_time.as_nanos() as u64 + decode_time.as_nanos() as u64);
            size_recorder.record(encoded.len());
            if scenario.is_mixed() {
                samples.push((encode_time.as_nanos() as u64, decode_time.as_nanos() as u64));
            }
        }

        let measured_messages = messages.len() - WARMUP_MESSAGES;

        RunResult {
            protocol_name: protocol.short_name().to_string(),
            scenario_name: scenario.short_name().to_string(),
            access_mode: self.access_mode.short_name().to_string(),
            load_cores: 0,
            seed,
            run_index,
            encode_latency: encode_latency.finalize(),
            decode_latency: decode_latency.finalize(),
            roundtrip_latency: roundtrip_latency.finalize(),
            by_message_type: stats_by_message_type(post_warmup, &samples),
            message_size: size_recorder.finalize(),
            throughput_msg_per_sec,
            throughput_bytes_per_sec,
            throughput_corpus_exhausted,
            throughput_processed,
            total_messages: messages.len(),
            warmup_messages: WARMUP_MESSAGES,
            measured_messages,
        }
    }

    /// Warmup phase: exercises the same encode + access path that the
    /// throughput and latency phases measure (Section IV-C.2).
    ///
    /// For traditional protocols (JSON, Bincode, Protobuf) access_* performs
    /// full deserialization. For zero-copy protocols (rkyv, FlatBuffers, SBE)
    /// access_* performs buffer validation (SBE: bounds checks only) + field
    /// traversal without allocating owned structures — matching the measured code path exactly.
    ///
    /// Correctness spot-checks use the full decode_* path (every 100 messages)
    /// to verify round-trip integrity without affecting which code path is
    /// warmed up for measurement.
    fn warmup(&self, protocol: ProtocolType, messages: &[Message]) {
        for (i, message) in messages.iter().enumerate() {
            match message {
                Message::Tick(tick) => {
                    let encoded = self.encode_tick(protocol, tick);
                    let id = self.access_tick(protocol, &encoded);
                    black_box(id);
                    if i % 100 == 0 {
                        let decoded = self.decode_tick(protocol, &encoded);
                        assert_eq!(tick.instrument_id, decoded.instrument_id);
                    }
                }
                Message::Order(order) => {
                    let encoded = self.encode_order(protocol, order);
                    let id = self.access_order(protocol, &encoded);
                    black_box(id);
                    if i % 100 == 0 {
                        let decoded = self.decode_order(protocol, &encoded);
                        assert_eq!(order.order_id, decoded.order_id);
                    }
                }
                Message::OrderBook(book) => {
                    let encoded = self.encode_order_book(protocol, book);
                    self.read_order_book(protocol, &encoded);
                    if i % 100 == 0 {
                        let decoded = self.decode_order_book(protocol, &encoded);
                        assert_eq!(book.instrument_id, decoded.instrument_id);
                    }
                }
            }
        }
    }

    /// Throughput measurement: single forward pass over post-warmup corpus
    /// within a 5-second deadline (Section IV-A.6).
    ///
    /// **No wrap-around**: messages are consumed exactly once. If the corpus is
    /// exhausted before the deadline, the actual elapsed time is used to compute
    /// the rate. This avoids the methodological ambiguity of cycling through
    /// the same data, which would measure steady-state cache-hot throughput
    /// rather than the "first continuous interval following warmup completion"
    /// specified in the paper.
    ///
    /// For the smallest scenario (OrderBook, 95K post-warmup messages) at the
    /// fastest protocol, a single pass typically completes within the deadline.
    /// The field `throughput_corpus_exhausted` in `RunResult` records whether
    /// the corpus was fully consumed before the 5-second window elapsed.
    /// Returns (msg_per_sec, bytes_per_sec, corpus_exhausted, processed_messages).
    fn measure_throughput(
        &self,
        protocol: ProtocolType,
        messages: &[Message],
    ) -> (f64, f64, bool, usize) {
        if messages.is_empty() {
            return (0.0, 0.0, true, 0);
        }

        let deadline = Duration::from_secs(THROUGHPUT_DURATION_SECS);
        let start = Instant::now();
        let mut total_bytes = 0usize;
        let mut total_messages = 0usize;

        // Single forward pass — no wrap-around (Section IV-A.6).
        // Uses access_* (zero-copy for rkyv/FB/SBE) to match latency measurement semantics.
        for message in messages {
            if total_messages.is_multiple_of(THROUGHPUT_CLOCK_INTERVAL)
                && start.elapsed() >= deadline
            {
                break;
            }

            let size = match message {
                Message::Tick(tick) => {
                    let enc = self.encode_tick(protocol, tick);
                    let size = enc.len();
                    let id = self.access_tick(protocol, &enc);
                    black_box(id);
                    size
                }
                Message::Order(order) => {
                    let enc = self.encode_order(protocol, order);
                    let size = enc.len();
                    let id = self.access_order(protocol, &enc);
                    black_box(id);
                    size
                }
                Message::OrderBook(book) => {
                    let enc = self.encode_order_book(protocol, book);
                    let size = enc.len();
                    self.read_order_book(protocol, &enc);
                    size
                }
            };
            total_bytes += size;
            total_messages += 1;
        }

        let elapsed = start.elapsed();
        let elapsed_secs = elapsed.as_secs_f64().max(f64::EPSILON);
        let corpus_exhausted = total_messages == messages.len();
        let msg_per_sec = total_messages as f64 / elapsed_secs;
        let bytes_per_sec = total_bytes as f64 / elapsed_secs;

        (msg_per_sec, bytes_per_sec, corpus_exhausted, total_messages)
    }

    /// Benchmark a single Tick message: encode + access (decode for traditional,
    /// zero-copy field traversal for rkyv/FlatBuffers/SBE — Section V-C, Table IV).
    fn bench_tick(
        &self,
        protocol: ProtocolType,
        tick: &Tick,
        iteration: usize,
    ) -> (EncodedMessage, std::time::Duration, std::time::Duration) {
        let start = Instant::now();
        let encoded = self.encode_tick(protocol, tick);
        let encode_time = start.elapsed();

        let bytes: &[u8] = &encoded;
        let start = Instant::now();
        let id = self.access_tick(protocol, bytes);
        let decode_time = start.elapsed();

        if iteration.is_multiple_of(1000) {
            assert_eq!(tick.instrument_id, id);
        }
        (encoded, encode_time, decode_time)
    }

    fn bench_order(
        &self,
        protocol: ProtocolType,
        order: &Order,
        iteration: usize,
    ) -> (EncodedMessage, std::time::Duration, std::time::Duration) {
        let start = Instant::now();
        let encoded = self.encode_order(protocol, order);
        let encode_time = start.elapsed();

        let bytes: &[u8] = &encoded;
        let start = Instant::now();
        let id = self.access_order(protocol, bytes);
        let decode_time = start.elapsed();

        if iteration.is_multiple_of(1000) {
            assert_eq!(order.order_id, id);
        }
        (encoded, encode_time, decode_time)
    }

    fn bench_order_book(
        &self,
        protocol: ProtocolType,
        book: &OrderBook,
        iteration: usize,
    ) -> (EncodedMessage, std::time::Duration, std::time::Duration) {
        let start = Instant::now();
        let encoded = self.encode_order_book(protocol, book);
        let encode_time = start.elapsed();

        let bytes: &[u8] = &encoded;
        let check = iteration.is_multiple_of(1000);
        let decode_time = match self.access_mode {
            AccessMode::Full => {
                let start = Instant::now();
                let id = self.access_order_book(protocol, bytes);
                let decode_time = start.elapsed();
                if check {
                    assert_eq!(book.instrument_id, id);
                }
                decode_time
            }
            AccessMode::Partial => {
                let start = Instant::now();
                let price = black_box(self.access_top_ask(protocol, bytes));
                let decode_time = start.elapsed();
                if check {
                    assert_eq!(book.asks.first().map(|l| l.price), price);
                }
                decode_time
            }
        };
        (encoded, encode_time, decode_time)
    }

    /// Encodes a message of any type (network experiment).
    pub fn encode(&self, protocol: ProtocolType, message: &Message) -> EncodedMessage {
        match message {
            Message::Tick(tick) => self.encode_tick(protocol, tick),
            Message::Order(order) => self.encode_order(protocol, order),
            Message::OrderBook(book) => self.encode_order_book(protocol, book),
        }
    }

    /// Reads every field and returns the id, see `Message::id` (network experiment).
    pub fn read(&self, protocol: ProtocolType, kind: MessageKind, bytes: &[u8]) -> u64 {
        match kind {
            MessageKind::Tick => self.access_tick(protocol, bytes),
            MessageKind::Order => self.access_order(protocol, bytes),
            MessageKind::OrderBook => self.access_order_book(protocol, bytes),
        }
    }

    fn encode_tick(&self, protocol: ProtocolType, tick: &Tick) -> EncodedMessage {
        match protocol {
            ProtocolType::Json => protocols::json::encode_tick(tick).into(),
            ProtocolType::Bincode => protocols::bincode::encode_tick(tick).into(),
            ProtocolType::Rkyv => protocols::rkyv::encode_tick(tick),
            ProtocolType::Protobuf => protocols::protobuf::encode_tick(tick).into(),
            ProtocolType::FlatBuffers => protocols::flatbuffers::encode_tick(tick),
            ProtocolType::Sbe => protocols::sbe::encode_tick(tick).into(),
        }
    }

    fn decode_tick(&self, protocol: ProtocolType, bytes: &[u8]) -> Tick {
        match protocol {
            ProtocolType::Json => protocols::json::decode_tick(bytes),
            ProtocolType::Bincode => protocols::bincode::decode_tick(bytes),
            ProtocolType::Rkyv => protocols::rkyv::decode_tick(bytes),
            ProtocolType::Protobuf => protocols::protobuf::decode_tick(bytes),
            ProtocolType::FlatBuffers => protocols::flatbuffers::decode_tick(bytes),
            ProtocolType::Sbe => protocols::sbe::decode_tick(bytes),
        }
    }

    fn encode_order(&self, protocol: ProtocolType, order: &Order) -> EncodedMessage {
        match protocol {
            ProtocolType::Json => protocols::json::encode_order(order).into(),
            ProtocolType::Bincode => protocols::bincode::encode_order(order).into(),
            ProtocolType::Rkyv => protocols::rkyv::encode_order(order),
            ProtocolType::Protobuf => protocols::protobuf::encode_order(order).into(),
            ProtocolType::FlatBuffers => protocols::flatbuffers::encode_order(order),
            ProtocolType::Sbe => protocols::sbe::encode_order(order).into(),
        }
    }

    fn decode_order(&self, protocol: ProtocolType, bytes: &[u8]) -> Order {
        match protocol {
            ProtocolType::Json => protocols::json::decode_order(bytes),
            ProtocolType::Bincode => protocols::bincode::decode_order(bytes),
            ProtocolType::Rkyv => protocols::rkyv::decode_order(bytes),
            ProtocolType::Protobuf => protocols::protobuf::decode_order(bytes),
            ProtocolType::FlatBuffers => protocols::flatbuffers::decode_order(bytes),
            ProtocolType::Sbe => protocols::sbe::decode_order(bytes),
        }
    }

    fn encode_order_book(&self, protocol: ProtocolType, book: &OrderBook) -> EncodedMessage {
        match protocol {
            ProtocolType::Json => protocols::json::encode_order_book(book).into(),
            ProtocolType::Bincode => protocols::bincode::encode_order_book(book).into(),
            ProtocolType::Rkyv => protocols::rkyv::encode_order_book(book),
            ProtocolType::Protobuf => protocols::protobuf::encode_order_book(book).into(),
            ProtocolType::FlatBuffers => protocols::flatbuffers::encode_order_book(book),
            ProtocolType::Sbe => protocols::sbe::encode_order_book(book).into(),
        }
    }

    fn decode_order_book(&self, protocol: ProtocolType, bytes: &[u8]) -> OrderBook {
        match protocol {
            ProtocolType::Json => protocols::json::decode_order_book(bytes),
            ProtocolType::Bincode => protocols::bincode::decode_order_book(bytes),
            ProtocolType::Rkyv => protocols::rkyv::decode_order_book(bytes),
            ProtocolType::Protobuf => protocols::protobuf::decode_order_book(bytes),
            ProtocolType::FlatBuffers => protocols::flatbuffers::decode_order_book(bytes),
            ProtocolType::Sbe => protocols::sbe::decode_order_book(bytes),
        }
    }

    // --- Zero-copy access methods (Section V-C, Table IV) ---
    // For traditional protocols (JSON, Bincode, Protobuf): full deserialization.
    // For zero-copy protocols (rkyv, FlatBuffers, SBE): buffer validation (SBE: bounds
    // checks only) + field traversal without allocating owned structures.

    fn access_tick(&self, protocol: ProtocolType, bytes: &[u8]) -> u64 {
        match protocol {
            ProtocolType::Json => protocols::json::access_tick(bytes),
            ProtocolType::Bincode => protocols::bincode::access_tick(bytes),
            ProtocolType::Rkyv => protocols::rkyv::access_tick(bytes),
            ProtocolType::Protobuf => protocols::protobuf::access_tick(bytes),
            ProtocolType::FlatBuffers => protocols::flatbuffers::access_tick(bytes),
            ProtocolType::Sbe => protocols::sbe::access_tick(bytes),
        }
    }

    fn access_order(&self, protocol: ProtocolType, bytes: &[u8]) -> u64 {
        match protocol {
            ProtocolType::Json => protocols::json::access_order(bytes),
            ProtocolType::Bincode => protocols::bincode::access_order(bytes),
            ProtocolType::Rkyv => protocols::rkyv::access_order(bytes),
            ProtocolType::Protobuf => protocols::protobuf::access_order(bytes),
            ProtocolType::FlatBuffers => protocols::flatbuffers::access_order(bytes),
            ProtocolType::Sbe => protocols::sbe::access_order(bytes),
        }
    }

    fn access_order_book(&self, protocol: ProtocolType, bytes: &[u8]) -> u64 {
        match protocol {
            ProtocolType::Json => protocols::json::access_order_book(bytes),
            ProtocolType::Bincode => protocols::bincode::access_order_book(bytes),
            ProtocolType::Rkyv => protocols::rkyv::access_order_book(bytes),
            ProtocolType::Protobuf => protocols::protobuf::access_order_book(bytes),
            ProtocolType::FlatBuffers => protocols::flatbuffers::access_order_book(bytes),
            ProtocolType::Sbe => protocols::sbe::access_order_book(bytes),
        }
    }

    fn access_top_ask(&self, protocol: ProtocolType, bytes: &[u8]) -> Option<i64> {
        match protocol {
            ProtocolType::Json => protocols::json::access_top_ask(bytes),
            ProtocolType::Bincode => protocols::bincode::access_top_ask(bytes),
            ProtocolType::Rkyv => protocols::rkyv::access_top_ask(bytes),
            ProtocolType::Protobuf => protocols::protobuf::access_top_ask(bytes),
            ProtocolType::FlatBuffers => protocols::flatbuffers::access_top_ask(bytes),
            ProtocolType::Sbe => protocols::sbe::access_top_ask(bytes),
        }
    }

    /// Reads an order book the way the current access mode does (warmup and throughput).
    fn read_order_book(&self, protocol: ProtocolType, bytes: &[u8]) {
        match self.access_mode {
            AccessMode::Full => {
                black_box(self.access_order_book(protocol, bytes));
            }
            AccessMode::Partial => {
                black_box(self.access_top_ask(protocol, bytes));
            }
        }
    }

    fn compute_amplifications(
        &self,
        all_metrics: &mut [ProtocolMetrics],
        baseline_metrics: &std::collections::HashMap<String, ProtocolMetrics>,
    ) {
        for metrics in all_metrics.iter_mut() {
            if let Some(baseline) = baseline_metrics.get(&metrics.scenario_name) {
                let encode_amp =
                    metrics.encode_latency.p99_ns as f64 / baseline.encode_latency.p99_ns as f64;
                let decode_amp =
                    metrics.decode_latency.p99_ns as f64 / baseline.decode_latency.p99_ns as f64;

                metrics.encode_latency_amplification = Some(encode_amp);
                metrics.decode_latency_amplification = Some(decode_amp);
            }
        }
    }
}

/// Splits per-message (encode, decode) times by message type.
fn stats_by_message_type(messages: &[Message], samples: &[(u64, u64)]) -> Vec<MessageTypeStats> {
    Message::TYPE_NAMES
        .into_iter()
        .filter_map(|message_type| {
            let mut encode = LatencyRecorder::new();
            let mut decode = LatencyRecorder::new();
            let mut roundtrip = LatencyRecorder::new_with_raw();
            for (message, &(encode_ns, decode_ns)) in messages.iter().zip(samples) {
                if message.type_name() == message_type {
                    encode.record_nanos(encode_ns);
                    decode.record_nanos(decode_ns);
                    roundtrip.record_nanos(encode_ns + decode_ns);
                }
            }
            let roundtrip_latency = roundtrip.finalize();
            (roundtrip_latency.sample_count > 0).then(|| MessageTypeStats {
                message_type,
                encode_latency: encode.finalize(),
                decode_latency: decode.finalize(),
                roundtrip_latency,
            })
        })
        .collect()
}

impl Default for EvaluationConfig {
    fn default() -> Self {
        Self {
            protocols: vec![
                ProtocolType::Json,
                ProtocolType::Bincode,
                ProtocolType::Rkyv,
                ProtocolType::Protobuf,
                ProtocolType::FlatBuffers,
                ProtocolType::Sbe,
            ],
            scenarios: vec![
                Scenario::TickStreaming,
                Scenario::OrderEntry,
                Scenario::OrderBookSmall,
                Scenario::OrderBookMedium,
                Scenario::OrderBookLarge,
                Scenario::MixedWorkload,
                Scenario::BurstTraffic,
            ],
            baseline_protocol: ProtocolType::Json,
        }
    }
}
