"""
Paired significance tests between protocols, and agreement between machines.

Every protocol runs on the same 30 seeds, so runs are compared in pairs that
used identical messages: Wilcoxon signed-rank test, exact, two-sided. P-values
are adjusted with Holm's method over all protocol pairs and scenarios of one
metric on one machine.

A p-value only says that a difference is not noise. Its size is reported as the
median paired ratio with a BCa interval and as Cliff's delta: over all 30 x 30
combinations of a run of A and a run of B, not over the paired runs, the share
where A is higher minus the share where B is higher (-1..1).
"""

from itertools import combinations

import numpy as np
import pandas as pd
from scipy.stats import rankdata

from .bootstrap import bca_bootstrap_ci
from .scoring import METRIC_COLUMNS, PROTOCOL_ORDER, SCENARIO_ORDER

# Message size is left out: it follows from the format and is not measured with noise.
TESTED_METRICS = ["TLP", "TAR", "LSC", "TP"]
ALPHA = 0.05

# The most decimals of a value in all_runs.csv
CSV_DECIMALS = 6


def _restore_ties(diffs: np.ndarray) -> np.ndarray:
    """
    Differences of recorded values without the error of binary subtraction, which
    makes equal decimal differences unequal, so that they would get different ranks.
    """
    return np.round(np.asarray(diffs, dtype=np.float64), CSV_DECIMALS)


def signed_rank_sum(diffs: np.ndarray) -> float:
    """Wilcoxon statistic: positive when positive differences prevail."""
    diffs = _restore_ties(diffs)
    diffs = diffs[diffs != 0]
    return float(np.sum(np.sign(diffs) * rankdata(np.abs(diffs))))


def wilcoxon_exact(diffs: np.ndarray) -> float:
    """
    Two-sided exact p-value of the Wilcoxon signed-rank test.

    Counts all sign assignments, so it stays exact with tied differences, where
    scipy falls back to a normal approximation. Zero differences are dropped.
    Without any pairs, or with undefined ones, there is no p-value (NaN).
    """
    diffs = _restore_ties(diffs)
    if len(diffs) == 0 or np.isnan(diffs).any():
        return np.nan
    diffs = diffs[diffs != 0]
    if len(diffs) == 0:
        return 1.0
    # Doubled, because tied ranks can end in .5.
    ranks = np.rint(2 * rankdata(np.abs(diffs))).astype(int)
    total = ranks.sum()
    # counts[s] = number of sign assignments whose positive ranks add up to s
    counts = np.zeros(total + 1)
    counts[0] = 1
    for rank in ranks:
        counts[rank:] = counts[rank:] + counts[:-rank]
    positive = ranks[diffs > 0].sum()
    tail = counts[: min(positive, total - positive) + 1].sum()
    return float(min(1.0, 2 * tail / 2.0 ** len(ranks)))


def holm_adjust(p_values: np.ndarray) -> np.ndarray:
    """Holm step-down adjusted p-values, in the input order. NaN is not a test."""
    p_values = np.asarray(p_values, dtype=np.float64)
    order = np.argsort(p_values)[: np.count_nonzero(~np.isnan(p_values))]
    factors = len(order) - np.arange(len(order))
    adjusted = np.full_like(p_values, np.nan)
    adjusted[order] = np.minimum(1.0, np.maximum.accumulate(p_values[order] * factors))
    return adjusted


def cliffs_delta(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.sign(np.subtract.outer(a, b)).mean())


def compare_protocols(
    df: pd.DataFrame,
    n_resamples: int = 10_000,
    metrics: dict[str, str] | None = None,
    condition: tuple[str, ...] = ("scenario",),
) -> pd.DataFrame:
    """
    One row per metric, condition and protocol pair (A, B) of one machine, on the
    seeds both ran. `metrics` maps names to columns, TESTED_METRICS by default.
    A pair is left out where the metric is undefined for one of the two. Empty if
    there is nothing to compare: a single protocol, or no common seeds.
    """
    metrics = metrics or {m: METRIC_COLUMNS[m] for m in TESTED_METRICS}
    condition = list(condition)
    groups = sorted(
        df.groupby(condition), key=lambda g: (SCENARIO_ORDER.index(g[0][0]), *g[0][1:])
    )
    rows = []
    for metric, column in metrics.items():
        for key, group in groups:
            undefined = set(group.loc[group[column].isna(), "protocol"])
            table = group.pivot(index="seed", columns="protocol", values=column)
            protocols = [p for p in PROTOCOL_ORDER if p in table and p not in undefined]
            for a, b in combinations(protocols, 2):
                pairs = table[[a, b]].dropna()
                if pairs.empty:
                    continue
                x, y = pairs[a].to_numpy(), pairs[b].to_numpy()
                ratio, ratio_low, ratio_high = (
                    bca_bootstrap_ci(x / y, n_resamples) if (y > 0).all() else [np.nan] * 3
                )
                rows.append({
                    "metric": metric,
                    **dict(zip(condition, key)),
                    "protocol_a": a,
                    "protocol_b": b,
                    "pairs": len(pairs),
                    "median_a": np.median(x),
                    "median_b": np.median(y),
                    "ratio": ratio,
                    "ratio_ci_low": ratio_low,
                    "ratio_ci_high": ratio_high,
                    "cliffs_delta": cliffs_delta(x, y),
                    # Which protocol tends to be higher: 1 = A, -1 = B
                    "direction": int(np.sign(signed_rank_sum(x - y))),
                    "p_value": wilcoxon_exact(x - y),
                })
    result = pd.DataFrame(rows)
    if result.empty:
        return result
    result["p_holm"] = result.groupby("metric")["p_value"].transform(holm_adjust)
    result["significant"] = result["p_holm"] < ALPHA
    return result


def compare_machines(comparisons: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """
    Whether each protocol pair compares the same way on every machine.

    agree        - significant on every machine, in the same direction
    conflict     - significant in opposite directions on some machines
    inconclusive - not significant on at least one machine, no conflict
    """
    key = ["metric", "scenario", "protocol_a", "protocol_b"]
    directions = pd.DataFrame({
        machine: c.set_index(key).eval("direction * significant")
        for machine, c in comparisons.items()
    }).dropna()
    low, high = directions.min(axis=1), directions.max(axis=1)
    directions["verdict"] = np.select(
        [(low < 0) & (high > 0), (low == high) & (low != 0)],
        ["conflict", "agree"],
        "inconclusive",
    )
    return directions.reset_index()
