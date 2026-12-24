# Tail-Aware Evaluation of Serialization Protocols in Rust for Latency-Sensitive Trading Workloads

Supplementary code and data for the paper:

> P. Velizhansky, "Tail-Aware Evaluation of Serialization Protocols in Rust for Latency-Sensitive Trading Workloads."

This repository contains the complete benchmark implementation, raw experimental data, and analysis pipeline required to reproduce the results reported in the paper.

## Overview

The benchmark evaluates six serialization protocols across seven trading-domain workloads, focusing on tail latency behavior (p99–p99.99) rather than mean/median performance. The evaluation uses a structured multi-criteria framework with three custom metrics: Tail Amplification Ratio (TAR), Tail Latency Profile (TLP), and Latency Stability Coefficient (LSC).

### Protocols

| Protocol | Encoding | Access Model | Rust Crate |
|----------|----------|-------------|------------|
| JSON | Text, self-describing | Traditional | `serde_json` via `serde` |
| Bincode | Binary, varint-encoded | Traditional | `bincode-next` 2.x via `serde` |
| rkyv | Binary, archived layout | Zero-copy | `rkyv` |
| Protobuf | Binary, varint-encoded | Traditional | `prost` |
| FlatBuffers | Binary, offset-based | Zero-copy | `flatbuffers` (official codegen) |
| SBE | Binary, fixed-offset | Zero-copy | `trading_sbe` (generated, see [SBE codecs](#sbe-codecs)) |

### Evaluation Scenarios

| ID | Scenario | Message Type | Messages |
|----|----------|-------------|----------|
| S1 | Tick Streaming | Tick (8 fields, fixed-size) | 1,000,000 |
| S2 | Order Entry | Order (9 fields, 2 var-length strings) | 500,000 |
| S3 | OrderBook Small | OrderBook (5 levels per side) | 100,000 |
| S4 | OrderBook Medium | OrderBook (20 levels per side) | 100,000 |
| S5 | OrderBook Large | OrderBook (100 levels per side) | 100,000 |
| S6 | Mixed Workload | 70% ticks, 20% orders, 6/2/2% books | 1,000,000 |
| S7 | Burst Traffic | 90% mixed + 10% tick burst | 1,000,000 |

### Experimental Design

Full factorial: **6 protocols × 7 scenarios × 30 seeds = 1,260 independent runs**. Each run is a separate OS process to ensure clean allocator state. Seeds 42–71 via ChaCha12 PRNG (`StdRng`) produce deterministic, reproducible message sequences.

The design is repeated on three servers. Three more experiments measure [partial access](#partial-access), [cache and memory load](#cache-and-memory-load), and requests over a [network](#network); they do not enter the ranking.

### Servers

AWS bare metal, December 2026: Ubuntu 24.04.5, Linux 7.0.0, Rust 1.94.0.

| Name | Data | Instance | Processor | Cores | L3 cache | Clock step |
|------|------|----------|-----------|-------|----------|------------|
| Xeon | `results/xeon/` | `c7i.metal-24xl`, two for the network | Intel Xeon Platinum 8488C | 48 | 105 MB | 1 ns |
| EPYC | `results/amd/` | `c7a.metal-48xl` | AMD EPYC 9R14, two sockets | 2 × 96 | 32 MB per 8 cores | 10 ns |
| Graviton | `results/arm/` | `c7g.metal` | AWS Graviton3 (Neoverse V1) | 64 | 32 MB | 1 ns |

The files directly in `results/` are the March 2026 experiment on an Intel Core i7-8700: 5 protocols without SBE, 1,050 runs, an older version of the code. They are kept for reference and are not used in `analysis/output/`. `results/xeon/march_code/` is that version of the code (commit `5b17863`) on the new Xeon, which separates the effect of the code changes from that of the hardware.

## Repository Structure

```
├── src/
│   ├── messages/              # Domain types: Tick, Order, OrderBook
│   │   ├── tick.rs            # 8-field fixed-size market data message
│   │   ├── order.rs           # 9-field order with variable-length strings
│   │   └── order_book.rs      # Nested variable-depth price level arrays
│   ├── protocols/             # Encode, decode, and zero-copy access per protocol
│   │   ├── json.rs
│   │   ├── bincode.rs
│   │   ├── rkyv.rs            # Zero-copy: buffer validation + field traversal
│   │   ├── protobuf.rs
│   │   ├── flatbuffers.rs     # Zero-copy: buffer validation + field traversal
│   │   └── sbe.rs             # Zero-copy: bounds-checked field traversal
│   ├── evaluation/
│   │   ├── scenarios.rs       # 7 deterministic workload generators
│   │   ├── metrics.rs         # HDR histogram, TAR, TLP, LSC, size, throughput
│   │   ├── runner.rs          # 3-phase measurement: warmup → throughput → latency
│   │   ├── network.rs         # Scheduled requests over TCP between two machines
│   │   └── environment.rs     # Runtime environment capture and validation
│   ├── bin/
│   │   ├── bench_single_run.rs  # CLI binary for one (protocol, scenario, seed)
│   │   ├── bench_network.rs     # Client and server for the network experiment
│   │   └── memory_load.rs       # Background load on the shared cache and memory
│   ├── main.rs
│   └── lib.rs
├── crates/
│   └── trading_sbe/           # Generated SBE codecs (do not edit by hand)
├── schemas/
│   ├── trading.proto          # Protobuf schema (3 message types)
│   ├── trading.fbs            # FlatBuffers schema (3 message types)
│   └── trading.xml            # SBE schema (3 message types)
├── tests/
│   ├── serialization_correctness.rs  # Roundtrip, edge cases, access, SBE layout (19 tests)
│   ├── scenarios_validation.rs       # Determinism, distributions, ranges (11 tests)
│   ├── metrics_validation.rs         # TAR, LSC, percentiles, CSV format, clock step (11 tests)
│   └── runner_validation.rs          # Measurement phases, access modes, per-type stats, network (10 tests)
├── scripts/
│   ├── setup_environment.sh   # One-time server setup (governor, turbo, packages)
│   ├── run_experiment.sh      # Full 1,260-run orchestrator with CPU pinning
│   └── run_quick_test.sh      # Quick validation: 12 runs
├── analysis/
│   ├── analyze.py             # BCa bootstrap CI, composite scores, sensitivity
│   ├── paper_tables.py        # Result tables of the paper and its supplement
│   ├── lib/                   # Bootstrap, scoring, sensitivity, LaTeX tables
│   ├── output/                # Generated plots and tables, a directory per server
│   └── requirements.txt
├── results/
│   ├── xeon/, amd/, arm/      # One directory per server
│   │   ├── full/              # Main experiment, 1,260 runs
│   │   │   ├── all_runs.csv      # Raw metrics, one row per run
│   │   │   ├── environment.json  # Captured hardware/software/config metadata
│   │   │   ├── run_order.txt     # Planned order of the runs (randomized)
│   │   │   └── raw_runs.zip      # Per-run CSV and JSON files
│   │   ├── partial/           # Partial access, 1,080 runs
│   │   ├── load/              # Cache and memory load, 1,080 runs
│   │   ├── net/, net_load/    # Network, 1,260 and 210 runs (Xeon only)
│   │   ├── march_code/        # March 2026 code, 1,050 runs (Xeon only)
│   │   └── system.txt, setup.log  # Processor, kernel and memory details, setup output
│   └── all_runs.csv, ...      # March 2026 experiment
├── build.rs                   # FlatBuffers/Protobuf codegen + build-time env capture
├── Cargo.toml
└── Cargo.lock                 # Pinned dependency versions for reproducibility
```

## Prerequisites

**System packages** (Ubuntu 24.04):

```bash
sudo apt install build-essential cmake protobuf-compiler
```

**flatc** 25.12.19, the same version as the `flatbuffers` crate. The Ubuntu package (2.0.8) is too old: its generated code does not compile. The automated setup below builds the right version from source; on macOS use `brew install flatbuffers`.

**Rust** 1.94.0 (edition 2024). `rust-toolchain.toml` pins this version, and rustup downloads it on the first build if it is missing:

```bash
curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --default-toolchain 1.94.0
```

**Python** (for analysis only):

```bash
pip install -r analysis/requirements.txt
```

Alternatively, run the automated setup, which covers everything except the Python packages for the analysis:

```bash
sudo bash scripts/setup_environment.sh
```

This installs the system packages, `flatc` and Rust, configures the CPU governor to `performance`, disables Turbo Boost, deep sleep of idle cores and delayed network interrupts, stops `irqbalance`, moves device interrupts off the benchmark core, and builds the project. `irqbalance` stays disabled after a reboot (undo with `sudo systemctl enable --now irqbalance`); the other settings are lost, so run the script again after one.

## Build

```bash
cargo build --release
```

The build script (`build.rs`) compiles Protobuf and FlatBuffers schemas from `schemas/` and captures compiler version, optimization level, LTO setting, and all dependency versions from `Cargo.lock` at compile time.

### SBE codecs

`crates/trading_sbe` is generated code; do not edit it by hand. It is produced from `schemas/trading.xml` by the reference [SBE generator](https://github.com/aeron-io/simple-binary-encoding) by Real Logic (version 1.42.1) and committed because the generator requires Java, which is not needed to build or run the benchmark. After changing the schema, regenerate it with:

```bash
curl -fLO https://repo1.maven.org/maven2/uk/co/real-logic/sbe-all/1.42.1/sbe-all-1.42.1.jar
java --add-opens java.base/jdk.internal.misc=ALL-UNNAMED \
  -Dsbe.target.language=Rust -Dsbe.output.dir=crates \
  -jar sbe-all-1.42.1.jar schemas/trading.xml
```

## Tests

```bash
cargo test
```

The test suite (51 tests) validates:

- **Serialization correctness**: roundtrip encode→decode for all 6 protocols × 3 message types on generated messages and edge cases (integer limits, empty and non-ASCII strings, empty and deep order books), the access path used in the benchmark, and the SBE wire layout
- **Scenario generation**: determinism across runs, correct message counts, mixed workload distribution within tolerance, burst traffic structure, order book depth (5, 20 and 100 levels), symbol/client_order_id string length ranges, shared instrument ID set across message types
- **Metrics**: percentile accuracy, tail amplification ratio computation, jitter coefficient, LSC (MAD/median) exact computation and CV fallback, round-trip histogram additivity, CSV column count consistency, clock step detection
- **Runner**: measurement phase ordering, amplification computation, throughput no-wrap-around invariant, corpus exhaustion flag consistency, network runs over loopback for every protocol

## Reproducing the Experiment

### Full Experiment

```bash
# 1. Set up the benchmark environment (one-time, requires sudo)
sudo bash scripts/setup_environment.sh

# 2. Run all 1,260 benchmarks with CPU pinning to core 2
bash scripts/run_experiment.sh
```

On the servers above this took 18 to 20 minutes, partial access 13 to 14, cache and memory load 23 to 27, and the network about 94 minutes without load plus 16 with it.

The orchestrator:
- Runs each (protocol, scenario, seed) combination as a separate process via `taskset -c 2`
- Randomizes the order in blocks: all protocols for one (scenario, seed) run back to back, with blocks and protocols shuffled; the order is saved to `run_order.txt`
- Performs pre-flight checks: binary matches the repository, smoke test, clock, CPU governor, Turbo Boost, deep sleep
- Reports progress every 10 runs with estimated time remaining
- Checks that every planned run left its CSV and JSON, merges the CSVs into `all_runs.csv` and copies `environment.json`
- Supports `--resume` to continue after interruption. A directory whose `run_order.txt` differs from the requested plan is refused, so runs of two experiments never mix

### Quick Validation

```bash
bash scripts/run_quick_test.sh
```

Runs 2 protocols × 2 scenarios × 3 seeds = 12 runs for a fast sanity check.

### Partial Access

```bash
bash scripts/run_experiment.sh --mode partial
```

By default the decode phase reads every field. This experiment compares that with reading only the first ask price of an order book, which shows what zero-copy formats gain when a consumer needs a single field: 6 protocols × 3 order book scenarios × 30 seeds × 2 ways of reading = 1,080 runs. JSON, Bincode and Protobuf still decode the whole message; rkyv and FlatBuffers still validate the buffer first.

### Cache and Memory Load

```bash
bash scripts/run_experiment.sh --load 7
```

Compares the benchmark on an otherwise idle machine and while 7 neighbouring cores keep reading and writing buffers as large as the L3 cache: 6 protocols × 3 scenarios (tick, book_large, mixed) × 30 seeds × 2 = 1,080 runs. The loaded cores share the L3 and the memory bandwidth with the benchmark core, so the result is their joint effect; the second hardware thread of the benchmark core stays idle. 7 is the most an 8-core EPYC cache group allows, so every machine can use the same number. Linux only. The load processes are paused during the runs without load. The bandwidth each core reaches is logged to `load.log`.

In this experiment and in the previous one both sides of the comparison run in the same randomized blocks, so slow drift of the machine does not look like an effect.

### Network

Two machines in the same cluster placement group. The server must be reachable only from the client: the protocol has no authentication.

```bash
# On the server
bash scripts/run_experiment.sh --listen <private-ip>:7000

# On the client
bash scripts/run_experiment.sh --connect <private-ip>:7000
```

The client encodes a message and sends it over TCP; the server reads every field and returns an 8-byte acknowledgement. Latency counts from the moment a message was due to be sent, so queueing behind slow messages is included. 7 protocols × 2 scenarios (tick, book_large) × 3 rates (1,000, 5,000 and 20,000 messages/s) × 30 seeds = 1,260 runs. The seventh protocol, `raw`, is the control: the same bytes as in the SBE runs, encoded in advance and not read by the server.

With `--load 7` on both sides the same is repeated under memory load for book_large at 5,000 messages/s (210 runs).

Each run sends for 4 seconds after 5,000 warmup messages. Results go to `run_net_*.csv` with their own columns: `total_*` (due time to acknowledgement), `start_delay_*` (how late the client started a message), `encode_*`, `decode_*` (measured on the server), `achieved_rate` and `payload_mean_bytes` (encoded message without the 16-byte frame header and padding). The JSON files hold the environment of both machines; a run fails if they were built from different code or compilers.

### Custom Runs

```bash
# Single run
taskset -c 2 ./target/release/bench_single_run \
  --protocol rkyv --scenario tick --seed 42 --run-index 0 \
  --output-dir results/custom/

# Custom subset via orchestrator
bash scripts/run_experiment.sh \
  --protocols "rkyv flatbuffers" \
  --scenarios "tick order" \
  --seeds 42 46
```

## Analysis Pipeline

For one machine:

```bash
python analysis/analyze.py --input <results>/all_runs.csv --output <directory>
```

For several machines, give each file a name. Every machine gets its own subdirectory, followed by a comparison between them. The other experiments have their own options and use the same names. This command produced `analysis/output/`:

```bash
python analysis/analyze.py \
  --input Xeon=results/xeon/full/all_runs.csv EPYC=results/amd/full/all_runs.csv Graviton=results/arm/full/all_runs.csv \
  --partial Xeon=results/xeon/partial/all_runs.csv EPYC=results/amd/partial/all_runs.csv Graviton=results/arm/partial/all_runs.csv \
  --load Xeon=results/xeon/load/all_runs.csv EPYC=results/amd/load/all_runs.csv Graviton=results/arm/load/all_runs.csv \
  --network Xeon=results/xeon/net/all_runs.csv Xeon=results/xeon/net_load/all_runs.csv \
  --output analysis/output/
```

The input must come from the main experiment; files with partial access or memory load runs are rejected. The other experiments do not enter the composite score. Partial access and memory load are compared, seed by seed, with the baseline runs in the same file; network runs are compared with the control and, in `network_pairs.csv`, with each other. The difference from the control is not the time of the codec: formats other than SBE also send a different number of bytes. The separately measured `encode_*` and `decode_*` show the codec alone. The breakdown of S6 and S7 by message type comes from the per-run JSON files: each is read from the directory of the input or, if it is not there, from its `raw_runs.zip`. The analysis stops if only some of the runs have it.

The pipeline:
1. Loads and validates `all_runs.csv` (30 runs per protocol and scenario)
2. Computes aggregated metrics with BCa bootstrap confidence intervals (10,000 resamples)
3. Normalizes metrics and computes composite scores for three usage profiles (tail-sensitive, balanced, throughput-oriented)
4. Runs directional sweep sensitivity analysis
5. Runs Monte Carlo robustness check (10,000 Dirichlet weight samples)
6. Generates LaTeX tables (per-scenario results, composite scores, Monte Carlo summary)
7. Generates publication-ready plots (tail latency profiles, TAR comparison, complexity scaling, Monte Carlo robustness, directional sweep)
8. Tests differences between protocols, repeats the ranking with other methods and weights, and compares machines if there are several

### Significance

Protocols run on the same seeds, so runs are compared in pairs with the exact Wilcoxon signed-rank test. P-values are Holm-adjusted over all protocol pairs and scenarios of a metric. Effect size is the median paired ratio with a 95% CI, plus Cliff's delta. Across machines, a protocol pair `agree`s if its difference is significant in the same direction on all of them, is in `conflict` if the directions differ, and is `inconclusive` otherwise.

### Ranking Robustness

The composite score is a weighted sum, and its weights are a choice. The analysis therefore repeats the ranking with TOPSIS, a weighted product and a weighted rank sum, leaves out each metric and JSON in turn, and draws random weights that keep only the priority order of a profile (for example TLP > TAR > LSC > SE and TP). Whether the ranking survives repeating the measurements is a separate question, answered by resampling the seeds with method and weights fixed.

The weighted product needs every metric to be above zero, and a paired ratio needs a denominator above zero in every run. On EPYC the median LSC of SBE is 0 in S3 and S4: in most runs at least half of the recorded latencies equal the median. This is consistent with the clock step of about 10 ns and does not show that there is no spread. There the weighted product has no result, and its mean Kendall correlation covers the other five scenarios; 27 of the 105 LSC comparisons on EPYC have a test but no ratio.

### Outputs

In `analysis/output/<machine>/`, or directly in the output directory for a single unnamed input:

- `aggregated_metrics.csv` — per-protocol, per-scenario aggregated metrics with 95% CI
- `plots/*.png` (and `.pdf` for the paper) — 11 figures, plus one for each other experiment. They are drawn at printed size with 8 pt text: include them without scaling
- `tables/*.tex` — 19 LaTeX tables, plus one for each other experiment
- `ranking_variants.csv`, `weight_robustness.csv` — best protocol under other methods, inputs and weights; ties are shared
- `seed_robustness.csv` — how often the best protocol stays the same when the 30 runs are resampled
- `significance.csv` — every protocol pair, scenario and metric: medians, ratio, effect size, p-values
- `message_types.csv`, `partial_access.csv`, `memory_load.csv`, `network.csv`, `network_pairs.csv` — other experiments. TAR is left out where the median is below the timer step, and network p99.9 where fewer than 10 messages of a run lie above it (1,000 messages/s)

In `analysis/output/` itself, for several machines: `machine_agreement.csv` and `machine_ranks.tex`, the comparison between them.

### Tables of the Paper

The result tables of the paper and its supplement combine the three servers. They are built from `results/` and `analysis/output/`, so run the analysis first:

```bash
python analysis/paper_tables.py --output <directory>
```

## Data Format

### `all_runs.csv`

Each row represents one benchmark run:

| Columns | Description |
|---------|-------------|
| `protocol`, `scenario`, `seed`, `run_index` | Run identification |
| `encode_p50_ns` ... `encode_tar_p9999` | Encode latency distribution (12 columns) |
| `decode_p50_ns` ... `decode_tar_p9999` | Decode latency distribution (12 columns) |
| `rt_p50_ns` ... `rt_tar_p9999` | Round-trip latency distribution + LSC (13 columns) |
| `size_median` ... `size_max` | Serialized message size (4 columns) |
| `throughput_msg_sec`, `throughput_bytes_sec` | Throughput (2 columns) |
| `throughput_corpus_exhausted`, `throughput_processed` | Throughput diagnostics (2 columns) |
| `total_messages`, `warmup_messages`, `measured_messages` | Message counts (3 columns) |
| `access_mode` | `full` or `partial`; absent in the March 2026 data, which is all `full` |
| `load_cores` | Neighbouring cores under memory load, 0 in the main experiment; absent in the March 2026 data |
| `encode_zero_share`, `decode_zero_share`, `rt_zero_share` | Share of messages the clock measured as 0 ns; absent in the March 2026 data |

TAR and LSC divide by the median. If it is 0 ns, below the clock step, they are `NaN`, and the analysis leaves the scenario out of the ranking and the protocol out of the tests of these metrics. The March 2026 data has no such runs.

### Per-run JSON files

Each run also writes a JSON file with the same metrics. For the mixed scenarios (S6, S7) it adds `by_message_type`: encode, decode and round-trip latency for ticks, orders and each order book depth separately.

The field `lsc` is MAD/median only for the round trip and the network total. The analysis uses the round-trip value (`rt_lsc`); `total_lsc` is recorded but not analyzed. For encode, decode and start delay the single latencies are not kept, and `lsc` holds the coefficient of variation instead.

### `environment.json`

Hardware/software metadata captured programmatically at the start of a run. This file is a copy from one run, the first by file name and not by time; every per-run JSON file has its own. Includes CPU model, cache hierarchy, OS/kernel versions, Rust compiler version, optimization settings, CPU governor and Turbo Boost state, clock source, the commit the binary was built from, and exact dependency versions parsed from `Cargo.lock`.

`timer_resolution_ns` is the smallest non-zero interval between two clock reads in a row, so it includes the cost of a read. `clock_step_ns` is an estimate of the step in which the clock advances, from 10,000 intervals of different lengths: 1 ns or less on Xeon and Graviton, where it is recorded as 1, but about 10 ns on EPYC. Percentiles there are not always multiples of 10 ns, because intervals are rounded to whole nanoseconds and the histograms group values above 2,048 ns. `empty_interval_*` is what the benchmark records when nothing runs between its two reads. This time is part of every latency, and the round trip contains it twice.

## Measurement Procedure

Each run follows a three-phase protocol (see the methodology section of the paper):

1. **Warmup** (5,000 messages) — exercises the same encode + access code path; results discarded
2. **Throughput** — single forward pass over post-warmup messages within a 5-second window; no wrap-around; the clock is read once per 1,000 messages
3. **Latency** — per-message encode/decode/round-trip timing into three separate HDR histograms (3 significant digits)

For zero-copy protocols (rkyv, FlatBuffers, SBE), the "decode" phase reads every field in place without allocating owned structures. rkyv and FlatBuffers validate the buffer first; the SBE decoder only bounds-checks each read.

Every message is encoded into a new buffer, and the result is the buffer that the library itself wrote to, without a copy into another one.

## Experimental Controls

- **CPU pinning**: all measurements on core 2 via `taskset`
- **CPU governor**: `performance` on Xeon and EPYC. Graviton offers no control of the frequency; its runs record the governor as `unknown`
- **Turbo Boost**: disabled on Xeon and EPYC; Graviton has no such switch (`not available`)
- **Process isolation**: each run is a separate OS process (clean allocator state). In the network experiment this holds for the client; one server process handles all runs without load and another all runs under load
- **Idle states**: those with a wake-up time above 10 µs disabled (C6 on Xeon, C2 on EPYC). With C6 enabled, a network round trip on a trial Xeon server took 330 µs instead of 56 µs
- **Network interrupts**: sent without delay (`ethtool -C <interface> adaptive-rx off rx-usecs 0 tx-usecs 0`)
- **Interrupt isolation**: `irqbalance` disabled, device interrupts moved off the benchmark core and its second hardware thread (except those the kernel does not let move)
- **Compiler optimization**: `opt-level = 3`, LTO = thin, `codegen-units = 1`
- **Dead code prevention**: `std::hint::black_box()` on all decode/access results
- **Deterministic PRNG**: ChaCha12 (`StdRng` of `rand` 0.9.2), seeds 42–71, message sequences reproducible from seed + parameters

## Crate Note

The benchmark uses `bincode-next` 2.0.4, a fork of the original `bincode` crate, with its standard configuration (little-endian, variable-length integers). The code and this README refer to it as "Bincode."

## Citation

```bibtex
@misc{velizhansky2026tailaware,
  author    = {Velizhansky, Pavel},
  title     = {Tail-Aware Evaluation of Serialization Protocols in {Rust}
               for Latency-Sensitive Trading Workloads},
  url       = {https://github.com/velizhansky/rust-trading-serialization-bench}
}
```

## License

MIT License. See [LICENSE](LICENSE).