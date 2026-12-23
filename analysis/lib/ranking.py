"""
Does the ranking depend on how metrics are combined, or on the exact weights?

The composite score is a weighted sum of min-max normalized metrics. This module
repeats the ranking with:

1. Other aggregation methods: TOPSIS, weighted product, weighted rank sum.
2. A changed input: one metric left out, or JSON left out. JSON is often the
   worst protocol and then sets the range that min-max normalization divides by.
3. Random weights that keep only the priority order of a profile, for example
   TLP > TAR > LSC > (SE, TP), and not its exact numbers.

A separate question is whether repeating the measurements would change the
winner. `seed_robustness` answers it with the weights and the method fixed.

Metrics form a matrix (protocols x METRIC_NAMES), weights a matrix
(samples x METRIC_NAMES). Scores are (samples x protocols), lower is better.
"""

import numpy as np
import pandas as pd
from scipy.stats import kendalltau, rankdata

from .scoring import (
    METRIC_COLUMNS,
    METRIC_LOWER_IS_BETTER,
    METRIC_NAMES,
    PROFILES,
    PROTOCOL_ORDER,
    SCENARIO_ORDER,
    ProtocolScenarioResult,
)

_LOWER = np.array([METRIC_LOWER_IS_BETTER[m] for m in METRIC_NAMES])


def linear(values: np.ndarray, weights: np.ndarray) -> np.ndarray:
    """Weighted sum of min-max normalized metrics: the composite score."""
    low, high = values.min(axis=0), values.max(axis=0)
    span = np.where(high - low < 1e-12, np.inf, high - low)
    return weights @ (np.where(_LOWER, values - low, high - values) / span).T


def topsis(values: np.ndarray, weights: np.ndarray) -> np.ndarray:
    """
    1 - closeness coefficient of TOPSIS (vector normalization): relative distance
    to the best value of every metric, compared with the distance to the worst.
    """
    norm = np.linalg.norm(values, axis=0)
    scaled = values / np.where(norm == 0, 1, norm)
    best = np.where(_LOWER, scaled.min(axis=0), scaled.max(axis=0))
    worst = np.where(_LOWER, scaled.max(axis=0), scaled.min(axis=0))
    to_best = np.sqrt(weights**2 @ ((scaled - best) ** 2).T)
    to_worst = np.sqrt(weights**2 @ ((scaled - worst) ** 2).T)
    total = to_best + to_worst
    return np.divide(to_best, total, out=np.zeros_like(total), where=total > 0)


def weighted_product(values: np.ndarray, weights: np.ndarray) -> np.ndarray:
    """
    Weighted geometric mean of the ratios to the best protocol. Needs no
    normalization range, so adding or removing a protocol cannot reorder others.
    Undefined (NaN) if a metric is zero.
    """
    if (values <= 0).any():
        return np.full((len(weights), len(values)), np.nan)
    ratios = np.where(_LOWER, values / values.min(axis=0), values.max(axis=0) / values)
    return np.exp(weights @ np.log(ratios).T)


def rank_sum(values: np.ndarray, weights: np.ndarray) -> np.ndarray:
    """Weighted mean of the per-metric ranks: ignores how large differences are."""
    return weights @ rankdata(np.where(_LOWER, values, -values), axis=0).T


METHODS = {
    "Weighted sum": linear,
    "TOPSIS": topsis,
    "Weighted product": weighted_product,
    "Rank sum": rank_sum,
}


def metric_matrices(
    results: list[ProtocolScenarioResult],
) -> dict[str, tuple[list[str], np.ndarray]]:
    """scenario -> (protocols, protocols x metrics matrix of medians)"""
    matrices = {}
    for scenario in SCENARIO_ORDER:
        rows = {r.protocol: r for r in results if r.scenario == scenario}
        protocols = [p for p in PROTOCOL_ORDER if p in rows]
        values = np.array([
            [getattr(rows[p], m.lower()).median for m in METRIC_NAMES] for p in protocols
        ])
        # No ranking where a metric is undefined, as in the composite score.
        if protocols and not np.isnan(values).any():
            matrices[scenario] = (protocols, values)
    return matrices


def best(scores: np.ndarray) -> np.ndarray:
    """Which protocols share the lowest score, for every row of weights."""
    return scores <= scores.min(axis=-1, keepdims=True) + 1e-12


def ranking_variants(results: list[ProtocolScenarioResult]) -> pd.DataFrame:
    """
    Winner of every scenario under each profile and variant of the ranking, and
    Kendall's tau between the variant's order and the composite score's order.
    """
    rows = []
    for scenario, (protocols, values) in metric_matrices(results).items():
        for profile, profile_weights in PROFILES.items():
            weights = np.array([[profile_weights[m] for m in METRIC_NAMES]])
            baseline = linear(values, weights)[0]

            variants = [(name, method, weights, protocols) for name, method in METHODS.items()]
            for i, metric in enumerate(METRIC_NAMES):
                reduced = weights.copy()
                reduced[0, i] = 0
                variants.append((f"Without {metric}", linear, reduced / reduced.sum(), protocols))
            variants.append(
                ("Without JSON", linear, weights, [p for p in protocols if p != "json"])
            )

            for name, method, variant_weights, kept in variants:
                index = [protocols.index(p) for p in kept]
                scores = method(values[index], variant_weights)[0]
                valid = not np.isnan(scores).any()
                rows.append({
                    "profile": profile,
                    "variant": name,
                    "scenario": scenario,
                    # Several names if they tie, which is natural for rank sums.
                    "winner": "=".join(np.array(kept)[best(scores)]) if valid else None,
                    "kendall_tau": kendalltau(scores, baseline[index])[0] if valid else np.nan,
                })
    return pd.DataFrame(rows)


def ordered_weights(profile: str, n_samples: int, rng: np.random.Generator) -> np.ndarray:
    """
    Weights drawn uniformly from all that keep the profile's priority order.
    Metrics with equal profile weights are in no particular order.
    """
    samples = np.sort(rng.dirichlet(np.ones(len(METRIC_NAMES)), size=n_samples))[:, ::-1]
    profile_weights = np.array([PROFILES[profile][m] for m in METRIC_NAMES])
    # Random numbers far below any weight difference break the ties.
    priority = profile_weights + 1e-6 * rng.random((n_samples, len(METRIC_NAMES)))
    weights = np.empty_like(samples)
    np.put_along_axis(weights, np.argsort(-priority, axis=1), samples, axis=1)
    return weights


def weight_robustness(
    results: list[ProtocolScenarioResult], n_samples: int = 10_000, rng_seed: int = 42
) -> pd.DataFrame:
    """
    Share of random weights under which each protocol wins, for every method and
    profile priority order. The balanced profile has no order: all weights count.
    Protocols that tie split the win equally.
    """
    rng = np.random.default_rng(rng_seed)
    rows = []
    for profile in PROFILES:
        weights = ordered_weights(profile, n_samples, rng)
        for scenario, (protocols, values) in metric_matrices(results).items():
            for name, method in METHODS.items():
                scores = method(values, weights)
                if np.isnan(scores).any():
                    continue
                winners = best(scores)
                wins = (winners / winners.sum(axis=1, keepdims=True)).sum(axis=0)
                for protocol, count in zip(protocols, wins):
                    rows.append({
                        "profile": profile,
                        "method": name,
                        "scenario": scenario,
                        "protocol": protocol,
                        "win_fraction": count / n_samples,
                    })
    return pd.DataFrame(rows)


def seed_robustness(
    df: pd.DataFrame, n_resamples: int = 10_000, rng_seed: int = 42
) -> pd.DataFrame:
    """
    How often the winner of each scenario and profile stays the same when its
    seeds are drawn again with replacement, the same draw for all protocols and
    metrics. Covers the noise of the measurements, not the choice of weights.
    Leaves out scenarios where protocols ran on different seeds: the common ones
    alone could have another winner than the ranking, which uses all runs.
    """
    rng = np.random.default_rng(rng_seed)
    weights = np.array([[p[m] for m in METRIC_NAMES] for p in PROFILES.values()])
    columns = [METRIC_COLUMNS[m] for m in METRIC_NAMES]
    rows = []
    for scenario in SCENARIO_ORDER:
        runs = df[df["scenario"] == scenario].set_index(["protocol", "seed"])[columns]
        protocols = [p for p in PROTOCOL_ORDER if p in runs.index.get_level_values(0)]
        if not protocols or runs.isna().any(axis=None):
            continue
        seeds = sorted(runs.loc[protocols[0]].index)
        if any(sorted(runs.loc[p].index) != seeds for p in protocols):
            continue
        # protocols x seeds x metrics
        values = np.array([runs.loc[p].loc[seeds].to_numpy() for p in protocols])
        winners = best(linear(np.median(values, axis=1), weights))
        kept = np.zeros(len(weights))
        for draw in rng.integers(len(seeds), size=(n_resamples, len(seeds))):
            scores = linear(np.median(values[:, draw], axis=1), weights)
            kept += (best(scores) & winners).any(axis=1)
        for i, profile in enumerate(PROFILES):
            rows.append({
                "profile": profile,
                "scenario": scenario,
                "winner": "=".join(np.array(protocols)[winners[i]]),
                "kept_fraction": kept[i] / n_resamples,
            })
    return pd.DataFrame(rows, columns=["profile", "scenario", "winner", "kept_fraction"])
