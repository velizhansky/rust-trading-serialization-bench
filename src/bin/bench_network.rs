//! CLI for the network experiment: one side listens, the other connects and
//! measures one (protocol, scenario, rate, seed) combination.
//!
//! Exit codes: 0 = success, 1 = invalid arguments, 2 = benchmark error.

use rust_trading_serialization_bench::evaluation::environment::{
    capture_environment, check_environment,
};
use rust_trading_serialization_bench::evaluation::network::{
    NetworkConfig, NetworkRunResult, parse_protocol, run_client, serve,
};
use rust_trading_serialization_bench::evaluation::scenarios::Scenario;
use std::collections::HashMap;
use std::error::Error;
use std::fs;
use std::net::TcpListener;
use std::path::Path;
use std::process;

const USAGE: &str = "Usage:
  bench_network --listen <ip:port> [--load-cores <n>]
  bench_network --connect <ip:port> --protocol <name> --scenario <name> --rate <n> --seed <n> --output-dir <path>
                [--duration <s>] [--load-cores <n>]

Options:
  --protocol     json|bincode|rkyv|protobuf|flatbuffers|sbe, or raw: no serialization (control)
  --scenario     tick|order|book_small|book_medium|book_large|mixed|burst
  --rate         Messages per second
  --duration     Seconds to send for (default 4)
  --load-cores   Neighbouring cores running memory_load, must match on both sides (default 0)";

const OPTIONS: [&str; 9] = [
    "--listen",
    "--connect",
    "--protocol",
    "--scenario",
    "--rate",
    "--seed",
    "--duration",
    "--load-cores",
    "--output-dir",
];

struct Args(HashMap<String, String>);

impl Args {
    fn parse() -> Result<Self, String> {
        let mut values = HashMap::new();
        let mut args = std::env::args().skip(1);
        while let Some(name) = args.next() {
            if !OPTIONS.contains(&name.as_str()) {
                return Err(format!("Unknown argument: '{}'", name));
            }
            let value = args.next().ok_or(format!("{} requires a value", name))?;
            values.insert(name, value);
        }
        Ok(Self(values))
    }

    fn required(&self, name: &str) -> Result<&str, String> {
        let value = self.0.get(name).ok_or(format!("{} is required", name))?;
        Ok(value)
    }

    fn number(&self, name: &str, default: Option<u64>) -> Result<u64, String> {
        match (self.0.get(name), default) {
            (None, Some(default)) => Ok(default),
            _ => {
                let value = self.required(name)?;
                value
                    .parse()
                    .map_err(|_| format!("Invalid {}: '{}'", name, value))
            }
        }
    }
}

fn client_config(args: &Args) -> Result<NetworkConfig, String> {
    let protocol = args.required("--protocol")?;
    let scenario = args.required("--scenario")?;
    let rate = args.number("--rate", None)?;
    let duration = args.number("--duration", Some(4))?;
    if rate == 0 || duration == 0 {
        return Err("--rate and --duration must be positive".into());
    }
    Ok(NetworkConfig {
        protocol: parse_protocol(protocol)
            .ok_or_else(|| format!("Unknown protocol: '{}'", protocol))?,
        scenario: Scenario::from_short_name(scenario)
            .ok_or_else(|| format!("Unknown scenario: '{}'", scenario))?,
        seed: args.number("--seed", None)?,
        rate,
        messages: (rate * duration) as usize,
        load_cores: args.number("--load-cores", Some(0))? as usize,
    })
}

fn listen(address: &str, load_cores: usize) -> Result<(), Box<dyn Error>> {
    let environment = capture_environment();
    let listener = TcpListener::bind(address)?;
    println!("Listening on {}", listener.local_addr()?);
    Ok(serve(&listener, load_cores, &environment)?)
}

fn connect(address: &str, config: &NetworkConfig, output_dir: &str) -> Result<(), Box<dyn Error>> {
    let environment = capture_environment();
    let (result, server_environment) = run_client(address, config)?;
    if server_environment["git_commit"] != environment.git_commit
        || server_environment["rustc_version"] != environment.rustc_version
    {
        return Err("client and server were built from different code or compilers".into());
    }

    let load_prefix = match config.load_cores {
        0 => String::new(),
        n => format!("load{}_", n),
    };
    let name = format!(
        "run_net_{}{}_{}_{}_{}",
        load_prefix, result.protocol_name, result.scenario_name, result.rate, result.seed
    );
    let output_dir = Path::new(output_dir);
    fs::create_dir_all(output_dir)?;
    let json = serde_json::json!({
        "run": result,
        "environment": environment,
        "server_environment": server_environment,
    });
    fs::write(
        output_dir.join(format!("{}.json", name)),
        serde_json::to_string_pretty(&json)?,
    )?;
    // Written last: --resume treats the CSV as proof of a finished run.
    fs::write(
        output_dir.join(format!("{}.csv", name)),
        format!(
            "{}\n{}\n",
            NetworkRunResult::csv_header(),
            result.to_csv_row()
        ),
    )?;

    let total = &result.total_latency;
    println!(
        "{}\t{}\trate={}\tseed={}\tp50={:.1}us\tp99={:.1}us\tp999={:.1}us\tachieved={:.0}msg/s",
        result.protocol_name,
        result.scenario_name,
        result.rate,
        result.seed,
        total.median_ns as f64 / 1000.0,
        total.p99_ns as f64 / 1000.0,
        total.p999_ns as f64 / 1000.0,
        result.achieved_rate,
    );
    Ok(())
}

fn fail(code: i32, message: impl std::fmt::Display) -> ! {
    eprintln!("Error: {}", message);
    if code == 1 {
        eprintln!("\n{}", USAGE);
    }
    process::exit(code);
}

fn main() {
    let args = Args::parse().unwrap_or_else(|e| fail(1, e));
    for warning in check_environment() {
        eprintln!("{}", warning);
    }

    let outcome = if args.0.contains_key("--listen") {
        let load_cores = args
            .number("--load-cores", Some(0))
            .unwrap_or_else(|e| fail(1, e));
        listen(&args.0["--listen"], load_cores as usize)
    } else {
        let config = client_config(&args).unwrap_or_else(|e| fail(1, e));
        let address = args.required("--connect").unwrap_or_else(|e| fail(1, e));
        let output_dir = args.required("--output-dir").unwrap_or_else(|e| fail(1, e));
        connect(address, &config, output_dir)
    };
    if let Err(e) = outcome {
        fail(2, e);
    }
}
