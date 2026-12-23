//! Request latency over TCP between two machines.
//!
//! The client encodes a message, sends it, and the server reads every field and
//! answers with a small acknowledgement. Messages follow a fixed schedule and
//! latency counts from the moment a message was due, not from when it was sent,
//! so time spent waiting behind a slow message is included (no coordinated
//! omission). Both sides poll their socket instead of sleeping in the kernel.
//!
//! Frame:           payload length (u32), message kind (u8), zeros up to 16 bytes,
//!                  then the payload, zero-padded to a multiple of 16 so that
//!                  zero-copy formats can read it in place.
//! Acknowledgement: server read time in ns (u32), low 32 bits of the message id.

use crate::evaluation::environment::EnvironmentInfo;
use crate::evaluation::metrics::{LatencyRecorder, LatencyStats};
use crate::evaluation::runner::{EvaluationConfig, EvaluationRunner, MessageKind, ProtocolType};
use crate::evaluation::scenarios::Scenario;
use crate::protocols::EncodedMessage;
use rkyv::util::AlignedVec;
use serde::{Deserialize, Serialize};
use std::collections::VecDeque;
use std::hint::black_box;
use std::io::{self, ErrorKind, Read, Write};
use std::net::{TcpListener, TcpStream, ToSocketAddrs};
use std::time::{Duration, Instant};

const HEADER_BYTES: usize = 16;
const ACK_BYTES: usize = 8;
const RECEIVE_BUFFER_BYTES: usize = 1 << 20;

/// Sent one at a time before the schedule starts, excluded from the results.
const WARMUP_MESSAGES: usize = 5_000;

/// Give up on the other side after this long without data from it.
const PEER_TIMEOUT: Duration = Duration::from_secs(10);

/// The server may still be waiting for a lost client, so greet it more patiently.
const CONNECT_TIMEOUT: Duration = Duration::from_secs(30);

/// Empty socket polls between two looks at the clock, about 10 ms.
const POLLS_PER_TIMEOUT_CHECK: u32 = 1 << 16;

/// Name of the control: the bytes an SBE run would send for the same messages,
/// encoded in advance and not read by the server.
pub const CONTROL_NAME: &str = "raw";

pub struct NetworkConfig {
    /// `None` is the control run.
    pub protocol: Option<ProtocolType>,
    pub scenario: Scenario,
    pub seed: u64,
    /// Messages per second.
    pub rate: u64,
    /// Scheduled messages, excluding warmup.
    pub messages: usize,
    pub load_cores: usize,
}

#[derive(Debug, Clone, Serialize)]
pub struct NetworkRunResult {
    pub protocol_name: String,
    pub scenario_name: String,
    pub rate: u64,
    pub seed: u64,
    pub load_cores: usize,
    pub messages: usize,
    /// Below `rate` when the two machines cannot keep up.
    pub achieved_rate: f64,
    /// Encoded message without the frame header and padding, warmup excluded.
    pub mean_payload_bytes: f64,
    /// From the moment a message was due to its acknowledgement.
    pub total_latency: LatencyStats,
    /// How late the client started a message; part of `total_latency`.
    pub start_delay: LatencyStats,
    pub encode_latency: LatencyStats,
    /// Measured on the server.
    pub decode_latency: LatencyStats,
}

#[derive(Serialize, Deserialize)]
struct Hello {
    protocol: String,
    load_cores: usize,
}

#[derive(Serialize)]
struct ServerInfo<'a> {
    load_cores: usize,
    environment: &'a EnvironmentInfo,
}

fn invalid(message: impl Into<String>) -> io::Error {
    io::Error::new(ErrorKind::InvalidData, message.into())
}

fn runner() -> EvaluationRunner {
    EvaluationRunner::new(EvaluationConfig::default())
}

fn frame_bytes(payload: usize) -> usize {
    HEADER_BYTES + payload.next_multiple_of(16)
}

/// Reads one line byte by byte, so nothing after it is consumed.
fn read_line(stream: &mut TcpStream) -> io::Result<String> {
    let mut line = Vec::new();
    let mut byte = [0];
    loop {
        stream.read_exact(&mut byte)?;
        if byte[0] == b'\n' {
            return String::from_utf8(line).map_err(|e| invalid(e.to_string()));
        }
        line.push(byte[0]);
        if line.len() > 64 * 1024 {
            return Err(invalid("handshake too long"));
        }
    }
}

// --- Server ------------------------------------------------------------------

/// Serves one client connection until the client closes it.
pub fn serve_connection(
    mut stream: TcpStream,
    load_cores: usize,
    environment: &EnvironmentInfo,
) -> io::Result<()> {
    stream.set_nodelay(true)?;
    stream.set_read_timeout(Some(PEER_TIMEOUT))?;
    let hello: Hello = serde_json::from_str(&read_line(&mut stream)?)?;
    let info = ServerInfo {
        load_cores,
        environment,
    };
    writeln!(stream, "{}", serde_json::to_string(&info)?)?;
    if hello.load_cores != load_cores {
        return Err(invalid(format!(
            "client has {} load cores, server has {}",
            hello.load_cores, load_cores
        )));
    }
    let protocol = parse_protocol(&hello.protocol)
        .ok_or_else(|| invalid(format!("unknown protocol '{}'", hello.protocol)))?;

    let runner = runner();
    // Frames start on 16-byte boundaries because every frame is a multiple of 16.
    let mut buffer = AlignedVec::<16>::new();
    buffer.resize(RECEIVE_BUFFER_BYTES, 0);
    let mut filled = 0;
    let mut empty_polls = 0u32;
    let mut idle_since = None;

    stream.set_nonblocking(true)?;
    loop {
        match stream.read(&mut buffer[filled..]) {
            Ok(0) if filled == 0 => return Ok(()),
            Ok(0) => return Err(ErrorKind::UnexpectedEof.into()),
            Ok(n) => filled += n,
            Err(e) if e.kind() == ErrorKind::WouldBlock => {
                empty_polls += 1;
                if empty_polls == POLLS_PER_TIMEOUT_CHECK {
                    empty_polls = 0;
                    if idle_since.get_or_insert_with(Instant::now).elapsed() > PEER_TIMEOUT {
                        return Err(ErrorKind::TimedOut.into());
                    }
                }
                std::hint::spin_loop();
                continue;
            }
            Err(e) => return Err(e),
        }
        empty_polls = 0;
        idle_since = None;

        let mut position = 0;
        while filled - position >= HEADER_BYTES {
            let header = &buffer[position..position + HEADER_BYTES];
            let payload_len = u32::from_le_bytes(header[..4].try_into().unwrap()) as usize;
            let kind = MessageKind::from_u8(header[4]).ok_or_else(|| invalid("unknown kind"))?;
            let frame_len = frame_bytes(payload_len);
            if frame_len > RECEIVE_BUFFER_BYTES {
                return Err(invalid("frame too large"));
            }
            if filled - position < frame_len {
                break;
            }

            let payload = &buffer[position + HEADER_BYTES..][..payload_len];
            let (id, read_ns) = match protocol {
                Some(protocol) => {
                    let start = Instant::now();
                    let id = black_box(runner.read(protocol, kind, payload));
                    (id as u32, start.elapsed().as_nanos() as u32)
                }
                None => (payload_len as u32, 0),
            };

            let mut ack = [0; ACK_BYTES];
            ack[..4].copy_from_slice(&read_ns.to_le_bytes());
            ack[4..].copy_from_slice(&id.to_le_bytes());
            write_polling(&mut stream, &ack)?;
            position += frame_len;
        }
        if position > 0 {
            buffer.copy_within(position..filled, 0);
            filled -= position;
        }
    }
}

fn write_polling(stream: &mut TcpStream, mut bytes: &[u8]) -> io::Result<()> {
    while !bytes.is_empty() {
        match stream.write(bytes) {
            Ok(n) => bytes = &bytes[n..],
            Err(e) if e.kind() == ErrorKind::WouldBlock => std::hint::spin_loop(),
            Err(e) => return Err(e),
        }
    }
    Ok(())
}

/// Serves clients one after another, forever.
pub fn serve(
    listener: &TcpListener,
    load_cores: usize,
    environment: &EnvironmentInfo,
) -> io::Result<()> {
    loop {
        let (stream, peer) = listener.accept()?;
        if let Err(e) = serve_connection(stream, load_cores, environment) {
            eprintln!("Connection from {} failed: {}", peer, e);
        }
    }
}

// --- Client ------------------------------------------------------------------

/// `Some(None)` is the control, `None` an unknown name.
pub fn parse_protocol(name: &str) -> Option<Option<ProtocolType>> {
    if name == CONTROL_NAME {
        return Some(None);
    }
    ProtocolType::from_short_name(name).map(Some)
}

struct Client {
    stream: TcpStream,
    out: Vec<u8>,
    sent: usize,
    acks: [u8; 4096],
    acks_filled: usize,
    /// Due time and expected id of every message awaiting its acknowledgement.
    in_flight: VecDeque<(Instant, u32)>,
    last_progress: Instant,
    payload_bytes: u64,
}

impl Client {
    fn queue(&mut self, kind: MessageKind, payload: &[u8], due: Instant, id: u32) {
        if self.in_flight.is_empty() {
            self.last_progress = Instant::now();
        }
        self.out.clear();
        self.out
            .extend_from_slice(&(payload.len() as u32).to_le_bytes());
        self.out.push(kind as u8);
        self.out.resize(HEADER_BYTES, 0);
        self.out.extend_from_slice(payload);
        self.out.resize(frame_bytes(payload.len()), 0);
        self.sent = 0;
        self.payload_bytes += payload.len() as u64;
        self.in_flight.push_back((due, id));
    }

    fn has_unsent(&self) -> bool {
        self.sent < self.out.len()
    }

    /// Sends and receives whatever the socket accepts right now. Calls
    /// `on_ack(due, received, server_read_ns)` for each acknowledgement.
    fn poll(&mut self, mut on_ack: impl FnMut(Instant, Instant, u32)) -> io::Result<()> {
        if self.has_unsent() {
            match self.stream.write(&self.out[self.sent..]) {
                Ok(n) => self.sent += n,
                Err(e) if e.kind() == ErrorKind::WouldBlock => {}
                Err(e) => return Err(e),
            }
        }
        if self.in_flight.is_empty() {
            return Ok(());
        }
        match self.stream.read(&mut self.acks[self.acks_filled..]) {
            Ok(0) => return Err(ErrorKind::UnexpectedEof.into()),
            Ok(n) => self.acks_filled += n,
            Err(e) if e.kind() == ErrorKind::WouldBlock => {
                if self.last_progress.elapsed() > PEER_TIMEOUT {
                    return Err(ErrorKind::TimedOut.into());
                }
                std::hint::spin_loop();
                return Ok(());
            }
            Err(e) => return Err(e),
        }
        let received = Instant::now();
        self.last_progress = received;

        let complete = self.acks_filled / ACK_BYTES * ACK_BYTES;
        for ack in self.acks[..complete].chunks_exact(ACK_BYTES) {
            let read_ns = u32::from_le_bytes(ack[..4].try_into().unwrap());
            let id = u32::from_le_bytes(ack[4..].try_into().unwrap());
            let (due, expected) = self
                .in_flight
                .pop_front()
                .ok_or_else(|| invalid("unexpected acknowledgement"))?;
            if id != expected {
                return Err(invalid("server read a different message"));
            }
            on_ack(due, received, read_ns);
        }
        self.acks.copy_within(complete..self.acks_filled, 0);
        self.acks_filled -= complete;
        Ok(())
    }
}

/// Runs one measurement. Also returns the server's environment as JSON.
pub fn run_client(
    address: impl ToSocketAddrs,
    config: &NetworkConfig,
) -> io::Result<(NetworkRunResult, serde_json::Value)> {
    let runner = runner();
    let protocol_name = config.protocol.map_or(CONTROL_NAME, |p| p.short_name());
    let messages = config.scenario.generate_messages_with_seed(config.seed);
    let control: Vec<EncodedMessage> = match config.protocol {
        Some(_) => Vec::new(),
        None => messages
            .iter()
            .take(WARMUP_MESSAGES + config.messages)
            .map(|m| runner.encode(ProtocolType::Sbe, m))
            .collect(),
    };

    let mut stream = TcpStream::connect(address)?;
    stream.set_nodelay(true)?;
    stream.set_read_timeout(Some(CONNECT_TIMEOUT))?;
    let hello = Hello {
        protocol: protocol_name.to_string(),
        load_cores: config.load_cores,
    };
    writeln!(stream, "{}", serde_json::to_string(&hello)?)?;
    let mut server: serde_json::Value = serde_json::from_str(&read_line(&mut stream)?)?;
    if server["load_cores"] != config.load_cores {
        return Err(invalid(format!(
            "server runs with {} load cores, this client with {}",
            server["load_cores"], config.load_cores
        )));
    }
    stream.set_nonblocking(true)?;

    let mut client = Client {
        stream,
        out: Vec::new(),
        sent: 0,
        acks: [0; 4096],
        acks_filled: 0,
        in_flight: VecDeque::with_capacity(4096),
        last_progress: Instant::now(),
        payload_bytes: 0,
    };

    // Encodes message `i` and queues it. Returns the encode time.
    let submit = |client: &mut Client, i: usize, due: Instant| -> Duration {
        let message = &messages[i % messages.len()];
        match config.protocol {
            Some(protocol) => {
                let start = Instant::now();
                let payload = runner.encode(protocol, message);
                let encode_time = start.elapsed();
                client.queue(message.into(), &payload, due, message.id() as u32);
                encode_time
            }
            None => {
                let payload = &control[i % control.len()];
                client.queue(message.into(), payload, due, payload.len() as u32);
                Duration::ZERO
            }
        }
    };

    for i in 0..WARMUP_MESSAGES {
        submit(&mut client, i, Instant::now());
        while client.has_unsent() || !client.in_flight.is_empty() {
            client.poll(|_, _, _| {})?;
        }
    }
    client.payload_bytes = 0;

    let mut total = LatencyRecorder::new_with_raw();
    let mut start_delay = LatencyRecorder::new();
    let mut encode = LatencyRecorder::new();
    let mut decode = LatencyRecorder::new();

    let schedule_start = Instant::now() + Duration::from_millis(1);
    let due_at = |i: usize| {
        schedule_start
            + Duration::from_nanos((i as u128 * 1_000_000_000 / config.rate as u128) as u64)
    };
    let mut finished = schedule_start;
    let mut next = 0;
    while next < config.messages || client.has_unsent() || !client.in_flight.is_empty() {
        if next < config.messages && !client.has_unsent() {
            let due = due_at(next);
            let now = Instant::now();
            if now >= due {
                start_delay.record(now - due);
                encode.record(submit(&mut client, WARMUP_MESSAGES + next, due));
                next += 1;
            }
        }
        client.poll(|due, received, read_ns| {
            total.record(received - due);
            decode.record_nanos(read_ns as u64);
            finished = received;
        })?;
    }

    // The last message is due one interval before the schedule ends.
    let interval = 1.0 / config.rate as f64;
    let elapsed = (finished - schedule_start).as_secs_f64().max(interval);
    let on_schedule = config.messages as f64 * interval;
    let result = NetworkRunResult {
        protocol_name: protocol_name.to_string(),
        scenario_name: config.scenario.short_name().to_string(),
        rate: config.rate,
        seed: config.seed,
        load_cores: config.load_cores,
        messages: config.messages,
        achieved_rate: config.messages as f64 / elapsed.max(on_schedule),
        mean_payload_bytes: client.payload_bytes as f64 / config.messages as f64,
        total_latency: total.finalize(),
        start_delay: start_delay.finalize(),
        encode_latency: encode.finalize(),
        decode_latency: decode.finalize(),
    };
    Ok((result, server["environment"].take()))
}

impl NetworkRunResult {
    pub fn csv_header() -> String {
        let mut header = "protocol,scenario,rate,seed,load_cores,messages,achieved_rate,\
                          payload_mean_bytes"
            .to_string();
        for name in ["total", "start_delay", "encode", "decode"] {
            for stat in ["p50", "p99", "p999", "mean", "max"] {
                header += &format!(",{}_{}_ns", name, stat);
            }
        }
        header + ",total_tar_p99,total_lsc"
    }

    pub fn to_csv_row(&self) -> String {
        let mut row = format!(
            "{},{},{},{},{},{},{:.1},{:.1}",
            self.protocol_name,
            self.scenario_name,
            self.rate,
            self.seed,
            self.load_cores,
            self.messages,
            self.achieved_rate,
            self.mean_payload_bytes,
        );
        for s in [
            &self.total_latency,
            &self.start_delay,
            &self.encode_latency,
            &self.decode_latency,
        ] {
            row += &format!(
                ",{},{},{},{:.1},{}",
                s.median_ns, s.p99_ns, s.p999_ns, s.mean_ns, s.max_ns
            );
        }
        let total = &self.total_latency;
        row + &format!(",{:.4},{:.6}", total.tail_amplification_p99, total.lsc)
    }
}
