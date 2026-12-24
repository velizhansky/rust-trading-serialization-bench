#!/usr/bin/env bash
set -euo pipefail

# =============================================================================
# Full Experiment Orchestrator
# Runs 6 protocols × 7 scenarios × 30 seeds = 1,260 independent benchmark runs.
# Each run is a separate process to ensure clean allocator state (Section IV-C.1).
# CPU pinned to core 2 via taskset (Section IV-D.1).
# =============================================================================

# --- Defaults ----------------------------------------------------------------
PROTOCOLS=""  # default: all six, plus the raw control with --connect
SCENARIOS=""  # default depends on the experiment, set after parsing
MODE="full"
SEED_START=42
SEED_END=71
CPU_CORE=2
LOAD_CORES=0
OUTPUT_DIR=""
LISTEN=""
CONNECT=""
RATES=""
BINARY=""  # default: bench_single_run, or bench_network with --listen and --connect
SINGLE_RUN_BINARY="./target/release/bench_single_run"
NETWORK_BINARY="./target/release/bench_network"
LOAD_BINARY="./target/release/memory_load"
DRY_RUN=false
RESUME=false

# --- Parse CLI overrides -----------------------------------------------------
while [[ $# -gt 0 ]]; do
  case "$1" in
    --output-dir)
      OUTPUT_DIR="$2"; shift 2 ;;
    --protocols)
      PROTOCOLS="$2"; shift 2 ;;
    --scenarios)
      SCENARIOS="$2"; shift 2 ;;
    --mode)
      MODE="$2"; shift 2 ;;
    --seeds)
      SEED_START="$2"; SEED_END="$3"; shift 3 ;;
    --cpu-core)
      CPU_CORE="$2"; shift 2 ;;
    --load)
      LOAD_CORES="$2"; shift 2 ;;
    --listen)
      LISTEN="$2"; shift 2 ;;
    --connect)
      CONNECT="$2"; shift 2 ;;
    --rates)
      RATES="$2"; shift 2 ;;
    --dry-run)
      DRY_RUN=true; shift ;;
    --resume)
      RESUME=true; shift ;;
    --binary)
      BINARY="$2"; shift 2 ;;
    -h|--help)
      echo "Usage: $0 [OPTIONS]"
      echo ""
      echo "Options:"
      echo "  --output-dir <dir>         Override output directory"
      echo "  --protocols <list>         Space-separated protocol subset (quoted)"
      echo "  --scenarios <list>         Space-separated scenario subset (quoted)"
      echo "  --mode <full|partial>      Read every field (default), or compare with reading one price (order books only)"
      echo "  --seeds <start> <end>      Override seed range (default: 42 71)"
      echo "  --cpu-core <n>             Override CPU core for pinning (default: 2)"
      echo "  --load <n>                 Compare with n neighbouring cores loading the shared L3 and memory (default: 0)"
      echo "  --listen <ip:port>         Network experiment, server side: run until interrupted"
      echo "  --connect <ip:port>        Network experiment, client side: measure against a server"
      echo "  --rates <list>             Messages per second with --connect (default: 1000 5000 20000)"
      echo "  --binary <path>            Override benchmark binary path"
      echo "  --dry-run                  Print commands without executing"
      echo "  --resume                   Skip already-completed runs"
      echo "  -h, --help                 Show this help"
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2; exit 1 ;;
  esac
done

[[ "$LOAD_CORES" =~ ^[0-9]+$ ]] || { echo "Invalid --load value: $LOAD_CORES" >&2; exit 1; }
if [[ -n "$LISTEN$CONNECT" ]]; then
  if [[ -n "$LISTEN" && -n "$CONNECT" || "$MODE" != "full" ]]; then
    echo "--listen, --connect and --mode partial cannot be combined" >&2; exit 1
  fi
  BINARY="${BINARY:-$NETWORK_BINARY}"
  PROTOCOLS="${PROTOCOLS:-raw json bincode rkyv protobuf flatbuffers sbe}"
  if (( LOAD_CORES > 0 )); then
    SCENARIOS="${SCENARIOS:-book_large}"
    RATES="${RATES:-5000}"
  else
    SCENARIOS="${SCENARIOS:-tick book_large}"
    RATES="${RATES:-1000 5000 20000}"
  fi
elif [[ -n "$RATES" ]]; then
  echo "--rates needs --connect" >&2; exit 1
elif (( LOAD_CORES > 0 )) && [[ "$MODE" == "full" ]]; then
  SCENARIOS="${SCENARIOS:-tick book_large mixed}"
fi
BINARY="${BINARY:-$SINGLE_RUN_BINARY}"
PROTOCOLS="${PROTOCOLS:-json bincode rkyv protobuf flatbuffers sbe}"
RATES="${RATES:--}"  # "-" outside the network experiment

# What is compared, as <mode>:<load cores>. Partial access and memory load are run
# together with their own baseline, so machine drift affects both sides equally.
case "$MODE" in
  full)
    SCENARIOS="${SCENARIOS:-tick order book_small book_medium book_large mixed burst}"
    CONDITIONS="full:0" ;;
  partial)
    SCENARIOS="${SCENARIOS:-book_small book_medium book_large}"
    CONDITIONS="full:0 partial:0" ;;
  *)
    echo "Unknown mode: $MODE" >&2; exit 1 ;;
esac
OUTPUT_SUFFIX="$MODE"
if [[ -n "$LISTEN$CONNECT" ]]; then
  # The load on the server cannot follow the client's order, so it stays on.
  CONDITIONS="full:$LOAD_CORES"
  [[ -n "$CONNECT" ]] && OUTPUT_SUFFIX="network" || OUTPUT_SUFFIX="network_server"
elif (( LOAD_CORES > 0 )); then
  [[ "$MODE" == "full" ]] || { echo "--load and --mode partial cannot be combined" >&2; exit 1; }
  CONDITIONS="full:0 full:$LOAD_CORES"
fi
(( LOAD_CORES > 0 )) && OUTPUT_SUFFIX="${OUTPUT_SUFFIX}_load${LOAD_CORES}"
OUTPUT_DIR="${OUTPUT_DIR:-results/$(date +%Y%m%d_%H%M%S)_${OUTPUT_SUFFIX}}"

# --- Compute plan ------------------------------------------------------------
NUM_PROTOCOLS=$(echo "$PROTOCOLS" | wc -w | tr -d ' ')
NUM_SCENARIOS=$(echo "$SCENARIOS" | wc -w | tr -d ' ')
NUM_SEEDS=$(( SEED_END - SEED_START + 1 ))
NUM_RATES=$(echo "$RATES" | wc -w | tr -d ' ')
NUM_CONDITIONS=$(echo "$CONDITIONS" | wc -w | tr -d ' ')
TOTAL_RUNS=$(( NUM_PROTOCOLS * NUM_SCENARIOS * NUM_RATES * NUM_SEEDS * NUM_CONDITIONS ))

echo "============================================================"
echo "Serialization Benchmark Experiment"
echo "============================================================"
if [[ -n "$LISTEN" ]]; then
  echo "Network server on $LISTEN"
else
  echo "Protocols ($NUM_PROTOCOLS): $PROTOCOLS"
  echo "Scenarios ($NUM_SCENARIOS): $SCENARIOS"
  echo "Seeds:      $SEED_START..$SEED_END ($NUM_SEEDS runs each)"
  echo "Conditions: $CONDITIONS (access mode:load cores)"
  [[ -n "$CONNECT" ]] && echo "Network:    $CONNECT at $RATES messages/s"
  echo "Total runs: $TOTAL_RUNS"
fi
echo "CPU core:   $CPU_CORE"
[[ -n "$LISTEN" ]] && echo "Load cores: $LOAD_CORES"
echo "Output:     $OUTPUT_DIR"
echo "Binary:     $BINARY"
echo "Resume:     $RESUME"
echo "============================================================"

# --- Run order ---------------------------------------------------------------
# Randomized blocks: each block holds all protocols and conditions for one
# (scenario, rate, seed), so runs compared on the same messages are close together in
# time. Blocks and the runs inside them are shuffled, which keeps machine drift from
# favouring any of them. The shuffle seed is fixed, so --resume gets the same order.
ORDER_SEED=1
RUN_ORDER=$(python3 - "$ORDER_SEED" "$PROTOCOLS" "$SCENARIOS" "$RATES" "$SEED_START" "$SEED_END" "$CONDITIONS" <<'PY'
import random, sys
order_seed, protocols, scenarios, rates, first, last, conditions = sys.argv[1:]
rng = random.Random(int(order_seed))
blocks = [(sc, rate, seed) for sc in scenarios.split() for rate in rates.split()
          for seed in range(int(first), int(last) + 1)]
rng.shuffle(blocks)
runs = [(p, c.replace(":", " ")) for p in protocols.split() for c in conditions.split()]
for scenario, rate, seed in blocks:
    for protocol, condition in rng.sample(runs, len(runs)):
        print(protocol, scenario, rate, seed, condition)
PY
)

# Sets CMD and OUTPUT_FILE for one line of the run order.
build_command() {
  local protocol=$1 scenario=$2 rate=$3 seed=$4 mode=$5 load=$6 prefix="run_" suffix="$4"
  CMD=("$BINARY" --protocol "$protocol" --scenario "$scenario" --seed "$seed"
       --load-cores "$load" --output-dir "$OUTPUT_DIR")
  if [[ -n "$CONNECT" ]]; then
    CMD+=(--connect "$CONNECT" --rate "$rate")
    prefix="run_net_" suffix="${rate}_${seed}"
  else
    CMD+=(--run-index $((seed - SEED_START)) --mode "$mode" --quiet)
  fi
  [[ "$mode" == "partial" ]] && prefix+="partial_"
  (( load > 0 )) && prefix+="load${load}_"
  OUTPUT_FILE="${OUTPUT_DIR}/${prefix}${protocol}_${scenario}_${suffix}.csv"
}

if [[ "$DRY_RUN" == "true" && -z "$LISTEN" ]]; then
  echo ""
  echo "[DRY RUN] Commands that would be executed:"
  echo ""
  while read -r protocol scenario rate seed mode load; do
    build_command "$protocol" "$scenario" "$rate" "$seed" "$mode" "$load"
    echo "  taskset -c $CPU_CORE ${CMD[*]}"
  done <<< "$RUN_ORDER"
  echo ""
  echo "[DRY RUN] $TOTAL_RUNS commands total. No runs executed."
  exit 0
fi

# Reports from the JSON of a test run whether the binary matches the repository
# and whether the clock is fine enough for single messages.
check_build_and_clock() {
  python3 - "$1" "$(git rev-parse HEAD 2>/dev/null)" <<'PY'
import json, sys
env = json.load(open(sys.argv[1]))["environment"]
commit, head = env["git_commit"], sys.argv[2]
build = f"built from {commit} with {env['rustc_version']}"
if commit == head:
    print(f"  [OK] Binary {build}")
else:
    print(f"  [WARN] Binary {build}, the repository is at {head or 'an unknown commit'}")
empty = f"a measurement of nothing takes {env['empty_interval_mean_ns']:.1f} ns on average"
zero, step = env["empty_interval_zero_share"], env["clock_step_ns"]
if zero == 0:
    print(f"  [OK] Clock: step {step} ns, {empty}")
    if step > 1:
        print(f"  [INFO] Percentiles advance in steps of about {step} ns, which matters for the fastest operations")
else:
    print(f"  [WARN] Clock is coarse: step {step} ns, {empty} and reads 0 in {zero:.0%} of cases."
          " Percentiles of the fastest operations will advance in steps of about this size.")
PY
}

# --- Pre-flight checks -------------------------------------------------------
echo ""
echo "Pre-flight checks..."

# 1. Binary exists (build if needed)
if [[ ! -x "$BINARY" ]]; then
  echo "  Binary not found at $BINARY, building..."
  cargo build --release --locked
  if [[ ! -x "$BINARY" ]]; then
    echo "ERROR: Failed to build binary." >&2
    exit 1
  fi
fi
echo "  [OK] Binary: $BINARY"

# 2. Create output directory
mkdir -p "$OUTPUT_DIR"
LOG_FILE="${OUTPUT_DIR}/experiment.log"
echo "  [OK] Output directory: $OUTPUT_DIR"
if [[ -z "$LISTEN" ]]; then
  # A directory belongs to one experiment, so that runs of two never mix.
  if compgen -G "$OUTPUT_DIR/run_*.csv" > /dev/null; then
    if [[ "$RESUME" != "true" ]]; then
      echo "ERROR: $OUTPUT_DIR already has runs. Add --resume to continue, or choose another directory." >&2
      exit 1
    elif [[ "$(cat "$OUTPUT_DIR/run_order.txt" 2>/dev/null)" != "$RUN_ORDER" ]]; then
      echo "ERROR: the runs in $OUTPUT_DIR follow another plan (run_order.txt). Repeat the original options, or choose another directory." >&2
      exit 1
    fi
  fi
  echo "$RUN_ORDER" > "$OUTPUT_DIR/run_order.txt"
fi

# 3. Smoke test (the network experiment has its own below)
PREFLIGHT_DIR=$(mktemp -d)
if [[ -n "$LISTEN$CONNECT" ]]; then
  :
elif $BINARY --protocol json --scenario tick --seed 0 --run-index 0 --output-dir "$PREFLIGHT_DIR" --quiet 2>/dev/null; then
  if [[ -f "$PREFLIGHT_DIR/run_json_tick_0.csv" && -f "$PREFLIGHT_DIR/run_json_tick_0.json" ]]; then
    echo "  [OK] Smoke test passed"
    check_build_and_clock "$PREFLIGHT_DIR/run_json_tick_0.json"
  else
    echo "ERROR: Smoke test did not produce expected output files." >&2
    rm -rf "$PREFLIGHT_DIR"
    exit 1
  fi
else
  echo "ERROR: Smoke test failed (binary returned non-zero)." >&2
  rm -rf "$PREFLIGHT_DIR"
  exit 1
fi
rm -rf "$PREFLIGHT_DIR"

# 4. CPU governor check (Linux only)
GOVERNOR_FILE="/sys/devices/system/cpu/cpu${CPU_CORE}/cpufreq/scaling_governor"
if [[ -f "$GOVERNOR_FILE" ]]; then
  GOVERNOR=$(cat "$GOVERNOR_FILE")
  if [[ "$GOVERNOR" != "performance" ]]; then
    echo "  [WARN] CPU governor is '$GOVERNOR', should be 'performance'"
  else
    echo "  [OK] CPU governor: performance"
  fi
else
  echo "  [INFO] CPU governor: cannot check (not Linux or cpufreq not available)"
fi

# 5. Turbo/boost check (intel_pstate, or cpufreq/boost on AMD; absent on ARM servers)
NO_TURBO_FILE="/sys/devices/system/cpu/intel_pstate/no_turbo"
BOOST_FILE="/sys/devices/system/cpu/cpufreq/boost"
if [[ -f "$NO_TURBO_FILE" ]]; then
  [[ "$(cat "$NO_TURBO_FILE")" == "1" ]] && TURBO="disabled" || TURBO="ENABLED"
elif [[ -f "$BOOST_FILE" ]]; then
  [[ "$(cat "$BOOST_FILE")" == "0" ]] && TURBO="disabled" || TURBO="ENABLED"
else
  TURBO=""
fi
case "$TURBO" in
  disabled) echo "  [OK] Turbo Boost: disabled" ;;
  ENABLED)  echo "  [WARN] Turbo Boost is ENABLED. Disable for stable measurements." ;;
  *)        echo "  [INFO] Turbo Boost: no kernel switch on this machine" ;;
esac

# Deep sleep of idle cores adds hundreds of microseconds to network round trips.
DEEP_SLEEP=$(awk '$1 > 10 {path = FILENAME; sub(/latency$/, "disable", path); print path}' \
  /sys/devices/system/cpu/cpu*/cpuidle/state*/latency 2>/dev/null || true)
if [[ -z "$DEEP_SLEEP" ]]; then
  echo "  [INFO] Deep sleep of idle cores: the kernel reports no such states"
# shellcheck disable=SC2086
elif grep -q 0 $DEEP_SLEEP; then
  echo "  [WARN] Idle cores may enter deep sleep. Run setup_environment.sh before network runs."
else
  echo "  [OK] Deep sleep of idle cores: disabled"
fi

# Other hardware threads of the benchmark core must stay idle: they share its
# execution units and L1/L2 caches.
SIBLINGS_FILE="/sys/devices/system/cpu/cpu${CPU_CORE}/topology/thread_siblings_list"
if [[ -f "$SIBLINGS_FILE" ]]; then
  SIBLINGS=$(python3 - "$CPU_CORE" "$(cat "$SIBLINGS_FILE")" <<'PY'
import sys
core, ids = int(sys.argv[1]), []
for part in sys.argv[2].split(","):
    first, _, last = part.partition("-")
    ids += range(int(first), int(last or first) + 1)
print(*[i for i in ids if i != core])
PY
)
  busy_ticks() { awk -v c="cpu$1" '$1 == c {t = 0; for (i = 2; i <= 9; i++) t += $i; print t - $5 - $6, t}' /proc/stat; }
  [[ -z "$SIBLINGS" ]] && echo "  [OK] Core $CPU_CORE has a single hardware thread"
  for sibling in $SIBLINGS; do
    read -r busy0 total0 < <(busy_ticks "$sibling")
    sleep 1
    read -r busy1 total1 < <(busy_ticks "$sibling")
    pct=$(( total1 > total0 ? 100 * (busy1 - busy0) / (total1 - total0) : 0 ))
    if (( pct > 2 )); then
      echo "  [WARN] CPU $sibling shares core $CPU_CORE and is ${pct}% busy. Keep it idle."
    else
      echo "  [OK] CPU $sibling shares core $CPU_CORE and is idle"
    fi
  done
fi

# 6. Check taskset availability
if command -v taskset &>/dev/null; then
  PIN_CMD="taskset -c $CPU_CORE"
  echo "  [OK] taskset available, pinning to core $CPU_CORE"
else
  PIN_CMD=""
  echo "  [WARN] taskset not available (not Linux?), running without CPU pinning"
fi

# 7. Memory load on neighbouring cores
LOAD_PIDS=()
if (( LOAD_CORES > 0 )); then
  if [[ -z "$PIN_CMD" || ! -x "$LOAD_BINARY" ]]; then
    echo "ERROR: --load needs Linux with taskset and $LOAD_BINARY (cargo build --release)." >&2
    exit 1
  fi
  # Cores that share the L3 cache with the benchmark core, one thread per
  # physical core, leaving out the benchmark core's own threads. CPU 0 goes last
  # because it usually serves most interrupts. Prints "<L3 KiB> <cpu> <cpu> ...".
  LOAD_PLAN=$(python3 - "$CPU_CORE" "$LOAD_CORES" <<'PY'
import pathlib, sys
core, count = int(sys.argv[1]), int(sys.argv[2])
base = pathlib.Path("/sys/devices/system/cpu")

def cpus(path):
    ids = []
    for part in path.read_text().strip().split(","):
        first, _, last = part.partition("-")
        ids += range(int(first), int(last or first) + 1)
    return ids

def threads(cpu):
    return cpus(base / f"cpu{cpu}/topology/thread_siblings_list")

l3 = next((d for d in base.glob(f"cpu{core}/cache/index*")
           if (d / "level").read_text().strip() == "3"), None)
if l3 is None:
    sys.exit(f"ERROR: the kernel reports no L3 cache for CPU {core}.")
size = (l3 / "size").read_text().strip()
kib = int(size[:-1]) * {"K": 1, "M": 1024}[size[-1]]
shared = cpus(l3 / "shared_cpu_list")
free = [c for c in shared if core not in threads(c) and c == min(threads(c))]
free.sort(key=lambda c: (c == 0, c))
if len(free) < count:
    sys.exit(f"ERROR: only {len(free)} other cores share the L3 cache with CPU {core}.")
print(kib, *free[:count])
PY
) || exit 1
  read -r L3_KIB LOAD_CPUS <<< "$LOAD_PLAN"
  stop_load() {
    kill "${LOAD_PIDS[@]}" 2>/dev/null || true
    kill -CONT "${LOAD_PIDS[@]}" 2>/dev/null || true  # a paused process ignores the first signal
    wait "${LOAD_PIDS[@]}" 2>/dev/null || true
  }
  trap stop_load EXIT
  for cpu in $LOAD_CPUS; do
    taskset -c "$cpu" "$LOAD_BINARY" "$L3_KIB" >> "${OUTPUT_DIR}/load.log" 2>&1 &
    LOAD_PIDS+=($!)
  done
  sleep 2
  echo "  [OK] Memory load: $L3_KIB KiB buffer on each of CPUs $LOAD_CPUS"
fi
LOAD_RUNNING=$LOAD_CORES

# Pauses the memory load for runs without it and resumes it for the others.
switch_load() {
  (( $1 != LOAD_RUNNING )) || return 0
  if (( $1 > 0 )); then
    kill -CONT "${LOAD_PIDS[@]}"
    sleep 0.2  # let the buffers fill the cache again
  else
    kill -STOP "${LOAD_PIDS[@]}"
  fi
  LOAD_RUNNING=$1
}

# 8. Network experiment
if [[ -n "$LISTEN" ]]; then
  echo "  Stop with Ctrl-C once the client is done."
  # shellcheck disable=SC2086
  $PIN_CMD "$BINARY" --listen "$LISTEN" --load-cores "$LOAD_CORES" > >(tee -a "$LOG_FILE") 2>&1 &
  SERVER_PID=$!
  trap 'kill "$SERVER_PID" 2>/dev/null || true; (( LOAD_CORES == 0 )) || stop_load' EXIT
  if (( LOAD_CORES == 0 )); then
    wait "$SERVER_PID"
  else
    # Without its full load the server would serve mislabelled runs, so stop with it.
    wait -n "$SERVER_PID" "${LOAD_PIDS[@]}" || true
    if kill -0 "$SERVER_PID" 2>/dev/null; then
      echo "ERROR: a memory_load process died, see load.log" | tee -a "$LOG_FILE" >&2
    fi
    exit 1
  fi
  exit
fi
if [[ -n "$CONNECT" ]]; then
  PREFLIGHT_DIR=$(mktemp -d)
  # shellcheck disable=SC2086
  if ! $PIN_CMD "$BINARY" --connect "$CONNECT" --protocol raw --scenario tick --rate 1000 --seed 0 \
      --duration 1 --load-cores "$LOAD_CORES" --output-dir "$PREFLIGHT_DIR" | sed 's/^/  [OK] Server answers: /'; then
    echo "ERROR: Test run against $CONNECT failed." >&2
    exit 1
  fi
  check_build_and_clock "$(echo "$PREFLIGHT_DIR"/run_net_*.json)"
  rm -rf "$PREFLIGHT_DIR"
fi

echo ""
echo "Starting experiment at $(date -u +%Y-%m-%dT%H:%M:%SZ)..."
echo "Experiment started at $(date -u +%Y-%m-%dT%H:%M:%SZ)" >> "$LOG_FILE"
(( LOAD_CORES > 0 )) && echo "Memory load: $L3_KIB KiB on each of CPUs $LOAD_CPUS" >> "$LOG_FILE"
echo ""

# --- Execution loop ----------------------------------------------------------
COMPLETED=0
SKIPPED=0
FAILED=0
START_TIME=$(date +%s)

while read -r protocol scenario rate seed mode load <&3; do
  build_command "$protocol" "$scenario" "$rate" "$seed" "$mode" "$load"

  # Resume: skip if output already exists
  if [[ "$RESUME" == "true" && -f "$OUTPUT_FILE" && -f "${OUTPUT_FILE%.csv}.json" ]]; then
    SKIPPED=$((SKIPPED + 1))
    COMPLETED=$((COMPLETED + 1))
    continue
  fi

  # A run without the full load would be mislabelled, so stop instead.
  for pid in ${LOAD_PIDS[@]+"${LOAD_PIDS[@]}"}; do
    kill -0 "$pid" 2>/dev/null || { echo "ERROR: a memory_load process died, see load.log" >&2; exit 1; }
  done
  switch_load "$load"

  # Run with optional CPU pinning.
  # When PIN_CMD is empty, word splitting expands it to nothing (intended).
  # shellcheck disable=SC2086
  if $PIN_CMD "${CMD[@]}" 2>>"$LOG_FILE"; then
    COMPLETED=$((COMPLETED + 1))
  else
    FAILED=$((FAILED + 1))
    echo "FAILED: $protocol $scenario rate=$rate seed=$seed mode=$mode load=$load" | tee -a "$LOG_FILE"
  fi

  # Progress report every 10 runs
  if (( COMPLETED % 10 == 0 && COMPLETED > 0 )); then
    NOW=$(date +%s)
    ELAPSED=$(( NOW - START_TIME ))
    if (( ELAPSED > 0 )); then
      REMAINING_RUNS=$(( TOTAL_RUNS - COMPLETED ))
      RATE=$(awk -v c="$COMPLETED" -v e="$ELAPSED" 'BEGIN {printf "%.1f", c / e}')
      ETA=$(awk -v r="$REMAINING_RUNS" -v c="$COMPLETED" -v e="$ELAPSED" 'BEGIN {printf "%.0f", r / (c / e)}')
      echo "[${COMPLETED}/${TOTAL_RUNS}] ${RATE} runs/sec, ~${ETA}s remaining, ${FAILED} failed"
    fi
  fi
done 3<<< "$RUN_ORDER"

END_TIME=$(date +%s)
TOTAL_TIME=$(( END_TIME - START_TIME ))

# --- Post-execution ----------------------------------------------------------
# Every planned run must have left both files. Only planned runs are merged.
MISSING=0
MERGE_FILES=()
while read -r protocol scenario rate seed mode load; do
  build_command "$protocol" "$scenario" "$rate" "$seed" "$mode" "$load"
  if [[ -f "$OUTPUT_FILE" && -f "${OUTPUT_FILE%.csv}.json" ]]; then
    MERGE_FILES+=("$OUTPUT_FILE")
  else
    MISSING=$((MISSING + 1))
    echo "MISSING: $OUTPUT_FILE" | tee -a "$LOG_FILE"
  fi
done <<< "$RUN_ORDER"

echo ""
echo "Merging CSV files..."
if (( ${#MERGE_FILES[@]} > 0 )); then
  python3 - "$OUTPUT_DIR" "${MERGE_FILES[@]}" <<'PY'
import json, pathlib, sys
output, *files = map(pathlib.Path, sys.argv[1:])
files.sort()
header = files[0].read_text().splitlines()[0]
rows, builds = [], set()
for path in files:
    columns, row = path.read_text().splitlines()
    if columns != header:
        sys.exit(f"ERROR: {path} has other columns than {files[0]}")
    rows.append(row)
    environment = json.loads(path.with_suffix(".json").read_text())["environment"]
    builds.add((environment["git_commit"], environment["rustc_version"]))
    if path == files[0]:
        (output / "environment.json").write_text(json.dumps(environment, indent=2))
(output / "all_runs.csv").write_text("\n".join([header, *rows]) + "\n")
print(f"  all_runs.csv: {len(rows)} data rows")
print("  environment.json: copied")
if len(builds) > 1:
    print(f"  WARNING: runs come from {len(builds)} different builds: {sorted(builds)}")
PY
else
  echo "  WARNING: No CSV files found to merge."
fi

echo ""
echo "============================================================"
echo "Experiment Complete"
echo "============================================================"
echo "  Total runs:  $TOTAL_RUNS"
echo "  Completed:   $COMPLETED"
echo "  Skipped:     $SKIPPED (resume)"
echo "  Failed:      $FAILED"
(( MISSING == 0 )) || echo "  Missing:     $MISSING, run again with --resume --output-dir $OUTPUT_DIR"
echo "  Total time:  ${TOTAL_TIME}s"
if (( TOTAL_TIME > 0 )); then
  FINAL_RATE=$(awk -v c="$COMPLETED" -v t="$TOTAL_TIME" 'BEGIN {printf "%.1f", c / t}')
  echo "  Rate:        ${FINAL_RATE} runs/sec"
fi
echo "  Output:      $OUTPUT_DIR"
echo "============================================================"

echo "Experiment completed at $(date -u +%Y-%m-%dT%H:%M:%SZ)" >> "$LOG_FILE"

# Exit with error if the data is incomplete
if (( FAILED > 0 || MISSING > 0 )); then
  exit 1
fi
