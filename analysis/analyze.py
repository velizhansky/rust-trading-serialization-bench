#!/usr/bin/env python3
"""
Main analysis pipeline for serialization benchmark results.

Usage:
    python analysis/analyze.py --input results/XXXXXXXX/all_runs.csv --output analysis/output/

    Several machines (each gets its own subdirectory, plus a comparison):
    python analysis/analyze.py --input Xeon=xeon/all_runs.csv EPYC=epyc/all_runs.csv

    Other experiments, with the same machine names:
    python analysis/analyze.py --input ... --partial ... --load ... --network ...

Steps:
    1. Load and validate all_runs.csv
    2. Compute aggregated metrics with BCa CI (10,000 resamples)
    3. Normalize and compute composite scores for 3 profiles
    4. Run directional sweep sensitivity analysis
    5. Run Monte Carlo robustness (10,000 Dirichlet samples)
    6. Generate LaTeX tables
    7. Generate plots (if matplotlib available)
    8. Test differences between protocols (paired Wilcoxon, Holm)
    9. Repeat the ranking with other methods, inputs and weights
   10. Analyze the other experiments, if given
   11. Print summary report
   12. Compare machines, if there are several
"""

import argparse
import os
import sys

import numpy as np
import pandas as pd

# Add parent directory to path for imports
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from lib import experiments
from lib.scoring import (
    EXPECTED_RUNS,
    METRIC_NAMES,
    PROTOCOL_ORDER,
    SCENARIO_ORDER,
    PROFILES,
    load_runs,
    validate_runs,
    compute_aggregated_results,
    normalize_metrics,
    compute_all_profile_scores,
)
from lib.sensitivity import directional_sweep, monte_carlo_robustness
from lib.ranking import ranking_variants, seed_robustness, weight_robustness
from lib.significance import compare_machines, compare_protocols
from lib.tables import (
    PROTOCOL_DISPLAY,
    SCENARIO_DISPLAY,
    generate_scenario_table,
    generate_detailed_scenario_table,
    generate_composite_score_table,
    generate_monte_carlo_table,
    generate_significance_table,
    generate_machine_rank_table,
    generate_ranking_variants_table,
    generate_weight_robustness_table,
)

try:
    from lib import plots
except ImportError:  # no matplotlib
    plots = None


def parse_args():
    parser = argparse.ArgumentParser(
        description="Analyze serialization benchmark results"
    )
    parser.add_argument(
        "--input",
        required=True,
        nargs="+",
        metavar="[NAME=]CSV",
        help="all_runs.csv of the main experiment; NAME=CSV for each of several machines",
    )
    for option, text in [
        ("--partial", "all_runs.csv of the partial access experiment"),
        ("--load", "all_runs.csv of the memory load experiment"),
        ("--network", "all_runs.csv of network runs; repeat a NAME to combine files"),
    ]:
        parser.add_argument(option, nargs="+", default=[], metavar="[NAME=]CSV", help=text)
    parser.add_argument(
        "--output", default="analysis/output", help="Output directory"
    )
    parser.add_argument(
        "--resamples",
        type=int,
        default=10_000,
        help="BCa bootstrap resamples (default: 10000)",
    )
    parser.add_argument(
        "--mc-samples",
        type=int,
        default=10_000,
        help="Monte Carlo Dirichlet samples (default: 10000)",
    )
    parser.add_argument(
        "--no-plots", action="store_true", help="Skip plot generation"
    )
    return parser.parse_args()


def print_summary(results, profile_scores, win_fractions):
    """Print human-readable summary to stdout."""
    print("\n" + "=" * 70)
    print("ANALYSIS SUMMARY")
    print("=" * 70)

    # Per-scenario best protocol (by composite score, balanced profile)
    balanced = profile_scores["balanced"]
    print("\n--- Best Protocol per Scenario (Balanced Profile) ---")
    for scenario in SCENARIO_ORDER:
        scenario_scores = [
            (p, balanced.get((p, scenario), float("inf")))
            for p in PROTOCOL_ORDER
            if (p, scenario) in balanced
        ]
        if not scenario_scores:
            continue
        best = min(scenario_scores, key=lambda x: x[1])
        disp = SCENARIO_DISPLAY.get(scenario, scenario)
        print(f"  {disp:20s}  {PROTOCOL_DISPLAY.get(best[0], best[0]):12s}  (CS={best[1]:.3f})")

    # Overall ranking by mean rank (balanced)
    print("\n--- Overall Ranking (Balanced, Mean Rank) ---")
    rank_sums = {}
    for protocol in PROTOCOL_ORDER:
        ranks = []
        for scenario in SCENARIO_ORDER:
            scenario_scores = sorted(
                [
                    (p, balanced.get((p, scenario), float("inf")))
                    for p in PROTOCOL_ORDER
                    if (p, scenario) in balanced
                ],
                key=lambda x: x[1],
            )
            rank = next(
                (i + 1 for i, (p, _) in enumerate(scenario_scores) if p == protocol),
                None,
            )
            if rank is not None:
                ranks.append(rank)
        if ranks:
            rank_sums[protocol] = sum(ranks) / len(ranks)

    for protocol, mean_rank in sorted(rank_sums.items(), key=lambda x: x[1]):
        print(f"  {PROTOCOL_DISPLAY.get(protocol, protocol):12s}  mean_rank={mean_rank:.2f}")

    # Monte Carlo summary
    print("\n--- Monte Carlo Robustness (Overall Win %) ---")
    for protocol in PROTOCOL_ORDER:
        if protocol not in win_fractions:
            continue
        fracs = win_fractions[protocol]
        overall = np.mean(list(fracs.values())) * 100
        print(f"  {PROTOCOL_DISPLAY.get(protocol, protocol):12s}  {overall:.1f}%")


def warn_incomplete(summary, column):
    """Names the rows that rest on fewer runs, or pairs of runs, than planned."""
    keys = ["protocol", "scenario", "rate", "load_cores", "message_type"]
    keys = [k for k in keys if k in summary]
    short = summary[summary[column] != EXPECTED_RUNS].drop_duplicates(keys)
    if not short.empty:
        counts = ", ".join(str(n) for n in sorted(short[column].unique()))
        print(
            f"    WARNING: {counts} {column} instead of {EXPECTED_RUNS} in {len(short)} rows, "
            f"first {'/'.join(str(short.iloc[0][k]) for k in keys)}"
        )


def analyze_other_experiments(df, input_path, extra, output_dir, args):
    """Message types within S6 and S7, partial access, memory load and network."""
    tables_dir = os.path.join(output_dir, "tables")

    def save(name, summary, table, counted):
        summary.to_csv(os.path.join(output_dir, f"{name}.csv"), index=False)
        with open(os.path.join(tables_dir, f"{name}.tex"), "w") as f:
            f.write(table(summary))
        if not args.no_plots:
            getattr(plots, name)(summary, os.path.join(output_dir, "plots"))
        print(f"  {name}: {len(summary)} rows")
        warn_incomplete(summary, counted)

    types = experiments.load_message_types(df, os.path.dirname(input_path) or ".")
    if types.empty:
        print("  message_types: no per-type data next to the input")
    else:
        save(
            "message_types",
            experiments.summarize_message_types(types, args.resamples),
            experiments.message_type_table,
            "runs",
        )
        zero = types[types["tar"].isna()].groupby(["protocol", "scenario", "message_type"]).size()
        for (protocol, scenario, message_type), runs in zero.items():
            print(
                f"    WARNING: {protocol}/{scenario}/{message_type}: median is 0 ns in {runs} "
                f"runs, below the timer step, so its TAR is left out"
            )
    if extra["partial"]:
        full, partial = experiments.load_conditions(extra["partial"][0], "access_mode")
        save(
            "partial_access",
            experiments.compare_conditions(full, partial, ["decode_mean_ns", "decode_p99_ns"],
                                           args.resamples),
            experiments.partial_access_table,
            "pairs",
        )
    if extra["load"]:
        idle, load = experiments.load_conditions(extra["load"][0], "load_cores")
        save(
            "memory_load",
            experiments.compare_conditions(
                idle, load, ["rt_p50_ns", "rt_p99_ns", "rt_p999_ns"], args.resamples
            ),
            experiments.memory_load_table,
            "pairs",
        )
    if extra["network"]:
        network = pd.concat([pd.read_csv(path) for path in extra["network"]])
        summary = experiments.summarize_network(network, args.resamples)
        save("network", summary, experiments.network_table, "runs")
        warn_incomplete(summary[summary["protocol"] != experiments.CONTROL], "pairs")
        pairs = experiments.network_pairs(network, args.resamples)
        if not pairs.empty:
            pairs.to_csv(os.path.join(output_dir, "network_pairs.csv"), index=False)
        for _, row in summary[summary["overloaded_runs"] > 0].iterrows():
            print(
                f"    WARNING: {row['protocol']}/{row['scenario']} did not sustain "
                f"{row['rate']} messages/s in {row['overloaded_runs']} runs"
            )


def analyze_machine(input_path, extra, output_dir, args):
    """Full analysis of one machine. Returns (aggregated results, protocol comparison)."""
    # Create output directories
    tables_dir = os.path.join(output_dir, "tables")
    os.makedirs(tables_dir, exist_ok=True)

    # Step 1: Load and validate
    print("Loading data...")
    df = load_runs(input_path)
    print(f"  Loaded {len(df)} rows")

    warnings = validate_runs(df)
    if warnings:
        print("Validation warnings:")
        for w in warnings:
            print(f"  {w}")
    else:
        print("  Validation OK: all expected rows present")

    protocols_present = [
        p for p in PROTOCOL_ORDER if p in df["protocol"].unique()
    ]
    scenarios_present = [
        s for s in SCENARIO_ORDER if s in df["scenario"].unique()
    ]

    if len(protocols_present) < 2:
        sys.exit("Error: scores and tests compare protocols, the input has only one")

    # Step 2: Aggregated metrics with BCa CI
    print(f"\nComputing aggregated metrics (BCa, {args.resamples} resamples)...")
    results = compute_aggregated_results(df, n_resamples=args.resamples)
    print(f"  Computed {len(results)} (protocol, scenario) aggregations")

    # Step 3: Normalization and composite scores
    print("\nComputing normalization and composite scores...")
    normalized = normalize_metrics(results)
    ranked = [s for s in scenarios_present if any(s == scored for _, scored in normalized)]
    if not ranked:
        sys.exit("Error: TAR or LSC is undefined in every scenario, the clock is too coarse")
    profile_scores = compute_all_profile_scores(normalized)

    # Step 4: Directional sweep
    print("\nRunning directional sweep (w_TLP: 0.0 → 0.6)...")
    sweep_result = directional_sweep(
        normalized, ranked, protocols_present
    )

    # Step 5: Monte Carlo robustness
    print(f"\nRunning Monte Carlo robustness ({args.mc_samples} Dirichlet samples)...")
    win_fractions = monte_carlo_robustness(
        normalized, ranked, protocols_present, n_samples=args.mc_samples
    )

    # Step 6: LaTeX tables
    print("\nGenerating LaTeX tables...")
    for scenario in scenarios_present:
        table = generate_scenario_table(results, scenario)
        path = os.path.join(tables_dir, f"results_{scenario}.tex")
        with open(path, "w") as f:
            f.write(table)

        detailed_table = generate_detailed_scenario_table(results, scenario)
        path = os.path.join(tables_dir, f"results_{scenario}_detailed.tex")
        with open(path, "w") as f:
            f.write(detailed_table)

    composite_table = generate_composite_score_table(profile_scores)
    with open(os.path.join(tables_dir, "composite_scores.tex"), "w") as f:
        f.write(composite_table)

    mc_table = generate_monte_carlo_table(win_fractions)
    with open(os.path.join(tables_dir, "monte_carlo.tex"), "w") as f:
        f.write(mc_table)

    print(f"  Tables saved to {tables_dir}/")

    # Step 7: Plots
    if not args.no_plots:
        print("\nGenerating plots...")
        plots_dir = os.path.join(output_dir, "plots")
        os.makedirs(plots_dir, exist_ok=True)
        plots.main_experiment(
            results, sweep_result, win_fractions, scenarios_present, ranked, protocols_present,
            plots_dir,
        )

    # Step 8: Significance
    print("\nTesting differences between protocols...")
    comparison = compare_protocols(df, n_resamples=args.resamples)
    if comparison.empty:
        sys.exit("Error: no two protocols ran on the same seeds")
    comparison.to_csv(os.path.join(output_dir, "significance.csv"), index=False)
    with open(os.path.join(tables_dir, "significance.tex"), "w") as f:
        f.write(generate_significance_table(comparison))

    # Step 9: Ranking robustness
    print("\nRepeating the ranking with other methods and weights...")
    variants = ranking_variants(results)
    variants.to_csv(os.path.join(output_dir, "ranking_variants.csv"), index=False)
    robustness = weight_robustness(results, n_samples=args.mc_samples)
    robustness.to_csv(os.path.join(output_dir, "weight_robustness.csv"), index=False)
    repeated = seed_robustness(df, n_resamples=args.resamples)
    repeated.to_csv(os.path.join(output_dir, "seed_robustness.csv"), index=False)
    if not repeated.empty:
        print(
            f"  Best protocol unchanged in {repeated['kept_fraction'].min():.1%} or more of the "
            f"resampled experiments, over {repeated['scenario'].nunique()} scenarios and all profiles"
        )
    skipped = [s for s in ranked if s not in set(repeated["scenario"])]
    if skipped:
        print(f"  WARNING: not checked for {', '.join(skipped)}: protocols ran on different seeds")
    with open(os.path.join(tables_dir, "ranking_variants.tex"), "w") as f:
        f.write(generate_ranking_variants_table(variants))
    with open(os.path.join(tables_dir, "weight_robustness.tex"), "w") as f:
        f.write(generate_weight_robustness_table(robustness))

    # Step 10: Other experiments
    print("\nAnalyzing the other experiments...")
    analyze_other_experiments(df, input_path, extra, output_dir, args)

    # Step 11: Summary
    print_summary(results, profile_scores, win_fractions)
    print_significance(comparison)

    # Save aggregated CSV
    agg_rows = []
    for r in results:
        agg_rows.append({
            "protocol": r.protocol,
            "scenario": r.scenario,
            "tlp_median_ns": r.tlp.median,
            "tlp_ci_low": r.tlp.ci_low,
            "tlp_ci_high": r.tlp.ci_high,
            "tar_median": r.tar.median,
            "tar_ci_low": r.tar.ci_low,
            "tar_ci_high": r.tar.ci_high,
            "lsc_median": r.lsc.median,
            "lsc_ci_low": r.lsc.ci_low,
            "lsc_ci_high": r.lsc.ci_high,
            "se_median": r.se.median,
            "se_ci_low": r.se.ci_low,
            "se_ci_high": r.se.ci_high,
            "tp_median": r.tp.median,
            "tp_ci_low": r.tp.ci_low,
            "tp_ci_high": r.tp.ci_high,
            "rt_p50_median_ns": r.rt_p50_ns.median,
            "rt_p999_median_ns": r.rt_p999_ns.median,
            "rt_p9999_median_ns": r.rt_p9999_ns.median,
        })
    agg_df = pd.DataFrame(agg_rows)
    agg_path = os.path.join(output_dir, "aggregated_metrics.csv")
    agg_df.to_csv(agg_path, index=False)
    print(f"\nAggregated metrics saved to {agg_path}")

    return results, comparison


def print_significance(comparison):
    print("\n--- Significant Differences between Protocol Pairs ---")
    for metric, rows in comparison.groupby("metric", sort=False):
        print(f"  {metric}: {rows['significant'].sum()} of {len(rows)}")
        for _, r in rows[~rows["significant"]].iterrows():
            print(
                f"    not significant: {SCENARIO_DISPLAY[r['scenario']]}, "
                f"{PROTOCOL_DISPLAY[r['protocol_a']]} vs {PROTOCOL_DISPLAY[r['protocol_b']]} "
                f"(ratio {r['ratio']:.3f}, p={r['p_holm']:.2g})"
            )


def parse_named_paths(items):
    """["A=x.csv", "A=y.csv"] -> {"A": ["x.csv", "y.csv"]}; the name may be missing ("")."""
    paths = {}
    for item in items:
        name, separator, path = item.partition("=")
        paths.setdefault(name if separator else "", []).append(path if separator else item)
    return paths


def main():
    args = parse_args()
    if plots is None and not args.no_plots:
        print("matplotlib is not installed, skipping plots")
        args.no_plots = True

    inputs = parse_named_paths(args.input)
    extras = {
        option: parse_named_paths(getattr(args, option))
        for option in ["partial", "load", "network"]
    }
    for option, paths in {"input": inputs, **extras}.items():
        unknown = set(paths) - set(inputs)
        if unknown:
            sys.exit(f"Error: --{option} names machines that --input does not: {unknown}")
        if option != "network" and any(len(p) > 1 for p in paths.values()):
            sys.exit(f"Error: --{option} takes one file per machine")
    if "" in inputs and len(inputs) > 1:
        sys.exit("Error: several inputs need names, NAME=CSV")

    results, comparisons = {}, {}
    for name, (path,) in inputs.items():
        if name:
            print(f"\n{'#' * 70}\n# {name}\n{'#' * 70}")
        extra = {option: paths.get(name) for option, paths in extras.items()}
        results[name], comparisons[name] = analyze_machine(
            path, extra, os.path.join(args.output, name), args
        )

    # Step 12: Compare machines
    if len(inputs) > 1:
        agreement = compare_machines(comparisons)
        agreement.to_csv(os.path.join(args.output, "machine_agreement.csv"), index=False)
        with open(os.path.join(args.output, "machine_ranks.tex"), "w") as f:
            f.write(generate_machine_rank_table(results, agreement))
        print(f"\n{'#' * 70}\n# Agreement between machines\n{'#' * 70}")
        print(agreement.groupby("metric", sort=False)["verdict"].value_counts().to_string())

    print("\nDone.")


if __name__ == "__main__":
    main()
