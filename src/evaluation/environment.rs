//! Runtime environment capture and validation (Section IV-D.6).
//!
//! Captures CPU model, cache hierarchy, OS/kernel, Rust compiler version,
//! CPU governor, Turbo Boost state, timer resolution, and crate versions.
//! All captures are best-effort: returns "unknown" on unsupported platforms
//! (macOS development) rather than panicking.

use crate::evaluation::metrics::{LatencyRecorder, LatencyStats};
use serde::Serialize;
use std::process::Command;
use std::time::Instant;

#[derive(Debug, Clone, Serialize)]
pub struct EnvironmentInfo {
    // Hardware
    pub machine: String,
    pub cpu_model: String,
    pub cpu_cores: usize,
    pub cpu_threads: usize,
    pub l1_cache: String,
    pub l2_cache: String,
    pub l3_cache: String,
    pub memory_total_mb: u64,

    // OS
    pub os: String,
    pub kernel_version: String,

    /// Commit the binary was built from, with "-dirty" if the sources had changed.
    pub git_commit: String,

    // Rust toolchain and optimization (Section IV-D.6)
    pub rustc_version: String,
    pub cargo_profile: String,
    pub opt_level: String,
    pub lto: String,
    pub codegen_units: String,

    // CPU power management
    pub cpu_governor: String,
    pub turbo_boost: String,
    pub cpu_current_freq_mhz: String,

    /// Core the process is pinned to; governor and frequency are read from it.
    pub bench_core: usize,
    /// Hardware threads sharing that core, including itself.
    pub bench_core_threads: String,

    // Timer
    pub clocksource: String,
    /// Smallest non-zero interval seen between two consecutive clock reads: the
    /// cost of a read or the step of the clock, whichever is larger.
    pub timer_resolution_ns: u64,
    /// Measured latencies are multiples of this step (10 ns on EPYC 9R14).
    pub clock_step_ns: u64,
    /// What the benchmark records when nothing runs between its two clock reads.
    /// Part of every latency; the round trip contains it twice.
    pub empty_interval_p50_ns: u64,
    pub empty_interval_mean_ns: f64,
    /// Above zero if the clock step is longer than a clock read.
    pub empty_interval_zero_share: f64,

    // Crate versions
    pub serde_json_version: String,
    pub bincode_version: String,
    pub rkyv_version: String,
    pub prost_version: String,
    pub flatbuffers_version: String,
    pub hdrhistogram_version: String,

    // Benchmark config
    pub warmup_messages: usize,
    pub throughput_window_secs: u64,
    pub hdr_significant_digits: u8,

    // Hostname and timestamp
    pub hostname: String,
    pub capture_timestamp: String,
}

pub fn capture_environment() -> EnvironmentInfo {
    let empty_interval = measure_empty_interval();
    EnvironmentInfo {
        machine: read_file_trimmed("/sys/devices/virtual/dmi/id/product_name")
            .unwrap_or_else(|| "unknown".to_string()),
        cpu_model: read_cpu_model(),
        cpu_cores: read_cpu_cores(),
        cpu_threads: read_cpu_threads(),
        l1_cache: read_cache_size("index0", "index1"),
        l2_cache: read_cache_level("index2"),
        l3_cache: read_cache_level("index3"),
        memory_total_mb: read_memory_total_mb(),

        os: read_os_name(),
        kernel_version: read_kernel_version(),

        // Build-time captured via env!() from build.rs (Section IV-D.6).
        git_commit: env!("BUILD_GIT_COMMIT").to_string(),
        rustc_version: env!("BUILD_RUSTC_VERSION").to_string(),
        cargo_profile: env!("BUILD_PROFILE").to_string(),
        opt_level: env!("BUILD_OPT_LEVEL").to_string(),
        lto: env!("BUILD_LTO").to_string(),
        codegen_units: env!("BUILD_CODEGEN_UNITS").to_string(),

        cpu_governor: read_cpu_governor(),
        turbo_boost: read_turbo_boost(),
        cpu_current_freq_mhz: read_cpu_current_freq_mhz(),

        bench_core: bench_core(),
        bench_core_threads: read_file_trimmed(&format!(
            "/sys/devices/system/cpu/cpu{}/topology/thread_siblings_list",
            bench_core()
        ))
        .unwrap_or_else(|| "unknown".to_string()),

        clocksource: read_file_trimmed(
            "/sys/devices/system/clocksource/clocksource0/current_clocksource",
        )
        .unwrap_or_else(|| "unknown".to_string()),
        timer_resolution_ns: measure_timer_resolution(),
        clock_step_ns: clock_step(&measure_varied_intervals()),
        empty_interval_p50_ns: empty_interval.median_ns,
        empty_interval_mean_ns: empty_interval.mean_ns,
        empty_interval_zero_share: empty_interval.zero_share,

        // Crate versions parsed from Cargo.lock at build time (single source of truth).
        serde_json_version: env!("DEP_SERDE_JSON_VERSION").to_string(),
        bincode_version: env!("DEP_BINCODE_VERSION").to_string(),
        rkyv_version: env!("DEP_RKYV_VERSION").to_string(),
        prost_version: env!("DEP_PROST_VERSION").to_string(),
        flatbuffers_version: env!("DEP_FLATBUFFERS_VERSION").to_string(),
        hdrhistogram_version: env!("DEP_HDRHISTOGRAM_VERSION").to_string(),

        warmup_messages: 5_000,
        throughput_window_secs: 5,
        hdr_significant_digits: 3,

        hostname: read_hostname(),
        capture_timestamp: chrono::Utc::now().to_rfc3339(),
    }
}

/// Check if environment is suitable for accurate benchmarking.
/// Returns a list of warnings (empty = all good).
pub fn check_environment() -> Vec<String> {
    let mut warnings = Vec::new();
    let env = capture_environment();

    if env.cargo_profile != "release" {
        warnings.push("WARNING: Not running in release mode. Results will be inaccurate.".into());
    }
    if env.cpu_governor != "performance" && env.cpu_governor != "unknown" {
        warnings.push(format!(
            "WARNING: CPU governor is '{}', should be 'performance'.",
            env.cpu_governor
        ));
    }
    if env.turbo_boost == "enabled" {
        warnings.push("WARNING: Turbo Boost is enabled. Disable for stable measurements.".into());
    }

    warnings
}

// --- Helper functions (all best-effort, return "unknown" on failure) ---

fn read_file_trimmed(path: &str) -> Option<String> {
    std::fs::read_to_string(path)
        .ok()
        .map(|s| s.trim().to_string())
}

fn run_command(program: &str, args: &[&str]) -> Option<String> {
    Command::new(program)
        .args(args)
        .output()
        .ok()
        .and_then(|o| {
            if o.status.success() {
                String::from_utf8(o.stdout)
                    .ok()
                    .map(|s| s.trim().to_string())
            } else {
                None
            }
        })
}

fn read_cpu_model() -> String {
    // Linux: /proc/cpuinfo
    if let Some(cpuinfo) = read_file_trimmed("/proc/cpuinfo") {
        for line in cpuinfo.lines() {
            if line.starts_with("model name")
                && let Some(val) = line.split(':').nth(1)
            {
                return val.trim().to_string();
            }
        }
    }
    // Linux on ARM: /proc/cpuinfo has no model name, lscpu decodes the part number
    if let Some(lscpu) = run_command("lscpu", &[]) {
        for line in lscpu.lines() {
            if let Some(val) = line.trim().strip_prefix("Model name:")
                && val.trim() != "-"
            {
                return val.trim().to_string();
            }
        }
    }
    // macOS: sysctl
    run_command("sysctl", &["-n", "machdep.cpu.brand_string"])
        .unwrap_or_else(|| "unknown".to_string())
}

fn read_cpu_cores() -> usize {
    // Linux
    if let Some(cpuinfo) = read_file_trimmed("/proc/cpuinfo") {
        let mut cores = std::collections::HashSet::new();
        let mut phys_id = String::new();
        for line in cpuinfo.lines() {
            if line.starts_with("physical id") {
                if let Some(val) = line.split(':').nth(1) {
                    phys_id = val.trim().to_string();
                }
            } else if line.starts_with("core id")
                && let Some(val) = line.split(':').nth(1)
            {
                cores.insert(format!("{}:{}", phys_id, val.trim()));
            }
        }
        if !cores.is_empty() {
            return cores.len();
        }
    }
    // Linux on ARM: /proc/cpuinfo has no core ids
    if let Some(list) = run_command("lscpu", &["-p=CORE,SOCKET"]) {
        return list
            .lines()
            .filter(|l| !l.starts_with('#'))
            .collect::<std::collections::HashSet<_>>()
            .len();
    }
    // macOS
    run_command("sysctl", &["-n", "hw.physicalcpu"])
        .and_then(|s| s.parse().ok())
        .unwrap_or(0)
}

fn read_cpu_threads() -> usize {
    // Linux
    if let Some(cpuinfo) = read_file_trimmed("/proc/cpuinfo") {
        let count = cpuinfo
            .lines()
            .filter(|l| l.starts_with("processor"))
            .count();
        if count > 0 {
            return count;
        }
    }
    // macOS
    run_command("sysctl", &["-n", "hw.logicalcpu"])
        .and_then(|s| s.parse().ok())
        .unwrap_or(0)
}

fn read_cache_size(index_d: &str, index_i: &str) -> String {
    let base = "/sys/devices/system/cpu/cpu0/cache";
    let d_size = read_file_trimmed(&format!("{}/{}/size", base, index_d));
    let i_size = read_file_trimmed(&format!("{}/{}/size", base, index_i));
    match (d_size, i_size) {
        (Some(d), Some(i)) => format!("{}D + {}I", d, i),
        (Some(d), None) => d,
        _ => {
            // macOS
            let l1d = run_command("sysctl", &["-n", "hw.l1dcachesize"])
                .and_then(|s| s.parse::<u64>().ok())
                .map(|b| format!("{}K", b / 1024));
            let l1i = run_command("sysctl", &["-n", "hw.l1icachesize"])
                .and_then(|s| s.parse::<u64>().ok())
                .map(|b| format!("{}K", b / 1024));
            match (l1d, l1i) {
                (Some(d), Some(i)) => format!("{}D + {}I", d, i),
                _ => "unknown".to_string(),
            }
        }
    }
}

fn read_cache_level(index: &str) -> String {
    let path = format!("/sys/devices/system/cpu/cpu0/cache/{}/size", index);
    if let Some(size) = read_file_trimmed(&path) {
        return size;
    }
    // macOS fallback
    let sysctl_key = match index {
        "index2" => "hw.l2cachesize",
        "index3" => "hw.l3cachesize",
        _ => return "unknown".to_string(),
    };
    run_command("sysctl", &["-n", sysctl_key])
        .and_then(|s| s.parse::<u64>().ok())
        .map(|b| {
            if b >= 1024 * 1024 {
                format!("{}M", b / (1024 * 1024))
            } else {
                format!("{}K", b / 1024)
            }
        })
        .unwrap_or_else(|| "unknown".to_string())
}

fn read_memory_total_mb() -> u64 {
    // Linux
    if let Some(meminfo) = read_file_trimmed("/proc/meminfo") {
        for line in meminfo.lines() {
            if line.starts_with("MemTotal:") {
                let parts: Vec<&str> = line.split_whitespace().collect();
                if parts.len() >= 2
                    && let Ok(kb) = parts[1].parse::<u64>()
                {
                    return kb / 1024;
                }
            }
        }
    }
    // macOS
    run_command("sysctl", &["-n", "hw.memsize"])
        .and_then(|s| s.parse::<u64>().ok())
        .map(|b| b / (1024 * 1024))
        .unwrap_or(0)
}

fn read_os_name() -> String {
    // Linux
    if let Some(release) = read_file_trimmed("/etc/os-release") {
        for line in release.lines() {
            if line.starts_with("PRETTY_NAME=") {
                return line
                    .trim_start_matches("PRETTY_NAME=")
                    .trim_matches('"')
                    .to_string();
            }
        }
    }
    // macOS
    run_command("sw_vers", &["-productName"])
        .and_then(|name| {
            run_command("sw_vers", &["-productVersion"]).map(|ver| format!("{} {}", name, ver))
        })
        .unwrap_or_else(|| "unknown".to_string())
}

fn read_kernel_version() -> String {
    run_command("uname", &["-r"]).unwrap_or_else(|| "unknown".to_string())
}

/// First core this process may run on: the pinned core under `taskset`.
fn bench_core() -> usize {
    read_file_trimmed("/proc/self/status")
        .and_then(|status| {
            let list = status
                .lines()
                .find_map(|l| l.strip_prefix("Cpus_allowed_list:"))?;
            list.trim().split([',', '-']).next()?.parse().ok()
        })
        .unwrap_or(0)
}

fn read_cpufreq(name: &str) -> Option<String> {
    read_file_trimmed(&format!(
        "/sys/devices/system/cpu/cpu{}/cpufreq/{}",
        bench_core(),
        name
    ))
}

fn read_cpu_governor() -> String {
    read_cpufreq("scaling_governor").unwrap_or_else(|| "unknown".to_string())
}

fn read_turbo_boost() -> String {
    // Intel pstate
    if let Some(val) = read_file_trimmed("/sys/devices/system/cpu/intel_pstate/no_turbo") {
        return match val.as_str() {
            "1" => "disabled".to_string(),
            "0" => "enabled".to_string(),
            _ => "unknown".to_string(),
        };
    }
    // AMD boost
    if let Some(val) = read_file_trimmed("/sys/devices/system/cpu/cpufreq/boost") {
        return match val.as_str() {
            "0" => "disabled".to_string(),
            "1" => "enabled".to_string(),
            _ => "unknown".to_string(),
        };
    }
    // The kernel exposes no switch, e.g. on ARM servers
    if cfg!(target_os = "linux") {
        return "not available".to_string();
    }
    "unknown".to_string()
}

fn read_cpu_current_freq_mhz() -> String {
    // Linux: current CPU frequency from cpufreq
    if let Some(khz) = read_cpufreq("scaling_cur_freq")
        && let Ok(khz_val) = khz.parse::<u64>()
    {
        return format!("{}", khz_val / 1000);
    }
    // macOS: sysctl hw.cpufrequency (base frequency in Hz)
    run_command("sysctl", &["-n", "hw.cpufrequency"])
        .and_then(|s| s.parse::<u64>().ok())
        .map(|hz| format!("{}", hz / 1_000_000))
        .unwrap_or_else(|| "unknown".to_string())
}

fn measure_timer_resolution() -> u64 {
    let mut min_delta = u64::MAX;
    for _ in 0..1000 {
        let t1 = Instant::now();
        let t2 = Instant::now();
        let delta = t2.duration_since(t1).as_nanos() as u64;
        if delta > 0 && delta < min_delta {
            min_delta = delta;
        }
    }
    if min_delta == u64::MAX { 0 } else { min_delta }
}

/// Intervals of many different lengths, up to a few hundred nanoseconds.
fn measure_varied_intervals() -> Vec<u64> {
    (0..10_000u64)
        .map(|n| {
            let start = Instant::now();
            for i in 0..n % 500 {
                std::hint::black_box(i);
            }
            start.elapsed().as_nanos() as u64
        })
        .collect()
}

/// Largest step (up to 100 ns) such that 99% of the intervals are its multiples.
/// A tenth of the step is allowed for rounding to whole nanoseconds.
pub fn clock_step(intervals: &[u64]) -> u64 {
    let is_multiple = |interval: u64, step: u64| {
        let rest = interval % step;
        rest.min(step - rest) * 10 <= step
    };
    (2..=100)
        .rev()
        .find(|&step| {
            let multiples = intervals.iter().filter(|&&i| is_multiple(i, step)).count();
            multiples * 100 >= intervals.len() * 99
        })
        .unwrap_or(1)
}

fn measure_empty_interval() -> LatencyStats {
    let mut recorder = LatencyRecorder::new();
    for _ in 0..100_000 {
        let start = Instant::now();
        recorder.record(start.elapsed());
    }
    recorder.finalize()
}

fn read_hostname() -> String {
    // Try /etc/hostname first (Linux)
    if let Some(h) = read_file_trimmed("/etc/hostname")
        && !h.is_empty()
    {
        return h;
    }
    run_command("hostname", &[]).unwrap_or_else(|| "unknown".to_string())
}
