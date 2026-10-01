#!/usr/bin/env python3
"""
capacity_inventory.py - installed capacity by technology bucket, from inputs.

Reads asset.csv + asset-both.csv from one Tulipa input_data directory and reports
installed MW for the Netherlands and for the whole modelled system. Inputs only:
no solver results are needed, so this runs before anything else is solved.

    <REPO>/tulipa_output/<run>/input_data/{asset.csv,asset-both.csv}

INSTALLED MW = capacity x initial_units
    asset.csv 'capacity' is per-unit for investable assets and total for
    exogenous ones; multiplying by initial_units from asset-both.csv gives the
    installed fleet in both cases. This is the same convention nl_metrics uses
    for fixed costs, so the two cannot drift apart.

OUTPUT  <run>/analysis/capacity_by_bucket.csv   scope x bucket
    <run>/analysis/capacity_by_zone.csv     zone x bucket
    <run>/analysis/capacity_detail.csv      every asset

    python capacity_inventory.py
    python capacity_inventory.py --inputs "some/other/run/input_data"
"""
from __future__ import annotations

import argparse
import re
from pathlib import Path

import pandas as pd

REPO = Path(__file__).resolve().parent.parent
DEFAULT_INPUTS = REPO / "tulipa_output" / "Updated_tulipa_version_2040" /"tulipa_input_north_sea_2026_de"
OUT = REPO / "tulipa_output" / "Updated_tulipa_version_2040" /"tulipa_output_prices_north_sea_2026_de_fixed_investment" / "analysis"
NL_ZONES_PREFIX = "NL"

RUN_YEAR = re.compile(r"^tulipa_output_.*_(\d{4})(?:_|$)")

# fine category -> coarse bucket for the slide
BUCKET = {
    "wind_offshore": "Wind_offshore",
    "wind_onshore": "Wind_onshore",
    "solar_utility": "Solar",
    "solar_rooftop": "Solar",
    "other_res": "Other_res",
    "nuclear": "Nuclear",
    "biofuel": "Other_res",
    "hydro_runofriver": "Hydro",
    "gas_thermal": "Gas",
    "hydrogen_thermal": "Hydrogen",
    "other_nonres": "Other_nonres",
    "coal_thermal": "Coal",
    "oil_thermal": "Other_nonres",
    "ens_backstop": "ENS(backstop)",
    "h2_import": "Hydrogen supply (import)",
    "smr": "Steam MR",
    "synfuel": "Synfuels",
    "fuel_supply": "(fuel supply)",
    "battery": "Battery",
    "hydro_storage": "Hydro_storage",
    "dsr": "Demand flexibility",
    "electrolyser": "Electrolyser",
    "heat_pump": "Heat_pump",
    "heat_other": "Heat sector",
    "h2_storage": "Hydrogen storage",
    "demand": "(demand)",
    "other": "Other",
}


def category(asset: str) -> str:
    a = asset
    if str(a).lower().startswith("ens"):
        return "ens_backstop"          # unserved-energy backstop, not a fleet
    if "_E_Demand" in a or "_H2_Demand" in a or a.endswith("_Demand"):
        return "demand"
    if "Wind_Offshore" in a:
        return "wind_offshore"
    if "Wind_Onshore" in a:
        return "wind_onshore"
    if "Solar_Photovoltaic" in a:
        return "solar_utility"
    if "Solar_Rooftop" in a:
        return "solar_rooftop"
    if "Other_RES" in a:
        return "other_res"
    if "Lignite" in a or "Hard_coal" in a or "Coal" in a:
        return "coal_thermal"
    if "Light_oil" in a or "Heavy_oil" in a:
        return "oil_thermal"
    if "H2_Import" in a:
        return "h2_import"
    if "Steam_methane_reformer" in a or a.endswith("_SMR"):
        return "smr"
    if "_Import" in a:                 # SNG_Import and similar fuel imports
        return "fuel_supply"
    if "ELiq" in a or "Synthesis" in a or "Synfuel" in a:
        return "synfuel"
    if a.endswith("_Heat") or "Methane_Heat" in a:
        # bare fuel-supply nodes (e.g. Methane_Heat), not generation capacity
        return "fuel_supply"
    if "Nuclear" in a:
        return "nuclear"
    if "Biofuel" in a:
        return "biofuel"
    if "Electrolyser" in a:
        return "electrolyser"
    if "H2_Storage" in a:
        return "h2_storage"
    if "Hydrogen_" in a:                      # H2 CCGT / OCGT
        return "hydrogen_thermal"
    if "Gas_" in a:
        return "gas_thermal"
    if "OtherNonRES" in a:
        return "other_nonres"
    if "Battery" in a:
        return "battery"
    if "Hydro_Run_of_River" in a:
        return "hydro_runofriver"
    if "Hydro_" in a:
        return "hydro_storage"
    if "Demand_Side_Response" in a:
        return "dsr"
    if "heatpump" in a.lower():
        return "heat_pump"
    if any(k in a for k in ("HCH4", "_heat", "boiler", "shed")):
        return "heat_other"
    return "other"


def zone_of(asset: str) -> str:
    return str(asset).split("_", 1)[0]


def read_folder(d: Path) -> pd.DataFrame:
    a = pd.read_csv(d / "asset.csv", usecols=lambda c: c in
                    ("asset", "capacity", "capacity_storage_energy", "type"))
    both = pd.read_csv(d / "asset-both.csv", usecols=["asset", "initial_units"])
    units = both.groupby("asset")["initial_units"].sum()

    a["initial_units"] = a["asset"].map(units).fillna(0.0)
    a["capacity"] = pd.to_numeric(a["capacity"], errors="coerce").fillna(0.0)
    a["installed_mw"] = a["capacity"] * a["initial_units"]
    a["zone"] = a["asset"].map(zone_of)
    a["category"] = a["asset"].map(category)
    a["bucket"] = a["category"].map(BUCKET).fillna("Other")
    if "capacity_storage_energy" in a.columns:
        a["storage_mwh"] = (pd.to_numeric(a["capacity_storage_energy"],
                                          errors="coerce").fillna(0.0)
                            * a["initial_units"])
    else:
        a["storage_mwh"] = 0.0
    return a


def run_year(input_dir: Path) -> int:
    path = input_dir / "asset-both.csv"
    if not path.is_file():
        raise SystemExit(f"Cannot determine run year: missing {path}")

    years = (
        pd.to_numeric(
            pd.read_csv(path, usecols=["milestone_year"])["milestone_year"],
            errors="coerce",
        )
        .dropna()
        .astype(int)
        .unique()
    )

    if len(years) != 1:
        raise SystemExit(
            f"Expected one milestone year in {path}, found {sorted(years.tolist())}"
        )
    return int(years[0])


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--inputs", default=str(DEFAULT_INPUTS),
                    help="Tulipa run input_data directory")
    ap.add_argument("--outdir", default=str(OUT),
                    help="Directory for capacity reports")
    args = ap.parse_args()

    root = Path(args.inputs)
    if not root.is_dir():
        raise SystemExit(f"input_data directory not found: {root}")
    missing = [name for name in ("asset.csv", "asset-both.csv")
               if not (root / name).is_file()]
    if missing:
        raise SystemExit(f"input_data directory is missing required file(s): {', '.join(missing)}")

    year = run_year(root)
    variant = "central"
    print("reading 1 input_data directory\n")

    det = read_folder(root)
    det.insert(0, "variant", variant)
    det.insert(0, "year", year)
    det.insert(0, "folder", root.parent.name)
    nl = det[det.zone.str.startswith(NL_ZONES_PREFIX)]
    print(f"  {root.parent.name:<36} {len(det):>4} assets | "
          f"NL {nl.installed_mw.sum()/1000:8.1f} GW"
          f" | all zones {det.installed_mw.sum()/1000:9.1f} GW")

    # ---- scope aggregation -------------------------------------------------
    det["scope"] = det.zone.str.startswith(NL_ZONES_PREFIX).map({True: "NL", False: "RoE"})
    EXCLUDE = {"(demand)", "(fuel supply)", "(backstop)", "Heat sector",
               "Hydrogen storage", "Hydrogen supply", "Synfuels"}
    live = det[~det.bucket.isin(EXCLUDE)]        # electricity-relevant capacity
    other = det[det.bucket == "Other"]
    if other.installed_mw.sum() > 0:
        top = (other.groupby("asset").installed_mw.sum()
               .sort_values(ascending=False).head(8) / 1000).round(2)
        print("\n  NOTE — still uncategorised, check before charting (GW):")
        print("   " + top.to_string().replace("\n", "\n   "))

    nl = (live[live.scope == "NL"].groupby(["year", "variant", "bucket"])
          .installed_mw.sum().reset_index().assign(scope="NL"))
    allz = (live.groupby(["year", "variant", "bucket"])
            .installed_mw.sum().reset_index().assign(scope="ALL"))
    by_bucket = pd.concat([nl, allz], ignore_index=True)
    by_bucket["installed_gw"] = (by_bucket.installed_mw / 1000).round(2)

    by_zone = (live.groupby(["year", "variant", "zone", "bucket"])
               .installed_mw.sum().reset_index())
    by_zone["installed_gw"] = (by_zone.installed_mw / 1000).round(3)

    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    by_bucket.to_csv(outdir / "capacity_by_bucket.csv", index=False)
    by_zone.to_csv(outdir / "capacity_by_zone.csv", index=False)
    det.to_csv(outdir / "capacity_detail.csv", index=False)

    # ---- the slide table ---------------------------------------------------
    for scope in ("NL", "ALL"):
        t = (by_bucket[(by_bucket.scope == scope) & (by_bucket.variant == "central")]
             .pivot_table(index="bucket", columns="year", values="installed_gw"))
        print(f"\n=== installed capacity, {scope}, central variant (GW) ===")
        print(t.round(1).to_string())

    print(f"\nwrote {outdir/'capacity_by_bucket.csv'}, "
          f"{outdir/'capacity_by_zone.csv'}, {outdir/'capacity_detail.csv'}")


if __name__ == "__main__":
    main()
