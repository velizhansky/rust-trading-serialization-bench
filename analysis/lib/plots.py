"""
Figures for IEEE Access.

Every figure is drawn at the size it has in the paper, one or two columns wide,
so the font sizes below are the printed ones. Include the PDF without scaling
beyond \\columnwidth or \\textwidth.
"""

import os

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from matplotlib.ticker import FuncFormatter, NullFormatter

from .experiments import CONTROL, CONTROL_DISPLAY, MESSAGE_TYPES
from .scoring import PROTOCOL_ORDER, SCENARIO_ORDER
from .tables import PROTOCOL_DISPLAY, SCENARIO_DISPLAY, SCENARIO_SHORT

ONE_COLUMN = 3.5  # inches
TWO_COLUMNS = 7.16

INK = "#333333"
MUTED = "#999999"

# Wong palette without its yellow, which is too light on paper. Color alone is
# not enough for every reader, so each protocol also has its own marker.
COLORS = {
    "json": "#E69F00",
    "bincode": "#56B4E9",
    "rkyv": "#009E73",
    "protobuf": "#D55E00",
    "flatbuffers": "#CC79A7",
    "sbe": "#0072B2",
    CONTROL: "#333333",
}
MARKERS = {
    "json": "o",
    "bincode": "s",
    "rkyv": "^",
    "protobuf": "D",
    "flatbuffers": "v",
    "sbe": "P",
    CONTROL: "x",
}
# Ordered values: one hue from light to dark.
PERCENTILES = [
    ("p50", "rt_p50_ns", "#9ecae1", "o"),
    ("p99", "tlp", "#4a98c9", "s"),
    ("p99.9", "rt_p999_ns", "#1764ab", "^"),
    ("p99.99", "rt_p9999_ns", "#08306b", "D"),
]

plt.rcParams.update({
    "font.family": "sans-serif",
    "font.sans-serif": ["Arial", "Helvetica", "Liberation Sans", "DejaVu Sans"],
    "font.size": 8,
    "axes.titlesize": 8,
    "axes.labelsize": 8,
    "xtick.labelsize": 8,
    "ytick.labelsize": 8,
    "legend.fontsize": 8,
    "legend.frameon": False,
    "legend.handletextpad": 0.4,
    "legend.columnspacing": 1.0,
    "axes.spines.top": False,
    "axes.spines.right": False,
    "axes.edgecolor": MUTED,
    "axes.labelcolor": INK,
    "text.color": INK,
    "xtick.color": INK,
    "ytick.color": INK,
    "axes.linewidth": 0.6,
    "axes.axisbelow": True,
    "grid.color": "#E3E3E3",
    "grid.linewidth": 0.6,
    "lines.linewidth": 1.3,
    "lines.markersize": 4.5,
    "pdf.fonttype": 42,  # embed TrueType fonts, IEEE rejects Type 3
    "figure.constrained_layout.use": True,
})


def _label(protocol):
    return CONTROL_DISPLAY if protocol == CONTROL else PROTOCOL_DISPLAY[protocol]


def _present(protocols):
    return [p for p in [CONTROL, *PROTOCOL_ORDER] if p in set(protocols)]


def _log_axis(axis):
    axis.axes.set(**{f"{axis.axis_name}scale": "log"})
    axis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:g}"))
    axis.set_minor_formatter(NullFormatter())


def _save(fig, plots_dir, name):
    for extension in ["png", "pdf"]:
        fig.savefig(os.path.join(plots_dir, f"{name}.{extension}"), dpi=300)
    plt.close(fig)


def _legend_above(fig, handles, labels, columns):
    fig.legend(handles, labels, loc="outside upper center", ncols=columns)


def _points(ax, x, median, low, high, protocol, **style):
    """Medians with confidence intervals in the color and marker of a protocol."""
    # Drawn separately from the marker: an interval need not contain the median.
    ax.vlines(x, low, high, color=COLORS[protocol], linewidth=0.8)
    return ax.plot(
        x,
        median,
        color=COLORS[protocol],
        marker=MARKERS[protocol],
        label=_label(protocol),
        **{"linestyle": "none", **style},
    )


def _dodge(count, step):
    return (np.arange(count) - (count - 1) / 2) * step


# --- Main experiment ---------------------------------------------------------


def tail_latency(results, scenario, plots_dir):
    """p50 to p99.99 of every protocol in one scenario."""
    rows = {r.protocol: r for r in results if r.scenario == scenario}
    protocols = _present(rows)
    fig, ax = plt.subplots(figsize=(ONE_COLUMN, 0.75 + 0.27 * len(protocols)))
    y = np.arange(len(protocols))
    medians = np.array([
        [getattr(rows[p], attribute).median / 1000 for _, attribute, _, _ in PERCENTILES]
        for p in protocols
    ])
    ax.hlines(y, medians.min(axis=1), medians.max(axis=1), color="#CCCCCC", linewidth=1.3)
    # Where p99.9 and p99.99 nearly coincide, they sit slightly above and below the line.
    crowded = (medians[:, 3] < 1.5 * medians[:, 2]).any()
    shifts = {"p99.9": -0.13, "p99.99": 0.13} if crowded else {}
    for i, (label, _, color, marker) in enumerate(PERCENTILES):
        y_marker = y + shifts.get(label, 0)
        ax.plot(medians[:, i], y_marker, marker, color=color, label=label, markersize=5)
    _log_axis(ax.xaxis)
    ax.set_yticks(y, [_label(p) for p in protocols])
    ax.set_ylim(len(protocols) - 0.5, -0.5)
    ax.tick_params(axis="y", length=0)
    ax.grid(axis="x")
    ax.set_xlabel("Round-trip latency (μs)")
    _legend_above(fig, *ax.get_legend_handles_labels(), len(PERCENTILES))
    _save(fig, plots_dir, f"tail_latency_{scenario}")


def tar_comparison(results, scenarios, protocols, plots_dir):
    fig, ax = plt.subplots(figsize=(TWO_COLUMNS, 2.6))
    x = np.arange(len(scenarios))
    by_key = {(r.protocol, r.scenario): r.tar for r in results}
    for protocol, shift in zip(protocols, _dodge(len(protocols), 0.13)):
        measured = [i for i, s in enumerate(scenarios) if (protocol, s) in by_key]
        tar = [by_key[protocol, scenarios[i]] for i in measured]
        _points(
            ax, x[measured] + shift, [t.median for t in tar], [t.ci_low for t in tar],
            [t.ci_high for t in tar], protocol,
        )
    _log_axis(ax.yaxis)
    ax.set_yticks([1, 2, 5, 10, 20, 50])
    ax.set_xticks(x, [SCENARIO_DISPLAY[s] for s in scenarios])
    ax.tick_params(axis="x", length=0)
    for boundary in x[1:] - 0.5:
        ax.axvline(boundary, color="#E3E3E3", linewidth=0.6)
    ax.set_xlim(-0.5, len(scenarios) - 0.5)
    ax.grid(axis="y")
    ax.set_ylabel("TAR (p99/p50)")
    _legend_above(fig, *ax.get_legend_handles_labels(), len(protocols))
    _save(fig, plots_dir, "tar_comparison")


def complexity_scaling(results, protocols, plots_dir):
    depths = {"book_small": "5", "book_medium": "20", "book_large": "100"}
    by_key = {(r.protocol, r.scenario): r.tlp for r in results}
    protocols = [p for p in protocols if all((p, s) in by_key for s in depths)]
    if not protocols:
        return
    fig, ax = plt.subplots(figsize=(ONE_COLUMN, 2.9))
    x = np.arange(len(depths))
    for protocol in protocols:
        tlp = [by_key[protocol, s] for s in depths]
        _points(
            ax, x, *(np.array([getattr(t, a) for t in tlp]) / 1000
                     for a in ["median", "ci_low", "ci_high"]),
            protocol, linestyle="-",
        )
    _log_axis(ax.yaxis)
    ax.set_xticks(x, depths.values())
    ax.set_xlim(-0.15, len(depths) - 0.85)
    ax.grid(axis="y")
    ax.set_xlabel("Price levels per side")
    ax.set_ylabel("Round-trip p99 (μs)")
    _legend_above(fig, *ax.get_legend_handles_labels(), 3)
    _save(fig, plots_dir, "complexity_scaling")


def directional_sweep(sweep, scenarios, plots_dir):
    """Best protocol as the weight of TLP grows; adjacent equal winners merge."""
    weights = sweep["w_tlp_values"]
    fig, ax = plt.subplots(figsize=(TWO_COLUMNS, 0.6 + 0.26 * len(scenarios)))
    for y, scenario in enumerate(scenarios):
        winners = sweep["winners"][scenario]
        start = 0
        for i in range(1, len(winners) + 1):
            if i == len(winners) or winners[i] != winners[start]:
                ax.barh(
                    y, i - start, left=start - 0.5, height=0.8, color=COLORS[winners[start]],
                    edgecolor="white", linewidth=1.5,
                )
                # Name written on a white label: readable on every color. The longest
                # one fits into a single step only if it is smaller.
                size, pad = (7, 0.5) if i - start == 1 else (8, 1.2)
                ax.text(
                    (start + i - 1) / 2, y, _label(winners[start]), ha="center", va="center",
                    fontsize=size, bbox={"facecolor": "white", "edgecolor": "none", "pad": pad},
                )
                start = i
    ax.set_xticks(range(len(weights)), [f"{w:.2f}" for w in weights])
    ax.set_yticks(range(len(scenarios)), [SCENARIO_DISPLAY[s] for s in scenarios])
    ax.set_ylim(len(scenarios) - 0.5, -0.5)
    ax.set_xlim(-0.5, len(weights) - 0.5)
    ax.tick_params(length=0)
    ax.spines[:].set_visible(False)
    ax.set_xlabel("Weight of TLP")
    _save(fig, plots_dir, "directional_sweep")


def monte_carlo(win_fractions, scenarios, protocols, plots_dir):
    fig, ax = plt.subplots(figsize=(TWO_COLUMNS, 0.9 + 0.26 * len(scenarios)))
    y = np.arange(len(scenarios))
    left = np.zeros(len(scenarios))
    for protocol in protocols:
        shares = np.array([win_fractions[protocol].get(s, 0) * 100 for s in scenarios])
        ax.barh(
            y, shares, left=left, height=0.8, color=COLORS[protocol], label=_label(protocol),
            edgecolor="white", linewidth=1.0,
        )
        for yi, share, start in zip(y, shares, left):
            if share >= 6:
                ax.text(
                    start + share / 2, yi, f"{share:.0f}", ha="center", va="center",
                    bbox={"facecolor": "white", "edgecolor": "none", "pad": 1.2},
                )
        left += shares
    ax.set_yticks(y, [SCENARIO_DISPLAY[s] for s in scenarios])
    ax.set_ylim(len(scenarios) - 0.5, -0.5)
    ax.set_xlim(0, 100)
    ax.tick_params(axis="y", length=0)
    ax.spines["left"].set_visible(False)
    ax.set_xlabel("Share of random weights under which the protocol is best (%)")
    _legend_above(fig, *ax.get_legend_handles_labels(), len(protocols))
    _save(fig, plots_dir, "monte_carlo_robustness")


def main_experiment(results, sweep, win_fractions, scenarios, ranked, protocols, plots_dir):
    """`ranked`: the scenarios that have a composite score."""
    for scenario in scenarios:
        tail_latency(results, scenario, plots_dir)
    tar_comparison(results, scenarios, protocols, plots_dir)
    complexity_scaling(results, protocols, plots_dir)
    directional_sweep(sweep, ranked, plots_dir)
    monte_carlo(win_fractions, ranked, protocols, plots_dir)


# --- Other experiments -------------------------------------------------------


def message_types(summary, plots_dir):
    """TAR of every message type alone and of the whole mix (S6)."""
    rows = summary[summary["scenario"] == "mixed"]
    if rows.empty:
        return
    fig, ax = plt.subplots(figsize=(ONE_COLUMN, 2.7))
    x = np.arange(len(MESSAGE_TYPES))
    protocols = _present(rows["protocol"])
    for protocol, shift in zip(protocols, _dodge(len(protocols), 0.12)):
        tar = rows[rows["protocol"] == protocol].set_index("message_type").reindex(MESSAGE_TYPES)
        _points(
            ax, x + shift, tar["tar"], tar["tar_ci_low"], tar["tar_ci_high"], protocol,
            markersize=4,
        )
    ax.axvspan(len(x) - 1.5, len(x) - 0.5, color="#F2F2F2", zorder=0)
    ax.set_xlim(-0.5, len(x) - 0.5)
    _log_axis(ax.yaxis)
    ax.set_yticks([1, 2, 5, 10, 20, 50])
    ax.set_xticks(x, MESSAGE_TYPES.values())
    ax.tick_params(axis="x", length=0)
    ax.grid(axis="y")
    ax.set_ylabel("TAR (p99/p50)")
    _legend_above(fig, *ax.get_legend_handles_labels(), 3)
    _save(fig, plots_dir, "message_types")


def partial_access(comparison, plots_dir):
    """Mean decode time for every field and for one price, deepest order book."""
    rows = comparison[
        (comparison["scenario"] == "book_large") & (comparison["metric"] == "decode_mean_ns")
    ]
    if rows.empty:
        return
    fig, ax = plt.subplots(figsize=(ONE_COLUMN, 0.75 + 0.27 * len(rows)))
    y = np.arange(len(rows))
    full, partial = rows["median_base"] / 1000, rows["median_changed"] / 1000
    ax.hlines(y, partial, full, color="#CCCCCC", linewidth=1.3)
    ax.plot(full, y, "o", color="#08306b", label="Every field", markersize=5.5)
    ax.plot(partial, y, "D", color="#4a98c9", label="One price", markersize=5.5)
    _log_axis(ax.xaxis)
    ax.set_yticks(y, [_label(p) for p in rows["protocol"]])
    ax.set_ylim(len(rows) - 0.5, -0.5)
    ax.tick_params(axis="y", length=0)
    ax.grid(axis="x")
    ax.set_xlabel("Mean decode time (μs), S5: OB-100")
    _legend_above(fig, *ax.get_legend_handles_labels(), 2)
    _save(fig, plots_dir, "partial_access")


def memory_load(comparison, plots_dir):
    """Latency with load relative to latency without it."""
    metrics = {"rt_p99_ns": "p99", "rt_p999_ns": "p99.9"}
    scenarios = [s for s in SCENARIO_ORDER if s in set(comparison["scenario"])]
    fig, axes = plt.subplots(
        1, len(metrics), figsize=(TWO_COLUMNS, 2.5), sharey=True, squeeze=False
    )
    x = np.arange(len(scenarios))
    protocols = _present(comparison["protocol"])
    for ax, (metric, title) in zip(axes[0], metrics.items()):
        rows = comparison[comparison["metric"] == metric]
        for protocol, shift in zip(protocols, _dodge(len(protocols), 0.12)):
            r = rows[rows["protocol"] == protocol].set_index("scenario").reindex(scenarios)
            _points(ax, x + shift, r["ratio"], r["ratio_ci_low"], r["ratio_ci_high"], protocol)
        ax.axhline(1, color=INK, linewidth=0.8)
        ax.set_xticks(x, [SCENARIO_DISPLAY[s] for s in scenarios])
        ax.tick_params(axis="x", length=0)
        ax.set_title(title)
        ax.grid(axis="y")
    axes[0][0].set_ylabel("Latency with load / without")
    _legend_above(fig, *axes[0][0].get_legend_handles_labels(), len(protocols))
    _save(fig, plots_dir, "memory_load")


def network(summary, plots_dir):
    """Request latency against the message rate, without memory load."""
    rows = summary[summary["load_cores"] == 0]
    scenarios = [s for s in SCENARIO_ORDER if s in set(rows["scenario"])]
    if not scenarios:
        return
    quantiles = {"p50_ns": "p50", "p99_ns": "p99"}
    rates = sorted(rows["rate"].unique())
    x = np.arange(len(rates))
    fig, axes = plt.subplots(
        1, len(scenarios) * 2, figsize=(TWO_COLUMNS, 2.5), squeeze=False
    )
    protocols = _present(rows["protocol"])
    panels = [(s, q) for s in scenarios for q in quantiles]
    for ax, (scenario, quantile) in zip(axes[0], panels):
        q = quantile.removesuffix("_ns")
        for protocol in protocols:
            r = rows[(rows["scenario"] == scenario) & (rows["protocol"] == protocol)]
            r = r.set_index("rate").reindex(rates)
            _points(
                ax, x, r[quantile] / 1000, r[f"{q}_ci_low"] / 1000, r[f"{q}_ci_high"] / 1000,
                protocol, linestyle="--" if protocol == CONTROL else "-",
            )
        # An overloaded protocol is far slower than the rest and needs a log axis.
        if rows.loc[rows["scenario"] == scenario, "overloaded_runs"].any():
            _log_axis(ax.yaxis)
        else:
            # Fitted to the medians: one wide interval must not flatten the panel.
            # Cut intervals run off the top edge; the table has them in full.
            ax.set_ylim(0, 1.3 * rows.loc[rows["scenario"] == scenario, quantile].max() / 1000)
        ax.set_xticks(x, [f"{rate / 1000:g}k" for rate in rates])
        ax.set_xlim(-0.2, len(rates) - 0.8)
        ax.set_title(f"{SCENARIO_SHORT[scenario]}, {quantiles[quantile]}")
        ax.grid(axis="y")
    axes[0][0].set_ylabel("Request latency (μs)")
    fig.supxlabel("Messages per second", fontsize=8, color=INK)
    _legend_above(fig, *axes[0][0].get_legend_handles_labels(), len(protocols))
    _save(fig, plots_dir, "network")
