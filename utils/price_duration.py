#!/usr/bin/env python3
"""
price_duration.py - price duration curves for one Tulipa run.

The hourly NL price is not in any of the summary CSVs, only its mean, standard
deviation and a couple of percentiles. This pulls the full 8,760-hour series out
of one solver output, sorts it, and writes a duration curve plus the summary numbers
the slide text needs.

    <REPO>/tulipa_output/<run>/
        cons_balance_consumer.csv     dual on NL00_E_Demand_<year>

OUTPUT  <run>/analysis/price_duration.csv       percentile grid, one row per point
        <run>/analysis/price_summary.csv        stats per scenario, for the text
        <run>/analysis/price_duration_wide.csv  chart-ready pivot
        <run>/analysis/price_hourly.csv         all 8,760 hours (with --dump-hourly)

Note on what is sampled. Every statistic in price_summary.csv is computed on the
full 8,760-hour series before any sampling, so those figures are exact. Only the
duration curve is sampled, down to 111 points, because a chart does not need
8,760 categories. Pass --dump-hourly to write the untouched hourly series as
well, which is what you want for checking a number or doing anything further
with it.

The duration curve is emitted on a 1% grid (101 points) plus extra detail in the
top and bottom 1%, where the interesting behaviour is: scarcity at one end,
surplus at the other. A 1% step alone would hide both.

    python price_duration.py
    python price_duration.py --results "<path>/tulipa_output_dispatch_2030_Ricardo"
"""
from __future__ import annotations

import argparse
import re
from pathlib import Path

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parent.parent
DEFAULT_RESULTS = REPO / "tulipa_output" / "tulipa_output_dispatch_2040_Ricardo"
OUT = DEFAULT_RESULTS / "analysis"
NODE = "NL00"
HOURS = 8760

RUN_YEAR = re.compile(r"^tulipa_output_.*_(\d{4})(?:_|$)")

# 1% grid, with the tails resolved finely — scarcity and surplus both live there
FINE = [0.0, 0.05, 0.1, 0.25, 0.5, 0.75]
GRID = sorted(set(FINE + [round(x, 2) for x in np.arange(1, 100, 1)]
                  + [100 - f for f in FINE] + [100.0]))


def hourly_price(run_dir: Path, year: int) -> np.ndarray | None:
    f = run_dir / "cons_balance_consumer.csv"
    if not f.exists():
        return None
    cols = ["asset", "time_block_start", "time_block_end", "dual_balance_consumer"]
    try:
        d = pd.read_csv(f, usecols=cols, engine="pyarrow")
    except Exception:
        parts = []
        for ch in pd.read_csv(f, usecols=cols, chunksize=2_000_000):
            parts.append(ch[ch.asset.astype(str).str.startswith(f"{NODE}_E_Demand")])
        d = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=cols)
    d = d[d.asset.astype(str).str.startswith(f"{NODE}_E_Demand")]
    if d.empty:
        return None
    if not (d.time_block_end == d.time_block_start).all():
        raise SystemExit(f"{run_dir.name}: multi-hour time blocks — duration curve "
                         "would need timestep weights, stopping")
    s = d.set_index("time_block_start")["dual_balance_consumer"].sort_index()
    if len(s) != HOURS:
        print(f"   ! {run_dir.name}: {len(s)} hours, expected {HOURS}")
    return s.to_numpy(dtype=float)


def run_year(run_dir: Path) -> int:
    match = RUN_YEAR.match(run_dir.name)
    if not match:
        raise SystemExit(
            "cannot derive a four-digit year from the results directory name: "
            f"{run_dir.name}"
        )
    return int(match.group(1))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--results", default=str(DEFAULT_RESULTS),
                    help="Tulipa solver output directory")
    ap.add_argument("--outdir", default=str(OUT),
                    help="Directory for price reports")
    ap.add_argument("--dump-hourly", action="store_true",
                    help="also write every hour, unsorted, in chronological order")
    a = ap.parse_args()

    root = Path(a.results)
    if not root.is_dir():
        raise SystemExit(f"results directory not found: {root}")
    if not (root / "cons_balance_consumer.csv").is_file():
        raise SystemExit(f"results directory is missing required file: cons_balance_consumer.csv")

    rows, stats, hourly = [], [], []
    year = run_year(root)
    variant = "central"
    p = hourly_price(root, year)
    if p is None:
        raise SystemExit(f"no NL price found in {root.name}")

    if a.dump_hourly:
        hourly.append(pd.DataFrame({
            "scenario": root.name, "year": year, "variant": variant,
            "hour": np.arange(1, len(p) + 1),
            "price_eur_mwh": np.round(p, 4),
            "rank_dearest": (-p).argsort().argsort() + 1,
        }))

    srt = np.sort(p)[::-1]                    # descending: hour 1 = dearest
    n = len(srt)
    for g in GRID:
        i = min(int(round(g / 100 * (n - 1))), n - 1)
        rows.append({"scenario": root.name, "year": year, "variant": variant,
                     "pct_of_hours": g, "price_eur_mwh": round(float(srt[i]), 2)})

    stats.append({
        "scenario": root.name, "year": year, "variant": variant, "hours": n,
        "mean": round(float(p.mean()), 2),
        "median": round(float(np.median(p)), 2),
        "max": round(float(p.max()), 2),
        "p1": round(float(np.percentile(p, 99)), 2),      # dearest 1%
        "p5": round(float(np.percentile(p, 95)), 2),
        "p25": round(float(np.percentile(p, 75)), 2),
        "p75": round(float(np.percentile(p, 25)), 2),
        "p95": round(float(np.percentile(p, 5)), 2),
        "min": round(float(p.min()), 2),
        "hours_above_200": int((p > 200).sum()),
        "hours_above_100": int((p > 100).sum()),
        "hours_below_20": int((p < 20).sum()),
        "hours_at_or_below_0": int((p <= 0).sum()),
        "share_of_cost_in_top_5pct": round(float(
            np.sort(p)[::-1][:max(int(0.05 * n), 1)].sum() / p.sum() * 100), 1),
    })
    print(f"   {root.name:<36} mean {p.mean():7.2f} | max {p.max():9.2f} | "
          f">100 EUR: {int((p > 100).sum()):>4} h | <=0: {int((p <= 0).sum()):>3} h")

    if not rows:
        raise SystemExit("nothing extracted")

    outdir = Path(a.outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    dur = pd.DataFrame(rows)
    st = pd.DataFrame(stats).sort_values(["year", "variant"])
    dur.to_csv(outdir / "price_duration.csv", index=False)
    st.to_csv(outdir / "price_summary.csv", index=False)
    (dur.pivot_table(index="pct_of_hours", columns="scenario", values="price_eur_mwh")
        .to_csv(outdir / "price_duration_wide.csv"))
    if hourly:
        hh = pd.concat(hourly, ignore_index=True)
        hh.to_csv(outdir / "price_hourly.csv", index=False)
        print(f"\nwrote {outdir/'price_hourly.csv'} — {len(hh):,} rows "
              f"({hh.scenario.nunique()} scenarios x 8,760 hours), unsorted, "
              "with the dearest-hour rank alongside")

    print("\n=== summary ===")
    show = ["scenario", "mean", "median", "max", "p1", "p95", "min",
            "hours_above_100", "hours_at_or_below_0", "share_of_cost_in_top_5pct"]
    print(st[show].to_string(index=False))
    print(f"\nwrote {outdir/'price_duration.csv'} ({len(dur)} rows), "
          f"{outdir/'price_summary.csv'}")


if __name__ == "__main__":
    main()
