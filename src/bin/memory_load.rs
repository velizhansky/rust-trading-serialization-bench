//! Background load on the shared cache and memory.
//!
//! Repeatedly reads and writes one word in every cache line of a private
//! buffer. With a buffer as large as the L3 cache this keeps evicting lines
//! other cores hold there and uses up memory bandwidth. One process loads one
//! core; scripts/run_experiment.sh --load starts and pins them.
//!
//! Usage: memory_load <buffer size in KiB>

use std::hint::black_box;
use std::os::unix::process::parent_id;
use std::process;
use std::time::{Duration, Instant};

const REPORT_INTERVAL: Duration = Duration::from_secs(10);

/// 64 bytes, the cache line size on all benchmark machines.
#[repr(align(64))]
#[derive(Clone)]
struct CacheLine([u64; 8]);

fn main() {
    let lines = std::env::args()
        .nth(1)
        .and_then(|kib| kib.parse::<usize>().ok())
        .map_or(0, |kib| kib * 1024 / size_of::<CacheLine>());
    if lines == 0 {
        eprintln!("Usage: memory_load <buffer size in KiB>");
        process::exit(1);
    }

    // Non-zero, so that every page is backed by its own physical memory.
    let mut buffer = vec![CacheLine([1; 8]); lines];
    let parent = parent_id();
    let mut reported = Instant::now();
    let mut passes = Vec::new();

    // Stop when the script that started this process is gone.
    while parent_id() == parent {
        let started = Instant::now();
        for line in black_box(&mut buffer).iter_mut() {
            line.0[0] = line.0[0].wrapping_add(1);
        }
        passes.push(started.elapsed());

        if reported.elapsed() >= REPORT_INTERVAL {
            // The median ignores passes during which the script paused this process.
            passes.sort_unstable();
            let pass = passes[passes.len() / 2].as_secs_f64();
            let bytes = lines * size_of::<CacheLine>();
            println!(
                "pid={} updated {:.1} GB/s",
                process::id(),
                bytes as f64 / 1e9 / pass
            );
            reported = Instant::now();
            passes.clear();
        }
    }
}
