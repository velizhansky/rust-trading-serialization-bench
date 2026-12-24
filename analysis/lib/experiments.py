"""
Experiments outside the main ranking: message types within S6 and S7, partial
access, memory load, and network. Each has a function that summarizes the runs
and one that writes the LaTeX table.

Two conditions are always compared run by run on the same seeds, with the same
test as the main comparison (see significance.py). Partial access and memory load
are measured together with their own baseline runs.
"""

import json
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd

from .bootstrap import bca_bootstrap_ci
from .scoring import PROTOCOL_ORDER, SCENARIO_ORDER, drop_undefined_ratios
from .significance import ALPHA, compare_protocols, holm_adjust, wilcoxon_exact
from .tables import PROTOCOL_DISPLAY, SCENARIO_DISPLAY

# Control of the network experiment, see src/evaluation/network.rs
CONTROL = "raw"
CONTROL_DISPLAY = "SBE bytes only"

MESSAGE_TYPES = {
    "tick": "Tick",
    "order": "Order",
    "book_small": "OB-5",
    "book_medium": "OB-20",
    "book_large": "OB-100",
    "all": "All",
}

# A percentile is reported only if at least this many messages of a run lie above it.
MIN_TAIL_MESSAGES = 10

# Below this share of the requested rate a network run counts as overloaded.
MIN_ACHIEVED_RATE = 0.99


def _name(protocol: str) -> str:
    return CONTROL_DISPLAY if protocol == CONTROL else PROTOCOL_DISPLAY[protocol]


def _sorted(df: pd.DataFrame, by: list[str]) -> pd.DataFrame:
    """Sorts rows by protocol, scenario and message type in the order of the paper."""
    orders = {
        "protocol": [CONTROL, *PROTOCOL_ORDER],
        "scenario": SCENARIO_ORDER,
        "message_type": list(MESSAGE_TYPES),
    }
    return df.sort_values(
        by, key=lambda c: c.map(orders[c.name].index) if c.name in orders else c
    ).reset_index(drop=True)


def _us(nanoseconds: float) -> str:
    """Microseconds with three significant digits."""
    value = nanoseconds / 1000
    digits = 0 if value == 0 else int(np.floor(np.log10(abs(value))))
    return f"{value:.{min(3, max(0, 2 - digits))}f}"


def _tar(value: float) -> str:
    return "--" if np.isnan(value) else f"{value:.1f}"


def _table(caption: str, label: str, columns: str, header: str, body: list[str]) -> str:
    return "\n".join([
        r"\begin{table*}[htbp]",
        r"\centering",
        f"\\caption{{{caption}}}",
        f"\\label{{tab:{label}}}",
        f"\\begin{{tabular}}{{{columns}}}",
        r"\hline",
        header + r" \\",
        *body,
        r"\hline",
        r"\end{tabular}",
        r"\end{table*}",
    ])


def load_conditions(csv_path: str, column: str) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Baseline and changed runs of the partial access or memory load experiment."""
    runs = drop_undefined_ratios(pd.read_csv(csv_path))
    baseline = runs[column].isin(["full", 0])
    if baseline.all() or not baseline.any():
        raise ValueError(f"{csv_path}: needs runs with two different values of {column}")
    return runs[baseline], runs[~baseline]


def compare_conditions(
    base: pd.DataFrame, changed: pd.DataFrame, columns: list[str], n_resamples: int
) -> pd.DataFrame:
    """
    `changed` against `base` for every protocol and scenario in both. The ratio is
    changed / base. P-values are Holm-adjusted within each column.
    """
    key = ["protocol", "scenario", "seed"]
    merged = base.merge(changed, on=key, suffixes=("_base", "_changed"), validate="1:1")
    if merged.empty:
        raise ValueError("the two experiments have no runs in common")
    rows = []
    for (protocol, scenario), group in merged.groupby(["protocol", "scenario"]):
        for column in columns:
            before = group[f"{column}_base"].to_numpy(dtype=float)
            after = group[f"{column}_changed"].to_numpy(dtype=float)
            ratio = (
                bca_bootstrap_ci(after / before, n_resamples)
                if (before > 0).all()
                else [np.nan] * 3
            )
            rows.append({
                "protocol": protocol,
                "scenario": scenario,
                "metric": column,
                "pairs": len(group),
                "median_base": np.median(before),
                "median_changed": np.median(after),
                "ratio": ratio[0],
                "ratio_ci_low": ratio[1],
                "ratio_ci_high": ratio[2],
                "p_value": wilcoxon_exact(after - before),
            })
    result = pd.DataFrame(rows)
    result["p_holm"] = result.groupby("metric")["p_value"].transform(holm_adjust)
    result["significant"] = result["p_holm"] < ALPHA
    return _sorted(result, ["metric", "scenario", "protocol"])


def _ratio_cells(row: pd.Series, digits: int) -> str:
    """'before & after & ratio [CI]', with a star if the change is significant."""
    if np.isnan(row["ratio"]):
        ratio = "--"
    else:
        ratio = (
            f"{row['ratio']:.{digits}f} "
            f"[{row['ratio_ci_low']:.{digits}f}, {row['ratio_ci_high']:.{digits}f}]"
        )
    star = "$^*$" if row["significant"] else ""
    return f"{_us(row['median_base'])} & {_us(row['median_changed'])} & {ratio}{star}"


# --- Message types within the mixed scenarios --------------------------------


def load_message_types(df: pd.DataFrame, runs_dir: str) -> pd.DataFrame:
    """
    Round-trip latency per message type, plus the whole mix as type "all", from
    the per-run JSON files that belong to the S6 and S7 rows of `df`. Each file is
    taken from `runs_dir` or, if it is not there, from its raw_runs.zip. Empty if
    the runs predate the breakdown.
    """
    places, archive = [Path(runs_dir)], Path(runs_dir, "raw_runs.zip")
    if archive.exists():
        places.append(zipfile.Path(archive))
    rows, missing = [], []
    for scenario in ["mixed", "burst"]:
        for row in df[df["scenario"] == scenario].itertuples():
            name = f"run_{row.protocol}_{scenario}_{row.seed}.json"
            path = next((place / name for place in places if (place / name).exists()), None)
            if path is None:
                missing.append(name)
                continue
            run = json.loads(path.read_text(encoding="utf-8"))["run"]
            found = (run["protocol_name"], run["scenario_name"], run["seed"],
                     run["roundtrip_latency"]["p99_ns"])
            if found != (row.protocol, scenario, row.seed, row.rt_p99_ns):
                raise ValueError(f"{path} and the CSV come from different runs")
            by_type = run.get("by_message_type")
            if not by_type:
                missing.append(name)
                continue
            parts = by_type + [
                {"message_type": "all", "roundtrip_latency": run["roundtrip_latency"]}
            ]
            for part in parts:
                latency = part["roundtrip_latency"]
                rows.append({
                    "protocol": run["protocol_name"],
                    "scenario": scenario,
                    "seed": run["seed"],
                    "message_type": part["message_type"],
                    "p50_ns": latency["median_ns"],
                    "p99_ns": latency["p99_ns"],
                    # A zero median is below the timer step and says nothing about the ratio.
                    "tar": latency["tail_amplification_p99"] if latency["median_ns"] else np.nan,
                })
    if rows and missing:
        raise ValueError(f"no per-type data for {len(missing)} runs, first {missing[0]}")
    return pd.DataFrame(rows)


def summarize_message_types(runs: pd.DataFrame, n_resamples: int) -> pd.DataFrame:
    rows = []
    for key, group in runs.groupby(["protocol", "scenario", "message_type"]):
        unknown = group["tar"].isna().any()
        tar, tar_low, tar_high = (
            [np.nan] * 3 if unknown else bca_bootstrap_ci(group["tar"], n_resamples)
        )
        rows.append({
            **dict(zip(["protocol", "scenario", "message_type"], key)),
            "runs": len(group),
            "p50_ns": group["p50_ns"].median(),
            "p99_ns": group["p99_ns"].median(),
            "tar": tar,
            "tar_ci_low": tar_low,
            "tar_ci_high": tar_high,
        })
    return _sorted(pd.DataFrame(rows), ["scenario", "protocol", "message_type"])


def message_type_table(summary: pd.DataFrame) -> str:
    body = []
    for scenario, rows in summary.groupby("scenario", sort=False):
        body += [
            r"\hline",
            f"\\multicolumn{{{len(MESSAGE_TYPES) + 1}}}{{l}}"
            f"{{\\textbf{{{SCENARIO_DISPLAY[scenario]}}}}} \\\\",
        ]
        for protocol, cells in rows.groupby("protocol", sort=False):
            by_type = cells.set_index("message_type")
            values = [
                f"{_us(by_type.at[t, 'p99_ns'])} ({_tar(by_type.at[t, 'tar'])})"
                if t in by_type.index
                else "--"
                for t in MESSAGE_TYPES
            ]
            body.append(f"  {_name(protocol)} & " + " & ".join(values) + r" \\")
    return _table(
        r"Round-Trip p99 ($\mu$s) and TAR (in Parentheses) by Message Type within the"
        r" Mixed Scenarios",
        "message_types",
        "l" + "r" * len(MESSAGE_TYPES),
        "Protocol & " + " & ".join(MESSAGE_TYPES.values()),
        body,
    )


# --- Partial access and memory load ------------------------------------------


def partial_access_table(comparison: pd.DataFrame) -> str:
    """
    Mean decode time when reading every field and when reading one price. The mean,
    because one price takes about one timer step and percentiles jump between steps.
    """
    rows = comparison[comparison["metric"] == "decode_mean_ns"]
    body = []
    for scenario, group in rows.groupby("scenario", sort=False):
        body.append(r"\hline")
        for _, row in group.iterrows():
            body.append(
                f"  {SCENARIO_DISPLAY[scenario]} & {_name(row['protocol'])} & "
                + _ratio_cells(row, 3) + r" \\"
            )
    return _table(
        r"Mean Decode Time ($\mu$s): Every Field versus the First Ask Price"
        r" ($^*$: Holm-Adjusted $p < 0.05$)",
        "partial_access",
        "llrrr",
        "Scenario & Protocol & Every field & One price & Ratio [95\\% CI]",
        body,
    )


def memory_load_table(comparison: pd.DataFrame) -> str:
    """Round-trip p99 and p99.9 without and with load on neighbouring cores."""
    body = []
    for scenario, group in comparison.groupby("scenario", sort=False):
        body.append(r"\hline")
        for protocol, rows in group.groupby("protocol", sort=False):
            by_metric = rows.set_index("metric")
            cells = [_ratio_cells(by_metric.loc[m], 2) for m in ["rt_p99_ns", "rt_p999_ns"]]
            body.append(
                f"  {SCENARIO_DISPLAY[scenario]} & {_name(protocol)} & "
                + " & ".join(cells) + r" \\"
            )
    return _table(
        r"Round-Trip Latency ($\mu$s) without and with Cache and Memory Load from Neighbouring Cores"
        r" ($^*$: Holm-Adjusted $p < 0.05$)",
        "memory_load",
        "llrrrrrr",
        "Scenario & Protocol & p99 idle & p99 load & Ratio [95\\% CI]"
        " & p99.9 idle & p99.9 load & Ratio [95\\% CI]",
        body,
    )


# --- Network -----------------------------------------------------------------


def summarize_network(runs: pd.DataFrame, n_resamples: int) -> pd.DataFrame:
    """
    Request latency per protocol, scenario, rate and memory load, and its paired
    difference from the control with the same seed. The control sends the bytes of
    SBE, so for other formats the difference also contains the effect of message
    size, and a difference of percentiles is not a percentile of the codec's time.
    To say that one protocol is faster than another, use `network_pairs`.

    Holm covers all protocols, scenarios and rates for one percentile. p99.9 is
    left empty at low rates, where it would rest on a handful of messages per run.
    """
    condition = ["scenario", "rate", "load_cores"]
    runs = runs.set_index([*condition, "protocol", "seed"]).sort_index()
    if runs.index.has_duplicates:
        raise ValueError("network: repeated runs")
    rows = []
    for (*key, protocol), group in runs.groupby([*condition, "protocol"]):
        group = group.droplevel([*condition, "protocol"])
        row = {
            **dict(zip(condition, key)),
            "protocol": protocol,
            "runs": len(group),
            "pairs": 0,
            "achieved_rate": group["achieved_rate"].median(),
            "payload_bytes": group["payload_mean_bytes"].median(),
            "encode_p50_ns": group["encode_p50_ns"].median(),
            "decode_p50_ns": group["decode_p50_ns"].median(),
            "overloaded_runs": (group["achieved_rate"] < MIN_ACHIEVED_RATE * key[1]).sum(),
        }
        for q, tail in [("p50", 0.5), ("p99", 0.01), ("p999", 0.001)]:
            if round(group["messages"].min() * tail) < MIN_TAIL_MESSAGES:
                continue
            column = f"total_{q}_ns"
            row[f"{q}_ns"], row[f"{q}_ci_low"], row[f"{q}_ci_high"] = bca_bootstrap_ci(
                group[column], n_resamples
            )
            if protocol != CONTROL and (*key, CONTROL) in runs.index.droplevel("seed"):
                added = (group[column] - runs.loc[(*key, CONTROL), column]).dropna()
                row["pairs"] = len(added)
                (
                    row[f"{q}_added_ns"],
                    row[f"{q}_added_ci_low"],
                    row[f"{q}_added_ci_high"],
                ) = bca_bootstrap_ci(added, n_resamples)
                row[f"{q}_added_p"] = wilcoxon_exact(added)
        rows.append(row)
    result = pd.DataFrame(rows)
    for q in ["p50", "p99", "p999"]:
        if f"{q}_added_p" in result:
            tested = result[f"{q}_added_p"].notna()
            result.loc[tested, f"{q}_added_p_holm"] = holm_adjust(
                result.loc[tested, f"{q}_added_p"]
            )
    return _sorted(result, [*condition, "protocol"])


def network_pairs(runs: pd.DataFrame, n_resamples: int) -> pd.DataFrame:
    """Every two protocols compared directly under the same scenario, rate and load."""
    return compare_protocols(
        runs[runs["protocol"] != CONTROL],
        n_resamples,
        metrics={"p50": "total_p50_ns", "p99": "total_p99_ns"},
        condition=("scenario", "rate", "load_cores"),
    )


def network_table(summary: pd.DataFrame) -> str:
    body = []
    condition = ["scenario", "rate", "load_cores"]
    for (scenario, rate, load), rows in summary.groupby(condition, sort=False):
        title = f"{SCENARIO_DISPLAY[scenario]}, " + f"{rate:,} messages/s".replace(",", "{,}")
        if load:
            title += f", cache and memory load from {load} cores"
        body += [r"\hline", f"\\multicolumn{{6}}{{l}}{{\\textbf{{{title}}}}} \\\\"]
        for _, row in rows.iterrows():
            cells = []
            for q in ["p50", "p99"]:
                cells.append(
                    f"{_us(row[f'{q}_ns'])} "
                    f"[{_us(row[f'{q}_ci_low'])}, {_us(row[f'{q}_ci_high'])}]"
                )
                added = row.get(f"{q}_added_ns", np.nan)
                if np.isnan(added):
                    cells.append("--")
                else:
                    star = "$^*$" if row[f"{q}_added_p_holm"] < ALPHA else ""
                    cells.append(f"{added / 1000:+.2f}{star}")
            mark = "$^\\dagger$" if row["overloaded_runs"] else ""
            body.append(
                f"  {_name(row['protocol'])}{mark} & {row['payload_bytes']:.0f} & "
                + " & ".join(cells) + r" \\"
            )
    return _table(
        r"Request Latency over the Network ($\mu$s) and Its Difference ($\Delta$) from the"
        r" Control, Which Sends the Same SBE Bytes without Encoding or Reading Them"
        r" ($^*$: Holm-Adjusted $p < 0.05$; $^\dagger$: Rate Not Sustained)",
        "network",
        "lrrrrr",
        "Protocol & Size (B) & p50 [95\\% CI] & $\\Delta$ p50 & p99 [95\\% CI] & $\\Delta$ p99",
        body,
    )
