#!/usr/bin/env python3
"""
capture_by_quarter.py - capture prices by quarter, to show seasonality.

sweep_capture.py aggregates to the year. This runs the same calculation but
stops at the quarter, so the seasonal pattern is visible: what each technology
earns in winter against summer, and how far that sits from the quarterly average
price.

The runs are a single representative period of 8,760 chronological hours
starting at 1 January, so quarters map directly onto hour ranges for a non-leap
year:

    Q1  hours     1 - 2160   (90 days)
    Q2  hours  2161 - 4344   (91 days)
    Q3  hours  4345 - 6552   (92 days)
    Q4  hours  6553 - 8760   (92 days)

OUTPUT  <run>/analysis/capture_by_quarter.csv
            year, variant, tech, quarter, gen_twh, capture_eur_mwh,
            quarter_avg_price, value_factor, share_of_annual_gen
        <run>/analysis/capture_by_quarter_wide.csv   chart-ready pivot

    python capture_by_quarter.py
    python capture_by_quarter.py --results "<path>/tulipa_output_dispatch_2030_Ricardo"
"""
from __future__ import annotations

import argparse
import re
from pathlib import Path

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parent.parent
DEFAULT_RESULTS = REPO / "tulipa_output" / "tulipa_output_dispatch_2030_Ricardo"
OUT = DEFAULT_RESULTS / "analysis"
NODE = "NL00"
HOURS = 8760

RUN_YEAR = re.compile(r"^tulipa_output_.*_(\d{4})(?:_|$)")

# quarter boundaries as hour-of-year, non-leap
Q_BOUNDS = [(1, 2160, "Q1"), (2161, 4344, "Q2"), (4345, 6552, "Q3"), (6553, 8760, "Q4")]


def tech_of(asset: str) -> str | None:
    if "Wind_Offshore" in asset:
        return "wind_offshore"
    if "Wind_Onshore" in asset:
        return "wind_onshore"
    if "Solar_Photovoltaic" in asset:
        return "solar_pv_utility"
    if "Solar_Rooftop" in asset:
        return "solar_rooftop"
    return None


def quarter_of(hour: np.ndarray) -> np.ndarray:
    q = np.empty(len(hour), dtype=object)
    for lo, hi, name in Q_BOUNDS:
        q[(hour >= lo) & (hour <= hi)] = name
    return q


def read_filtered(path: Path, cols: list[str], mask) -> pd.DataFrame:
    try:
        df = pd.read_csv(path, usecols=cols, engine="pyarrow")
        return df[mask(df)]
    except Exception:
        parts = [c[mask(c)] for c in pd.read_csv(path, usecols=cols, chunksize=2_000_000)]
        return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=cols)


def process(run_dir: Path, year: int, variant: str) -> list[dict]:
    price = read_filtered(
        run_dir / "cons_balance_consumer.csv",
        ["asset", "time_block_start", "time_block_end", "dual_balance_consumer"],
        lambda d: d.asset.astype(str).str.startswith(f"{NODE}_E_Demand"))
    if price.empty:
        print(f"   skip {run_dir.name}: no NL price")
        return []
    if not (price.time_block_end == price.time_block_start).all():
        raise SystemExit(f"{run_dir.name}: multi-hour blocks — weighting required")
    p = price.set_index("time_block_start")["dual_balance_consumer"].sort_index()

    gen = read_filtered(
        run_dir / "var_flow.csv",
        ["from_asset", "to_asset", "time_block_start", "time_block_end", "solution"],
        lambda d: d.from_asset.astype(str).str.startswith(NODE)
        & d.from_asset.astype(str).str.contains("Wind|Solar", regex=True))
    if gen.empty:
        print(f"   skip {run_dir.name}: no NL VRE flows")
        return []
    gen = (gen.groupby(["from_asset", "time_block_start"])["solution"].sum()
              .rename("gen").reset_index()
              .rename(columns={"from_asset": "asset", "time_block_start": "hour"}))
    gen["tech"] = gen["asset"].map(tech_of)
    gen = gen[gen["tech"].notna()].copy()
    gen["price"] = gen["hour"].map(p)
    gen["quarter"] = quarter_of(gen["hour"].to_numpy())

    # quarterly time-average price, for the value factor
    ph = p.reset_index()
    ph.columns = ["hour", "price"]
    ph["quarter"] = quarter_of(ph["hour"].to_numpy())
    qavg = ph.groupby("quarter")["price"].mean()

    rows = []
    annual = gen.groupby("tech")["gen"].sum()
    for (tech, q), g in gen.groupby(["tech", "quarter"]):
        tot = float(g["gen"].sum())
        if tot <= 0:
            continue
        cap = float((g["gen"] * g["price"]).sum() / tot)
        rows.append({
            "year": year, "variant": variant, "tech": tech, "quarter": q,
            "gen_twh": round(tot / 1e6, 4),
            "capture_eur_mwh": round(cap, 2),
            "quarter_avg_price": round(float(qavg[q]), 2),
            "value_factor": round(cap / float(qavg[q]), 4) if qavg[q] else np.nan,
            "share_of_annual_gen": round(tot / float(annual[tech]) * 100, 1),
        })
    print(f"   {run_dir.name:<10} " + "  ".join(
        f"{r['tech'][:8]}/{r['quarter']}={r['capture_eur_mwh']:.0f}"
        for r in rows if r["tech"] == "wind_offshore"))
    return rows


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
                    help="Directory for capture-price reports")
    a = ap.parse_args()

    run_dir = Path(a.results)
    if not run_dir.is_dir():
        raise SystemExit(f"results directory not found: {run_dir}")
    missing = [name for name in ("cons_balance_consumer.csv", "var_flow.csv")
               if not (run_dir / name).is_file()]
    if missing:
        raise SystemExit(f"results directory is missing required file(s): {', '.join(missing)}")

    year = run_year(run_dir)
    variant = "central"
    try:
        rows = process(run_dir, year, variant)
    except Exception as exc:
        raise SystemExit(f"FAIL {run_dir.name}: {type(exc).__name__}: {exc}") from exc

    if not rows:
        raise SystemExit(f"no NL wind or solar generation found in {run_dir.name}")
    outdir = Path(a.outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    df = pd.DataFrame(rows).sort_values(["year", "variant", "tech", "quarter"])
    df.to_csv(outdir / "capture_by_quarter.csv", index=False)
    (df[df.variant == "central"]
       .pivot_table(index=["tech", "quarter"], columns="year", values="capture_eur_mwh")
       .to_csv(outdir / "capture_by_quarter_wide.csv"))

    print("\n=== capture price by quarter, central (\u20ac/MWh) ===")
    print(df[df.variant == "central"]
          .pivot_table(index=["tech", "quarter"], columns="year",
                       values="capture_eur_mwh").round(1).to_string())
    print("\n=== share of annual generation by quarter (%) ===")
    print(df[df.variant == "central"]
          .pivot_table(index=["tech", "quarter"], columns="year",
                       values="share_of_annual_gen").round(1).to_string())
    print(f"\nwrote {outdir/'capture_by_quarter.csv'} ({len(df)} rows)")


if __name__ == "__main__":
    main()
