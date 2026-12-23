"""
LaTeX table generation for IEEE Access format.
"""

import pandas as pd

from .scoring import (
    ProtocolScenarioResult,
    AggregatedMetric,
    PROTOCOL_ORDER,
    SCENARIO_ORDER,
    PROFILES,
)


# Display names
PROTOCOL_DISPLAY = {
    "json": "JSON",
    "bincode": "Bincode",
    "rkyv": "rkyv",
    "protobuf": "Protobuf",
    "flatbuffers": "FlatBuffers",
    "sbe": "SBE",
}

SCENARIO_DISPLAY = {
    "tick": "S1: Tick",
    "order": "S2: Order",
    "book_small": "S3: OB-5",
    "book_medium": "S4: OB-20",
    "book_large": "S5: OB-100",
    "mixed": "S6: Mixed",
    "burst": "S7: Burst",
}

SCENARIO_SHORT = {
    "tick": "S1",
    "order": "S2",
    "book_small": "S3",
    "book_medium": "S4",
    "book_large": "S5",
    "mixed": "S6",
    "burst": "S7",
}


def _fmt_latency_us(m: AggregatedMetric) -> str:
    """Format latency as microseconds with CI."""
    val = m.median / 1000.0
    lo = m.ci_low / 1000.0
    hi = m.ci_high / 1000.0
    if val < 1.0:
        return f"{val:.3f} [{lo:.3f}, {hi:.3f}]"
    elif val < 100.0:
        return f"{val:.2f} [{lo:.2f}, {hi:.2f}]"
    else:
        return f"{val:.1f} [{lo:.1f}, {hi:.1f}]"


def _fmt_ratio(m: AggregatedMetric) -> str:
    """Format dimensionless ratio with CI."""
    if pd.isna(m.median):
        return "--"
    return f"{m.median:.2f} [{m.ci_low:.2f}, {m.ci_high:.2f}]"


def _fmt_ratio_short(m: AggregatedMetric) -> str:
    """Format ratio without CI for compact tables."""
    if pd.isna(m.median):
        return "--"
    return f"{m.median:.3f}"


def _fmt_size(m: AggregatedMetric) -> str:
    """Format size in bytes."""
    return f"{m.median:.0f}"


def _fmt_throughput(m: AggregatedMetric) -> str:
    """Format throughput as Kmsg/s with CI."""
    val = m.median / 1000.0
    lo = m.ci_low / 1000.0
    hi = m.ci_high / 1000.0
    if val >= 1000:
        return f"{val:.0f} [{lo:.0f}, {hi:.0f}]"
    else:
        return f"{val:.1f} [{lo:.1f}, {hi:.1f}]"


def generate_scenario_table(
    results: list[ProtocolScenarioResult],
    scenario: str,
) -> str:
    """Generate LaTeX table for a single scenario."""
    scenario_results = [r for r in results if r.scenario == scenario]
    # Sort by protocol order
    order = {p: i for i, p in enumerate(PROTOCOL_ORDER)}
    scenario_results.sort(key=lambda r: order.get(r.protocol, 99))

    disp = SCENARIO_DISPLAY.get(scenario, scenario)

    lines = []
    lines.append(r"\begin{table}[htbp]")
    lines.append(r"\centering")
    lines.append(f"\\caption{{Results for {disp}}}")
    lines.append(f"\\label{{tab:results_{scenario}}}")
    lines.append(r"\begin{tabular}{l r r r r r r}")
    lines.append(r"\hline")
    lines.append(
        r"Protocol & RT p50 ($\mu$s) & RT p99 ($\mu$s) & TAR & LSC & Size (B) & TP (Kmsg/s) \\"
    )
    lines.append(r"\hline")

    for r in scenario_results:
        name = PROTOCOL_DISPLAY.get(r.protocol, r.protocol)
        p50 = _fmt_latency_us(r.rt_p50_ns)
        p99 = _fmt_latency_us(r.tlp)
        tar = _fmt_ratio(r.tar)
        lsc = _fmt_ratio_short(r.lsc)
        size = _fmt_size(r.se)
        tp = _fmt_throughput(r.tp)
        lines.append(f"  {name} & {p50} & {p99} & {tar} & {lsc} & {size} & {tp} \\\\")

    lines.append(r"\hline")
    lines.append(r"\end{tabular}")
    lines.append(r"\end{table}")

    return "\n".join(lines)


def generate_detailed_scenario_table(
    results: list[ProtocolScenarioResult],
    scenario: str,
) -> str:
    """
    Generate detailed LaTeX table showing encode, decode, and round-trip
    metrics separately for diagnostic analysis (Section IV-A.1).
    """
    scenario_results = [r for r in results if r.scenario == scenario]
    order = {p: i for i, p in enumerate(PROTOCOL_ORDER)}
    scenario_results.sort(key=lambda r: order.get(r.protocol, 99))

    disp = SCENARIO_DISPLAY.get(scenario, scenario)

    lines = []
    lines.append(r"\begin{table*}[htbp]")
    lines.append(r"\centering")
    lines.append(f"\\caption{{Encode/Decode Detail for {disp}}}")
    lines.append(f"\\label{{tab:detail_{scenario}}}")
    lines.append(r"\begin{tabular}{l r r r r r r r r}")
    lines.append(r"\hline")
    lines.append(
        r"Protocol & Enc p50 ($\mu$s) & Enc p99 ($\mu$s) & Enc TAR & Enc CV"
        r" & Dec p50 ($\mu$s) & Dec p99 ($\mu$s) & Dec TAR & Dec CV \\"
    )
    lines.append(r"\hline")

    for r in scenario_results:
        name = PROTOCOL_DISPLAY.get(r.protocol, r.protocol)
        enc_p50 = _fmt_latency_us(r.encode_p50_ns) if r.encode_p50_ns else "--"
        enc_p99 = _fmt_latency_us(r.encode_p99_ns) if r.encode_p99_ns else "--"
        enc_tar = _fmt_ratio(r.encode_tar_p99) if r.encode_tar_p99 else "--"
        enc_cv = _fmt_ratio_short(r.encode_cv) if r.encode_cv else "--"
        dec_p50 = _fmt_latency_us(r.decode_p50_ns) if r.decode_p50_ns else "--"
        dec_p99 = _fmt_latency_us(r.decode_p99_ns) if r.decode_p99_ns else "--"
        dec_tar = _fmt_ratio(r.decode_tar_p99) if r.decode_tar_p99 else "--"
        dec_cv = _fmt_ratio_short(r.decode_cv) if r.decode_cv else "--"
        lines.append(
            f"  {name} & {enc_p50} & {enc_p99} & {enc_tar} & {enc_cv}"
            f" & {dec_p50} & {dec_p99} & {dec_tar} & {dec_cv} \\\\"
        )

    lines.append(r"\hline")
    lines.append(r"\end{tabular}")
    lines.append(r"\end{table*}")

    return "\n".join(lines)


def generate_composite_score_table(
    profile_scores: dict[str, dict[tuple[str, str], float]],
    rankings: dict[str, dict[str, dict[str, int]]] | None = None,
) -> str:
    """Generate LaTeX table of composite scores for all profiles."""
    lines = []
    lines.append(r"\begin{table*}[htbp]")
    lines.append(r"\centering")
    lines.append(r"\caption{Composite Scores by Usage Profile}")
    lines.append(r"\label{tab:composite_scores}")

    for profile_name, scores in profile_scores.items():
        profile_display = profile_name.replace("_", "-").title()
        weights = PROFILES[profile_name]
        weight_str = ", ".join(
            f"$w_{{\\mathrm{{{m}}}}}={v:.2f}$" for m, v in weights.items()
        )

        cols = "l" + "r" * len(SCENARIO_ORDER) + "r"
        lines.append(f"\\begin{{tabular}}{{{cols}}}")
        lines.append(r"\hline")

        header_scenarios = " & ".join(
            SCENARIO_SHORT.get(s, s) for s in SCENARIO_ORDER
        )
        lines.append(
            f"\\multicolumn{{{len(SCENARIO_ORDER) + 2}}}{{l}}"
            f"{{\\textbf{{{profile_display}}} ({weight_str})}} \\\\"
        )
        lines.append(r"\hline")
        lines.append(f"Protocol & {header_scenarios} & Mean Rank \\\\")
        lines.append(r"\hline")

        protocols = sorted(
            set(p for p, _ in scores.keys()),
            key=lambda p: PROTOCOL_ORDER.index(p) if p in PROTOCOL_ORDER else 99,
        )

        for protocol in protocols:
            name = PROTOCOL_DISPLAY.get(protocol, protocol)
            vals = []
            rank_sum = 0
            rank_count = 0

            for scenario in SCENARIO_ORDER:
                key = (protocol, scenario)
                if key in scores:
                    score = scores[key]
                    vals.append(f"{score:.3f}")

                    # Compute rank for this scenario
                    scenario_scores = sorted(
                        [
                            (p, scores[(p, scenario)])
                            for p in protocols
                            if (p, scenario) in scores
                        ],
                        key=lambda x: x[1],
                    )
                    rank = next(
                        (i + 1
                         for i, (p, _) in enumerate(scenario_scores)
                         if p == protocol),
                        None,
                    )
                    if rank is not None:
                        rank_sum += rank
                        rank_count += 1
                else:
                    vals.append("--")

            mean_rank = f"{rank_sum / rank_count:.1f}" if rank_count > 0 else "--"
            vals_str = " & ".join(vals)
            lines.append(f"  {name} & {vals_str} & {mean_rank} \\\\")

        lines.append(r"\hline")
        lines.append(r"\end{tabular}")
        lines.append(r"\vspace{0.5em}")
        lines.append("")

    lines.append(r"\end{table*}")
    return "\n".join(lines)


def generate_monte_carlo_table(
    win_fractions: dict[str, dict[str, float]],
) -> str:
    """Generate LaTeX table of Monte Carlo robustness results."""
    lines = []
    lines.append(r"\begin{table}[htbp]")
    lines.append(r"\centering")
    lines.append(
        r"\caption{Monte Carlo Robustness: Win Fraction (\%) over 10{,}000 Dirichlet Samples}"
    )
    lines.append(r"\label{tab:monte_carlo}")

    cols = "l" + "r" * len(SCENARIO_ORDER) + "r"
    lines.append(f"\\begin{{tabular}}{{{cols}}}")
    lines.append(r"\hline")

    header = " & ".join(SCENARIO_SHORT.get(s, s) for s in SCENARIO_ORDER)
    lines.append(f"Protocol & {header} & Overall \\\\")
    lines.append(r"\hline")

    protocols = sorted(
        win_fractions.keys(),
        key=lambda p: PROTOCOL_ORDER.index(p) if p in PROTOCOL_ORDER else 99,
    )

    for protocol in protocols:
        name = PROTOCOL_DISPLAY.get(protocol, protocol)
        vals = []
        total = 0.0
        count = 0

        for scenario in SCENARIO_ORDER:
            if scenario not in win_fractions[protocol]:
                vals.append("--")
                continue
            frac = win_fractions[protocol][scenario]
            vals.append(f"{frac * 100:.1f}")
            total += frac
            count += 1

        overall = total / count * 100 if count > 0 else 0
        vals_str = " & ".join(vals)
        lines.append(f"  {name} & {vals_str} & {overall:.1f} \\\\")

    lines.append(r"\hline")
    lines.append(r"\end{tabular}")
    lines.append(r"\end{table}")

    return "\n".join(lines)


def generate_significance_table(comparison: pd.DataFrame) -> str:
    """Protocol pairs with a significant difference, per scenario and metric."""
    metrics = list(comparison["metric"].unique())
    lines = [
        r"\begin{table}[htbp]",
        r"\centering",
        r"\caption{Protocol Pairs with a Significant Difference"
        r" (Paired Wilcoxon Test, Holm-Adjusted $p < 0.05$)}",
        r"\label{tab:significance}",
        f"\\begin{{tabular}}{{l{'r' * len(metrics)}}}",
        r"\hline",
        "Scenario & " + " & ".join(metrics) + r" \\",
        r"\hline",
    ]
    for scenario in SCENARIO_ORDER:
        rows = comparison[comparison["scenario"] == scenario]
        if rows.empty:
            continue
        cells = []
        for metric in metrics:
            significant = rows.loc[rows["metric"] == metric, "significant"]
            cells.append(f"{significant.sum()}/{len(significant)}")
        lines.append(f"  {SCENARIO_DISPLAY[scenario]} & " + " & ".join(cells) + r" \\")
    lines += [r"\hline", r"\end{tabular}", r"\end{table}"]
    return "\n".join(lines)


def generate_machine_rank_table(
    results: dict[str, list[ProtocolScenarioResult]],
    agreement: pd.DataFrame,
) -> str:
    """Round-trip p99 rank of each protocol on each machine, and pairwise agreement."""
    machines = list(results)
    lines = [
        r"\begin{table*}[htbp]",
        r"\centering",
        r"\caption{Rank by Round-Trip p99 on Each Machine (" + " / ".join(machines) + ")}",
        r"\label{tab:machine_ranks}",
        f"\\begin{{tabular}}{{l{'c' * len(SCENARIO_ORDER)}}}",
        r"\hline",
        "Protocol & " + " & ".join(SCENARIO_SHORT[s] for s in SCENARIO_ORDER) + r" \\",
        r"\hline",
    ]
    ranks = {}
    for machine, machine_results in results.items():
        for scenario in SCENARIO_ORDER:
            tlp = {r.protocol: r.tlp.median for r in machine_results if r.scenario == scenario}
            for protocol, value in tlp.items():
                # Equal medians share a rank.
                ranks[machine, scenario, protocol] = 1 + sum(v < value for v in tlp.values())
    for protocol in PROTOCOL_ORDER:
        cells = [
            " / ".join(str(ranks.get((m, s, protocol), "--")) for m in machines)
            for s in SCENARIO_ORDER
        ]
        lines.append(f"  {PROTOCOL_DISPLAY[protocol]} & " + " & ".join(cells) + r" \\")
    lines.append(r"\hline")

    tlp_pairs = agreement[agreement["metric"] == "TLP"]
    for verdict in ["agree", "inconclusive", "conflict"]:
        cells = []
        for scenario in SCENARIO_ORDER:
            verdicts = tlp_pairs.loc[tlp_pairs["scenario"] == scenario, "verdict"]
            cells.append(f"{(verdicts == verdict).sum()}/{len(verdicts)}")
        lines.append(f"  Pairs: {verdict} & " + " & ".join(cells) + r" \\")
    lines += [r"\hline", r"\end{tabular}", r"\end{table*}"]
    return "\n".join(lines)


def generate_ranking_variants_table(variants: pd.DataFrame) -> str:
    """Winning protocol per scenario when the ranking method or its input changes."""
    lines = [
        r"\begin{table*}[htbp]",
        r"\centering",
        r"\caption{Best Protocol under Other Ranking Methods, without One Metric, and without"
        r" JSON ($\tau$: Mean Kendall Correlation with the Weighted-Sum Order)}",
        r"\label{tab:ranking_variants}",
        f"\\begin{{tabular}}{{l{'l' * len(SCENARIO_ORDER)}r}}",
        r"\hline",
        "Variant & " + " & ".join(SCENARIO_SHORT[s] for s in SCENARIO_ORDER) + r" & $\tau$ \\",
    ]
    for profile, rows in variants.groupby("profile", sort=False):
        title = profile.replace("_", "-").title()
        lines += [
            r"\hline",
            f"\\multicolumn{{{len(SCENARIO_ORDER) + 2}}}{{l}}{{\\textbf{{{title}}}}} \\\\",
        ]
        for variant, cells in rows.groupby("variant", sort=False):
            winners = cells.set_index("scenario")["winner"]
            names = [
                " = ".join(PROTOCOL_DISPLAY[p] for p in winners[s].split("="))
                if isinstance(winners.get(s), str)
                else "--"
                for s in SCENARIO_ORDER
            ]
            tau = cells["kendall_tau"].mean()
            lines.append(f"  {variant} & " + " & ".join(names) + f" & {tau:.2f} \\\\")
    lines += [r"\hline", r"\end{tabular}", r"\end{table*}"]
    return "\n".join(lines)


def generate_weight_robustness_table(robustness: pd.DataFrame) -> str:
    """Most frequent winner under random weights that keep a profile's priority order."""
    lines = [
        r"\begin{table*}[htbp]",
        r"\centering",
        r"\caption{Most Frequent Best Protocol and Its Share (\%) of Random Weights"
        r" That Keep the Priority Order of the Profile}",
        r"\label{tab:weight_robustness}",
        f"\\begin{{tabular}}{{l{'l' * len(SCENARIO_ORDER)}}}",
        r"\hline",
        "Method & " + " & ".join(SCENARIO_SHORT[s] for s in SCENARIO_ORDER) + r" \\",
    ]
    for profile, rows in robustness.groupby("profile", sort=False):
        title = profile.replace("_", "-").title()
        lines += [
            r"\hline",
            f"\\multicolumn{{{len(SCENARIO_ORDER) + 1}}}{{l}}{{\\textbf{{{title}}}}} \\\\",
        ]
        for method, wins in rows.groupby("method", sort=False):
            cells = []
            for scenario in SCENARIO_ORDER:
                shares = wins[wins["scenario"] == scenario]
                if shares.empty:
                    cells.append("--")
                    continue
                best = shares.loc[shares["win_fraction"].idxmax()]
                name = PROTOCOL_DISPLAY[best["protocol"]]
                cells.append(f"{name} {best['win_fraction'] * 100:.0f}")
            lines.append(f"  {method} & " + " & ".join(cells) + r" \\")
    lines += [r"\hline", r"\end{tabular}", r"\end{table*}"]
    return "\n".join(lines)
