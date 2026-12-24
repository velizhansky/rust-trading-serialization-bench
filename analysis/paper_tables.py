#!/usr/bin/env python3
"""
Writes the result tables of the paper and its supplement.

Usage:
    python analysis/paper_tables.py --output <directory>

Reads the raw runs in results/ and the output of analyze.py for the three
servers, so analyze.py must have been run first. Every file contains only the
tabular environment; captions and labels are in the paper. Tables of the paper
go to <directory>/results/, those of the supplement to <directory>/supplementary/.
"""

import argparse
from pathlib import Path

import pandas as pd

from lib.scoring import PROFILES, PROTOCOL_ORDER, SCENARIO_ORDER
from lib.significance import ALPHA
from lib.tables import PROTOCOL_DISPLAY

ROOT = Path(__file__).resolve().parent.parent

# Server name in the output of analyze.py -> its directory in results/
SERVERS = {"Xeon": "xeon", "EPYC": "amd", "Graviton": "arm"}

PROTOCOLS = {p: PROTOCOL_DISPLAY[p] for p in PROTOCOL_ORDER}
SCENARIOS = {s: f"S{i}" for i, s in enumerate(SCENARIO_ORDER, start=1)}
PROFILE_TITLES = {p: p.replace("_", "-").capitalize() for p in PROFILES}
PROTOCOL_LETTERS = {
    "json": "J", "bincode": "B", "rkyv": "R", "protobuf": "P", "flatbuffers": "F", "sbe": "S",
}
MESSAGE_TYPES = {
    "tick": "Tick", "order": "Order", "book_small": "5 levels",
    "book_medium": "20 levels", "book_large": "100 levels", "all": "All",
}
NETWORK_VARIANTS = {"raw": "Control", **PROTOCOLS}
LOAD_CORES = 7

# Metrics in the output of analyze.py
DECODE_MEAN = "decode_mean_ns"
P50, P99, P999 = "rt_p50_ns", "rt_p99_ns", "rt_p999_ns"

# Marks a difference that is not significant.
NOT_SIGNIFICANT = r"$^\circ$"


# --- Formatting --------------------------------------------------------------

def us(nanoseconds: float) -> str:
    """Microseconds with three significant digits."""
    value = nanoseconds / 1000
    digits = 3 if value < 1 else 2 if value < 10 else 1 if value < 100 else 0
    return f"{value:.{digits}f}"


def millions(value: float) -> str:
    digits = 3 if value < 1e6 else 2 if value < 1e7 else 1
    return f"{value / 1e6:.{digits}f}"


def ratio(value: float) -> str:
    return f"{value:.2f}" if value < 9.995 else f"{value:.1f}"


def count(value: float) -> str:
    return f"{value:,.0f}".replace(",", "{,}")


def bold(text: str) -> str:
    return f"\\textbf{{{text}}}"


def row(*cells: str) -> str:
    return " & ".join(cells) + r" \\"


def tabular(columns: str, head: list[str], blocks: list[tuple[str, list[str]]]) -> str:
    """A table of blocks separated by rules, each under its title unless that is empty."""
    body = []
    for title, rows in blocks:
        if body:
            body.append(r"\midrule")
        if title:
            body.append(f"\\multicolumn{{{len(columns)}}}{{l}}{{\\emph{{{title}}}}} \\\\")
        body += rows
    return "\n".join([
        f"\\begin{{tabular}}{{{columns}}}", r"\toprule", *head, r"\midrule",
        *body, r"\bottomrule", r"\end{tabular}", "",
    ])


def header(*names: str) -> str:
    return row(*map(bold, names))


# --- Tables ------------------------------------------------------------------

class PaperTables:
    def __init__(self, results: Path, analysis: Path):
        self.analysis = analysis
        self.medians = {
            server: pd.read_csv(results / directory / "full" / "all_runs.csv")
            .groupby(["protocol", "scenario"]).median(numeric_only=True)
            for server, directory in SERVERS.items()
        }
        self.aggregated = self._read("aggregated_metrics")
        self.message_types = self._read("message_types")
        self.partial = self._read("partial_access")
        self.load = self._read("memory_load")
        self.variants = self._read("ranking_variants")
        self.network = pd.read_csv(analysis / "Xeon" / "network.csv")

    def _read(self, name: str) -> dict[str, pd.DataFrame]:
        return {s: pd.read_csv(self.analysis / s / f"{name}.csv") for s in SERVERS}

    def p99_by_server(self) -> str:
        blocks = []
        for server, medians in self.medians.items():
            p99 = medians.rt_p99_ns.unstack()
            rows = []
            for protocol, name in PROTOCOLS.items():
                cells = [
                    bold(us(p99.loc[protocol, s])) if p99.loc[protocol, s] == p99[s].min()
                    else us(p99.loc[protocol, s])
                    for s in SCENARIOS
                ]
                rows.append(row(name, *cells))
            blocks.append((server, rows))
        return tabular("l" + "r" * 7, [header("Protocol", *SCENARIOS.values())], blocks)

    def _ratios(self, data: dict[str, pd.DataFrame], scenario: str, metric: str) -> dict:
        """Ratio to the baseline by protocol: one cell for each server."""
        cells = {p: [] for p in PROTOCOLS}
        for table in data.values():
            part = table[(table.scenario == scenario) & (table.metric == metric)]
            part = part.set_index("protocol")
            for protocol in PROTOCOLS:
                mark = "" if part.significant[protocol] else NOT_SIGNIFICANT
                cells[protocol].append(f"{part.ratio[protocol]:.2f}{mark}")
        return cells

    def _ratio_rows(self, groups: list[dict]) -> list[str]:
        return [row(name, *(c for g in groups for c in g[p])) for p, name in PROTOCOLS.items()]

    def conditions(self) -> str:
        groups = [
            self._ratios(self.partial, "book_large", DECODE_MEAN),
            self._ratios(self.load, "book_large", P99),
            self._ratios(self.load, "book_large", P999),
            self._ratios(self.load, "tick", P999),
        ]
        head = [
            r"& \multicolumn{3}{c}{\textbf{One Price, S5}} & \multicolumn{9}{c}{\textbf{Memory Load}} \\",
            r"\cmidrule(lr){2-4} \cmidrule(lr){5-13}",
            r"& \multicolumn{3}{c}{\textbf{Mean Decode Time}} & \multicolumn{3}{c}{\textbf{p99, S5}}"
            r" & \multicolumn{3}{c}{\textbf{p99.9, S5}} & \multicolumn{3}{c}{\textbf{p99.9, S1}} \\",
            r"\cmidrule(lr){2-4} \cmidrule(lr){5-7} \cmidrule(lr){8-10} \cmidrule(lr){11-13}",
            row(bold("Protocol"), *["Xeon", "EPYC", "Grav."] * 4),
        ]
        return tabular("l" + "r" * 12, head, [("", self._ratio_rows(groups))])

    def partial_access(self) -> str:
        blocks = [
            (SCENARIOS[s], self._ratio_rows([self._ratios(self.partial, s, DECODE_MEAN)]))
            for s in ("book_small", "book_medium", "book_large")
        ]
        return tabular("lrrr", [header("Protocol", *SERVERS)], blocks)

    def memory_load(self) -> str:
        metrics = {P50: "p50", P99: "p99", P999: "p99.9"}
        head = [
            "& " + " & ".join(f"\\multicolumn{{3}}{{c}}{{{bold(m)}}}" for m in metrics.values()) + r" \\",
            r"\cmidrule(lr){2-4} \cmidrule(lr){5-7} \cmidrule(lr){8-10}",
            row(bold("Protocol"), *["Xeon", "EPYC", "Grav."] * 3),
        ]
        blocks = [
            (SCENARIOS[s], self._ratio_rows([self._ratios(self.load, s, m) for m in metrics]))
            for s in ("tick", "book_large", "mixed")
        ]
        return tabular("l" + "r" * 9, head, blocks)

    def _network_rows(self, scenario: str, rate: int, load_cores: int) -> list[str]:
        n = self.network
        part = n[(n.scenario == scenario) & (n.rate == rate) & (n.load_cores == load_cores)]
        part = part.set_index("protocol")
        rows = []
        for protocol, name in NETWORK_VARIANTS.items():
            r = part.loc[protocol]
            cells = [name, count(r.payload_bytes)]
            for q in ("p50", "p99"):
                cells += [f"{r[f'{q}_ns'] / 1000:.1f}", self._added(r, q)]
            rows.append(row(*cells))
        return rows

    @staticmethod
    def _added(r: pd.Series, q: str) -> str:
        """Difference from the control in microseconds."""
        if r.name == "raw":
            return "--"
        added = r[f"{q}_added_ns"] / 1000
        sign = "+" if added >= 0 else "$-$"
        text = "0.0" if abs(added) < 0.05 else f"{sign}{abs(added):.1f}"
        return text + ("" if r[f"{q}_added_p_holm"] < ALPHA else NOT_SIGNIFICANT)

    def network_main(self) -> str:
        blocks = [(SCENARIOS[s], self._network_rows(s, 5000, 0)) for s in ("tick", "book_large")]
        return tabular("lrrrrr", [NETWORK_HEADER], blocks)

    def network_all(self) -> str:
        conditions = [(s, rate, 0) for s in ("tick", "book_large") for rate in (1000, 5000, 20000)]
        conditions.append(("book_large", 5000, LOAD_CORES))
        blocks = [
            (
                f"{SCENARIOS[s]}, {count(rate)} messages/s" + (", memory load" if load else ""),
                self._network_rows(s, rate, load),
            )
            for s, rate, load in conditions
        ]
        return tabular("lrrrrr", [NETWORK_HEADER], blocks)

    def _winner(self, server: str, variant: str, profile: str, scenario: str):
        v = self.variants[server]
        return v[(v.variant == variant) & (v.profile == profile) & (v.scenario == scenario)].winner.iloc[0]

    def best_protocol(self) -> str:
        blocks = [
            (title, [
                row(server, *(PROTOCOLS[self._winner(server, "Weighted sum", profile, s)] for s in SCENARIOS))
                for server in SERVERS
            ])
            for profile, title in PROFILE_TITLES.items()
        ]
        return tabular("l" * 8, [header("Server", *SCENARIOS.values())], blocks)

    def ranking_variants(self) -> str:
        def letters(winner) -> str:
            if not isinstance(winner, str):  # the method is not defined here
                return "--"
            return "=".join(PROTOCOL_LETTERS[p] for p in winner.split("="))

        blocks = [
            (title, [
                row(variant, *(
                    " / ".join(letters(self._winner(server, variant, profile, s)) for server in SERVERS)
                    for s in SCENARIOS
                ))
                for variant in self.variants["Xeon"].variant.unique()
            ])
            for profile, title in PROFILE_TITLES.items()
        ]
        return tabular("l" * 8, [header("Method", *SCENARIOS.values())], blocks)

    def scenario(self, scenario: str) -> str:
        def interval(values: pd.Series, median: str, prefix: str, fmt) -> str:
            low, high = values[f"{prefix}_ci_low"], values[f"{prefix}_ci_high"]
            return f"{fmt(values[median])} [{fmt(low)}, {fmt(high)}]"

        blocks = []
        for server in SERVERS:
            aggregated = self.aggregated[server].set_index(["protocol", "scenario"])
            rows = []
            for protocol, name in PROTOCOLS.items():
                a = aggregated.loc[(protocol, scenario)]
                m = self.medians[server].loc[(protocol, scenario)]
                rows.append(row(
                    name, us(m.encode_p50_ns), us(m.decode_p50_ns), us(m.rt_p50_ns),
                    interval(a, "tlp_median_ns", "tlp", us), us(m.rt_p999_ns), us(m.rt_p9999_ns),
                    interval(a, "tar_median", "tar", ratio), f"{a.lsc_median:.3f}",
                    count(a.se_median), interval(a, "tp_median", "tp", millions),
                ))
            blocks.append((server, rows))
        head = header(
            "Protocol", "Encode", "Decode", "p50", "p99", "p99.9", "p99.99", "TAR", "LSC", "Size", "TP",
        )
        return tabular("l" + "r" * 10, [head], blocks)

    def by_message_type(self) -> str:
        blocks = []
        for server, table in self.message_types.items():
            mixed = table[table.scenario == "mixed"].set_index(["protocol", "message_type"])
            blocks.append((server, [
                row(name, *(
                    f"{us(mixed.p99_ns[p, t])} ({ratio(mixed.tar[p, t])})" for t in MESSAGE_TYPES
                ))
                for p, name in PROTOCOLS.items()
            ]))
        return tabular("l" + "r" * 6, [header("Protocol", *MESSAGE_TYPES.values())], blocks)

    def all(self) -> dict[str, str]:
        return {
            "results/p99_by_server": self.p99_by_server(),
            "results/conditions": self.conditions(),
            "results/network": self.network_main(),
            "results/best_protocol": self.best_protocol(),
            **{f"supplementary/results_{s}": self.scenario(s) for s in SCENARIOS},
            "supplementary/message_types": self.by_message_type(),
            "supplementary/partial_access": self.partial_access(),
            "supplementary/memory_load": self.memory_load(),
            "supplementary/network": self.network_all(),
            "supplementary/ranking_variants": self.ranking_variants(),
        }


NETWORK_HEADER = header("Variant", "Bytes", "p50", r"$\Delta$", "p99", r"$\Delta$")


def main():
    parser = argparse.ArgumentParser(description="Write the result tables of the paper")
    parser.add_argument("--output", required=True, type=Path, help="Output directory")
    parser.add_argument("--results", type=Path, default=ROOT / "results")
    parser.add_argument(
        "--analysis", type=Path, default=ROOT / "analysis" / "output", help="Output of analyze.py"
    )
    args = parser.parse_args()

    tables = PaperTables(args.results, args.analysis).all()
    for name, text in tables.items():
        path = args.output / f"{name}.tex"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    print(f"{len(tables)} tables written to {args.output}")


if __name__ == "__main__":
    main()
