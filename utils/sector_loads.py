#!/usr/bin/env python3
"""
sector_loads.py - what actually draws electricity off the Dutch node.

nl_metrics reports `nl_intra_draw_twh`, which lumps electrolysers, battery
charging, heat pumps and demand response into one number. That is enough to
close the energy balance but not to compare against TYNDP, which reports
electrolyser load separately. This splits it.

For one Tulipa solver output, it reports, in TWh/yr:
  - electrolyser electricity consumption      <- the number to compare with TYNDP
  - hydrogen produced by those electrolysers  <- lets the implied efficiency be checked
  - battery / storage charging
  - heat pump and boiler electricity
  - demand-side response
  - anything else drawing off the node, so the total reconciles

The implied efficiency (H2 out / electricity in) is the direct test of whether
electrolyser capacity has been read as electrical input or hydrogen output: it
should come out at the value in the input data, not at 1.0 and not at its
reciprocal.

OUTPUT  <run>/analysis/sector_loads.csv

    python sector_loads.py
    python sector_loads.py --results "<path>/tulipa_output_dispatch_2030_Ricardo"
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

RUN_YEAR = re.compile(r"^tulipa_output_.*_(\d{4})(?:_|$)")


def bucket(asset: str) -> str:
    a = asset
    if "Electrolyser" in a:
        return "electrolyser"
    if "Battery" in a or "Hydro_Pump" in a:
        return "storage_charging"
    if "heatpump" in a.lower() or "HCH4" in a or "HH2" in a or "boiler" in a.lower():
        return "heat"
    if "Demand_Side_Response" in a:
        return "dsr"
    if "_E_Demand" in a:
        return "export"          # transport flow to a neighbouring zone
    return "other"


def read_filtered(path: Path, cols: list[str], mask) -> pd.DataFrame:
    try:
        df = pd.read_csv(path, usecols=cols, engine="pyarrow")
        return df[mask(df)]
    except Exception:
        parts = [c[mask(c)] for c in pd.read_csv(path, usecols=cols, chunksize=2_000_000)]
        return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=cols)


def process(run_dir: Path, year: int, variant: str, level: float) -> dict | None:
    f = run_dir / "var_flow.csv"
    if not f.exists():
        print(f"   skip {run_dir.name}: no var_flow.csv")
        return None
    cols = ["from_asset", "to_asset", "solution"]
    demand = f"{NODE}_E_Demand_{year}"

    # electricity leaving the NL demand node
    out = read_filtered(f, cols, lambda d: d.from_asset.astype(str) == demand)
    rec = {"scenario": run_dir.name, "year": year, "variant": variant, "level": level}
    if out.empty:
        print(f"   skip {run_dir.name}: no outflows from {demand}")
        return None
    out = out.copy()
    out["bucket"] = out["to_asset"].map(bucket)
    g = out.groupby("bucket")["solution"].sum() / 1e6
    for b in ("electrolyser", "storage_charging", "heat", "dsr", "export", "other"):
        rec[f"elec_{b}_twh"] = round(float(g.get(b, 0.0)), 3)
    rec["elec_total_out_twh"] = round(float(out["solution"].sum()) / 1e6, 3)

    # hydrogen produced by the NL electrolysers, to check the conversion
    h2 = read_filtered(f, cols,
                       lambda d: d.from_asset.astype(str).str.startswith(f"{NODE}_Electrolyser"))
    h2_out = float(h2["solution"].sum()) / 1e6 if not h2.empty else np.nan
    rec["h2_from_electrolysers_twh"] = round(h2_out, 3)
    e_in = rec["elec_electrolyser_twh"]
    rec["implied_efficiency"] = round(h2_out / e_in, 4) if e_in > 0 else np.nan

    print(f"   {run_dir.name:<16} electrolyser {e_in:7.1f} TWh_e -> {h2_out:7.1f} TWh_H2 "
          f"(eff {rec['implied_efficiency'] if e_in > 0 else float('nan'):.3f})  "
          f"| storage {rec['elec_storage_charging_twh']:6.1f}  heat {rec['elec_heat_twh']:5.1f}")
    return rec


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
                    help="Directory for sector-load reports")
    a = ap.parse_args()

    run_dir = Path(a.results)
    if not run_dir.is_dir():
        raise SystemExit(f"results directory not found: {run_dir}")
    if not (run_dir / "var_flow.csv").is_file():
        raise SystemExit("results directory is missing required file: var_flow.csv")

    year = run_year(run_dir)
    try:
        result = process(run_dir, year, variant="central", level=1.0)
    except Exception as exc:
        raise SystemExit(f"FAIL {run_dir.name}: {type(exc).__name__}: {exc}") from exc

    if result is None:
        raise SystemExit(f"no outflows found from {NODE}_E_Demand_{year} in {run_dir.name}")
    outdir = Path(a.outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    df = pd.DataFrame([result])
    df.to_csv(outdir / "sector_loads.csv", index=False)

    print("\n=== electricity drawn off the NL node, TWh/yr ===")
    show = ["scenario", "elec_electrolyser_twh", "elec_storage_charging_twh",
            "elec_heat_twh", "elec_dsr_twh", "elec_export_twh", "elec_other_twh",
            "elec_total_out_twh", "h2_from_electrolysers_twh", "implied_efficiency"]
    print(df[[c for c in show if c in df.columns]].to_string(index=False))
    print(f"\nwrote {outdir / 'sector_loads.csv'}")
    print("\nCompare elec_electrolyser_twh against the TYNDP 'Electrolyzer Load' row:")
    print("  NL National Trends: 4.3 (2030), 29.1 (2035), 71.3 (2040), 151.9 (2050) TWh")


if __name__ == "__main__":
    main()
