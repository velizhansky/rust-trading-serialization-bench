use rust_trading_serialization_bench::evaluation::environment::capture_environment;
use rust_trading_serialization_bench::evaluation::metrics::RunResult;
use rust_trading_serialization_bench::evaluation::network::{
    NetworkConfig, NetworkRunResult, run_client, serve,
};
use rust_trading_serialization_bench::evaluation::runner::{
    AccessMode, EvaluationConfig, EvaluationRunner, ProtocolType,
};
use rust_trading_serialization_bench::evaluation::scenarios::{Message, Scenario, all_scenarios};

#[test]
fn test_runner_basic() {
    let config = EvaluationConfig {
        protocols: vec![ProtocolType::Json, ProtocolType::Bincode],
        scenarios: vec![Scenario::TickStreaming],
        baseline_protocol: ProtocolType::Json,
    };

    let runner = EvaluationRunner::new(config);
    let results = runner.run();

    assert_eq!(results.len(), 2);

    for metrics in &results {
        assert!(metrics.encode_latency.sample_count > 0);
        assert!(metrics.decode_latency.sample_count > 0);
        assert!(metrics.message_size.sample_count > 0);
        assert!(metrics.throughput_msg_per_sec > 0.0);
        // Not the median: a coarse clock can read 0 for most messages.
        assert!(metrics.encode_latency.mean_ns > 0.0);
        assert!(metrics.decode_latency.mean_ns > 0.0);
    }
}

#[test]
fn test_amplification_computed() {
    let config = EvaluationConfig {
        protocols: vec![ProtocolType::Json, ProtocolType::Bincode],
        scenarios: vec![Scenario::OrderEntry],
        baseline_protocol: ProtocolType::Json,
    };

    let runner = EvaluationRunner::new(config);
    let results = runner.run();

    let json_result = results.iter().find(|m| m.protocol_name == "JSON").unwrap();
    let bincode_result = results
        .iter()
        .find(|m| m.protocol_name == "Bincode")
        .unwrap();

    assert!(json_result.encode_latency_amplification.is_some());
    assert!(bincode_result.encode_latency_amplification.is_some());

    let json_amp = json_result.encode_latency_amplification.unwrap();
    assert!((json_amp - 1.0).abs() < 0.01);
}

#[test]
fn test_multiple_scenarios() {
    let config = EvaluationConfig {
        protocols: vec![ProtocolType::Json],
        scenarios: vec![
            Scenario::TickStreaming,
            Scenario::OrderEntry,
            Scenario::OrderBookSmall,
        ],
        baseline_protocol: ProtocolType::Json,
    };

    let runner = EvaluationRunner::new(config);
    let results = runner.run();

    assert_eq!(results.len(), 3);

    let scenario_names: Vec<String> = results.iter().map(|m| m.scenario_name.clone()).collect();

    assert!(scenario_names.contains(&"Tick Streaming".to_string()));
    assert!(scenario_names.contains(&"Order Entry".to_string()));
    assert!(scenario_names.contains(&"OrderBook Small (5 levels)".to_string()));
}

#[test]
fn test_evaluate_single_run() {
    let config = EvaluationConfig {
        protocols: vec![ProtocolType::Json],
        scenarios: vec![Scenario::OrderBookSmall],
        baseline_protocol: ProtocolType::Json,
    };

    let runner = EvaluationRunner::new(config);
    let result = runner.evaluate_single_run(ProtocolType::Json, &Scenario::OrderBookSmall, 42, 0);

    // Metadata
    assert_eq!(result.protocol_name, "json");
    assert_eq!(result.scenario_name, "book_small");
    assert_eq!(result.seed, 42);
    assert_eq!(result.run_index, 0);
    assert_eq!(result.total_messages, 100_000);
    assert_eq!(result.warmup_messages, 5_000);
    assert_eq!(result.measured_messages, 95_000);

    // Three latency distributions populated
    assert_eq!(result.encode_latency.sample_count, 95_000);
    assert_eq!(result.decode_latency.sample_count, 95_000);
    assert_eq!(result.roundtrip_latency.sample_count, 95_000);

    // Round-trip should have meaningful LSC (computed from raw values)
    assert!(result.roundtrip_latency.lsc >= 0.0);

    // RT median should be >= encode median + decode median (approximately)
    assert!(
        result.roundtrip_latency.median_ns >= result.encode_latency.median_ns,
        "RT median should be >= encode median"
    );

    // Size stats
    assert_eq!(result.message_size.sample_count, 95_000);
    assert!(result.message_size.median_bytes > 0.0);

    // Throughput
    assert!(result.throughput_msg_per_sec > 0.0);
    assert!(result.throughput_bytes_per_sec > 0.0);

    // The CSV row has as many columns as the header
    assert_eq!(
        result.to_csv_row().split(',').count(),
        RunResult::csv_header().split(',').count()
    );
}

/// Throughput invariant: single forward pass, no wrap-around.
///
/// The throughput phase must never process more messages than the post-warmup
/// corpus contains. This test verifies the "no wrap-around" design choice
/// (Section IV-A.6) by asserting `throughput_processed <= post_warmup_len`
/// for every protocol on the smallest scenario (OrderBookSmall, 95K messages).
#[test]
fn test_throughput_no_wrap_around() {
    let config = EvaluationConfig {
        protocols: vec![ProtocolType::Json],
        scenarios: vec![Scenario::OrderBookSmall],
        baseline_protocol: ProtocolType::Json,
    };

    let runner = EvaluationRunner::new(config);
    let post_warmup_len = Scenario::OrderBookSmall.sample_count() - 5_000; // 95,000

    // Run all 5 protocols on the smallest scenario to cover fast and slow paths
    for protocol in ProtocolType::all() {
        let result = runner.evaluate_single_run(protocol, &Scenario::OrderBookSmall, 42, 0);

        // Hard invariant: throughput never wraps around
        assert!(
            result.throughput_processed <= post_warmup_len,
            "{}: throughput processed {} messages but corpus has only {} — wrap-around detected!",
            protocol.name(),
            result.throughput_processed,
            post_warmup_len,
        );

        // Throughput must always be positive
        assert!(
            result.throughput_msg_per_sec > 0.0,
            "{}: throughput must be positive",
            protocol.name()
        );

        // Corpus exhaustion flag must be consistent with processed count
        assert_eq!(
            result.throughput_corpus_exhausted,
            result.throughput_processed == post_warmup_len,
            "{}: corpus_exhausted flag inconsistent with processed count ({}/{})",
            protocol.name(),
            result.throughput_processed,
            post_warmup_len,
        );
    }
}

#[test]
fn test_protocol_short_name_roundtrip() {
    for proto in ProtocolType::all() {
        let short = proto.short_name();
        let recovered = ProtocolType::from_short_name(short)
            .unwrap_or_else(|| panic!("from_short_name failed for '{}'", short));
        assert_eq!(proto, recovered);
    }
}

#[test]
fn test_partial_access_run() {
    for protocol in ProtocolType::all() {
        let config = EvaluationConfig {
            protocols: vec![protocol],
            scenarios: vec![Scenario::OrderBookSmall],
            baseline_protocol: protocol,
        };
        let runner = EvaluationRunner::new(config).with_access_mode(AccessMode::Partial);
        let result = runner.evaluate_single_run(protocol, &Scenario::OrderBookSmall, 42, 0);
        assert_eq!(result.access_mode, "partial");
        assert_eq!(result.decode_latency.sample_count, 95_000);
    }
}

#[test]
fn test_partial_access_only_for_order_books() {
    for scenario in all_scenarios() {
        assert!(AccessMode::Full.supports(&scenario));
        let is_book = scenario.short_name().starts_with("book_");
        assert_eq!(AccessMode::Partial.supports(&scenario), is_book);
    }
}

#[test]
fn test_breakdown_by_message_type() {
    let config = EvaluationConfig {
        protocols: vec![ProtocolType::Sbe],
        scenarios: vec![Scenario::MixedWorkload],
        baseline_protocol: ProtocolType::Sbe,
    };
    let runner = EvaluationRunner::new(config);

    let mixed = runner.evaluate_single_run(ProtocolType::Sbe, &Scenario::MixedWorkload, 42, 0);
    let types: Vec<_> = mixed
        .by_message_type
        .iter()
        .map(|t| t.message_type)
        .collect();
    assert_eq!(types, Message::TYPE_NAMES);

    // Every measured message is counted exactly once, in the expected proportions.
    let counts: Vec<u64> = mixed
        .by_message_type
        .iter()
        .map(|t| t.roundtrip_latency.sample_count)
        .collect();
    let total = mixed.measured_messages as f64;
    assert_eq!(counts.iter().sum::<u64>(), mixed.measured_messages as u64);
    for (count, share) in counts.iter().zip([0.70, 0.20, 0.06, 0.02, 0.02]) {
        assert!((*count as f64 / total - share).abs() < 0.005);
    }

    // The slowest single message of any type is the slowest message overall.
    let slowest = mixed
        .by_message_type
        .iter()
        .map(|t| t.roundtrip_latency.max_ns)
        .max();
    assert_eq!(slowest, Some(mixed.roundtrip_latency.max_ns));

    let single = runner.evaluate_single_run(ProtocolType::Sbe, &Scenario::OrderBookSmall, 42, 0);
    assert!(single.by_message_type.is_empty());
}

#[test]
fn test_network_run() {
    let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
    let address = listener.local_addr().unwrap();
    std::thread::spawn(move || serve(&listener, 0, &capture_environment()));

    let config = |protocol, load_cores| NetworkConfig {
        protocol,
        scenario: Scenario::MixedWorkload,
        seed: 42,
        rate: 5_000,
        messages: 2_000,
        load_cores,
    };
    let columns = NetworkRunResult::csv_header().split(',').count();
    let mut payload_bytes = std::collections::HashMap::new();

    let control = std::iter::once(None);
    for protocol in control.chain(ProtocolType::all().into_iter().map(Some)) {
        // run_client fails unless the server read every message correctly.
        let (result, server) = run_client(address, &config(protocol, 0)).unwrap();
        assert_eq!(result.total_latency.sample_count, 2_000);
        assert_eq!(result.decode_latency.sample_count, 2_000);
        assert!(result.achieved_rate <= 5_000.0);
        assert_eq!(result.to_csv_row().split(',').count(), columns);
        assert!(server["os"].is_string());

        let serialized = protocol.is_some();
        assert_eq!(result.encode_latency.max_ns > 0, serialized);
        assert_eq!(result.decode_latency.max_ns > 0, serialized);
        payload_bytes.insert(result.protocol_name, result.mean_payload_bytes);
    }
    // The control sends the same messages as SBE.
    assert_eq!(payload_bytes["raw"], payload_bytes["sbe"]);

    // Both sides must agree on the memory load.
    assert!(run_client(address, &config(None, 7)).is_err());
}
