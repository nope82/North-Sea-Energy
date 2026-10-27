#!/usr/bin/env python3
"""
filter_out_nodes.py - shrink a Tulipa input_data folder down to a node subset.

Reads every CSV in a "tulipa_input_xxx" folder (the export of run.py /
orchestrator.export()) and drops any row that references a node/asset outside
KEEP_NODES, writing the reduced set to a new output folder. The source folder
is left untouched.

Node/zone of an asset is its leading token before the first "_" (same
convention as utils/capacity_inventory.py's zone_of()), e.g.
"NL00_Gas_CCGT_new" -> "NL00", "NLh2_H_Demand_2035" -> "NLh2".

Row-keep rules, applied generically by column name (works for any table):
  - a column named 'asset'                       -> keep if its node in KEEP_NODES
  - columns 'from_asset' AND 'to_asset'           -> keep if BOTH nodes in KEEP_NODES
  - neither column present (rep-periods-data.csv, timeframe-data.csv,
    model-parameters.csv, ...)                    -> copied through unchanged
Node tokens that never match KEEP_NODES are reported at the end so genuinely
shared/global assets (e.g. an EU-wide demand node) can be added to KEEP_NODES
if they should survive the cut.

assets-profiles.csv is filtered like any other asset-keyed table; profiles
left with no remaining assets-profiles.csv reference are then pruned from
profiles-rep-periods.csv (mirrors orchestrator.export's own consistency step).

Usage:
    python filter_out_nodes.py
    python filter_out_nodes.py --output ../tulipa_input_north_sea_2026_2035_de_3node
"""
from __future__ import annotations

import argparse
from pathlib import Path

import pandas as pd

REPO = Path(__file__).resolve().parent.parent
DEFAULT_INPUT_DIR = REPO / "tulipa_input_north_sea_2026_2035_de"
KEEP_NODES = ["NL00", "BE00", "LUG1","NLh2","BEh2","LUh2","ens"]


def node_of(asset: str) -> str:
    return str(asset).split("_", 1)[0]


def _filter_frame(df: pd.DataFrame, keep_nodes: set[str]) -> tuple[pd.DataFrame, set[str]]:
    """Apply the generic asset / from_asset+to_asset keep-rule; return (kept_rows, foreign_nodes)."""
    if "asset" in df.columns:
        nodes = df["asset"].map(node_of)
        mask = nodes.isin(keep_nodes)
        foreign = set(nodes[~mask])
    elif {"from_asset", "to_asset"}.issubset(df.columns):
        from_nodes = df["from_asset"].map(node_of)
        to_nodes = df["to_asset"].map(node_of)
        mask = from_nodes.isin(keep_nodes) & to_nodes.isin(keep_nodes)
        foreign = set(from_nodes[~from_nodes.isin(keep_nodes)]) | set(to_nodes[~to_nodes.isin(keep_nodes)])
    else:
        return df, set()
    return df[mask].reset_index(drop=True), foreign


def filter_folder(input_dir: Path, output_dir: Path, keep_nodes: list[str]) -> None:
    keep = set(keep_nodes)
    output_dir.mkdir(parents=True, exist_ok=True)
    csv_paths = sorted(input_dir.glob("*.csv"))
    if not csv_paths:
        raise SystemExit(f"No CSVs found in {input_dir}")

    all_foreign: set[str] = set()
    kept_asset_names: set[str] | None = None   # populated once asset.csv is processed
    kept_profile_names: set[str] | None = None  # populated once assets-profiles.csv is processed

    for path in csv_paths:
        df = pd.read_csv(path)
        filtered, foreign = _filter_frame(df, keep)
        all_foreign |= foreign
        if path.name == "asset.csv":
            kept_asset_names = set(filtered["asset"])
        if path.name == "assets-profiles.csv" and "profile_name" in filtered.columns:
            kept_profile_names = set(filtered["profile_name"])
        filtered.to_csv(output_dir / path.name, index=False)
        print(f"  {path.name:28s} {len(df):6d} -> {len(filtered):6d} rows")

    # cascade-prune profiles no longer referenced by any surviving asset
    profiles_path = output_dir / "profiles-rep-periods.csv"
    if kept_profile_names is not None and profiles_path.exists():
        prof = pd.read_csv(profiles_path)
        before = len(prof)
        prof = prof[prof["profile_name"].isin(kept_profile_names)].reset_index(drop=True)
        prof.to_csv(profiles_path, index=False)
        print(f"  (pruned orphaned profiles) profiles-rep-periods.csv {before:6d} -> {len(prof):6d} rows")

    if kept_asset_names is not None:
        print(f"\nKept {len(kept_asset_names)} assets for nodes: {sorted(keep)}")
    if all_foreign:
        print(f"Dropped node/zone tokens seen (add to --nodes to keep them): {sorted(all_foreign)}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--input", type=Path, default=DEFAULT_INPUT_DIR,
                    help="input folder (default: tulipa_input_north_sea_2026_2035_de)")
    ap.add_argument("--output", type=Path, default=None,
                    help="destination folder (default: <input>_filtered)")
    ap.add_argument("--nodes", nargs="+", default=KEEP_NODES, help="node codes to keep")
    args = ap.parse_args()

    input_dir = args.input.resolve()
    output_dir = (args.output or input_dir.with_name(input_dir.name + "_filtered")).resolve()
    print(f"Filtering {input_dir} -> {output_dir} (keep nodes: {args.nodes})")
    filter_folder(input_dir, output_dir, args.nodes)


if __name__ == "__main__":
    main()
