"""NL-only-adaptation variant of the RES value sweep — input generator.

Design (user decision 2026-07-21): "all else equal, what happens in NL" —
  1. ONLY Dutch assets are investable (NL00_Gas_CCGT_new / NL00_Gas_OCGT_new /
     NL00_Nuclear). Every other zone is FROZEN to its TYNDP trajectory: fleet
     as given, dispatch freedom only, no endogenous additions.
  2. Turkey (TR* assets, their flows and profiles) is REMOVED from the model
     entirely — as a quasi-island with a large structural supply gap it would
     otherwise convert to a huge constant ENS block in every run.
  3. Everything else byte-identical to the main sweep inputs (same NL VRE
     ladder, same costs, same VOLL).

KNOWN EXPECTATION (documented, not a bug): zones whose TYNDP fleet is short of
their own peak (DE 2040 ~21.6 GW, FI ~11-13 GW OCGT in the main sweep) now meet
those hours with DSR and possibly ENS — symmetric across levels, so it offsets
in the value-curve slopes; absolute totals sit higher than the main sweep.

Sources:  base folders + scenarios/y*  (main sweep inputs, already verified)
Targets:  scenarios_nlonly/<id>/  for id in y{Y}_l{LLL} and y{Y}_l100_base
Run:      ~/.tulipa_pipeline_venv/bin/python make_nlonly_scenarios.py
Deterministic; writes scenarios_nlonly/manifest.csv with hashes and counts.
"""
from __future__ import annotations
import hashlib
import os
import shutil
import sys
from pathlib import Path

import pandas as pd

REPO = Path(__file__).resolve().parent
# Optional relocation (defaults = the original layout): SWEEP_BASE_ROOT holds the base builds,
# SWEEP_SCEN_DIR the level folders of make_res_sweep_scenarios.py, SWEEP_NLONLY_DIR the output.
BASE_ROOT = Path(os.environ.get("SWEEP_BASE_ROOT", REPO))
SCEN_ROOT = Path(os.environ.get("SWEEP_SCEN_DIR", REPO / "scenarios"))
OUTROOT = Path(os.environ.get("SWEEP_NLONLY_DIR", REPO / "scenarios_nlonly"))
BASE_FOLDER = {2030: "tulipa_input_north_sea_2026_2030",
               2035: "tulipa_input_north_sea_2026_2035",
               2040: "tulipa_input_north_sea_2026",
               2050: "tulipa_input_north_sea_2026_2050"}
# 2030 is the sweep's REFERENCE year (cap_2030 anchors every level), so it gets a base
# folder only — a level sweep over it would be degenerate (every level = cap_2030).
SWEEP_YEARS = (2035, 2040, 2050)
LEVELS = ["000", "025", "050", "075", "125"]
DROP_PREFIX = "TR"          # Turkey
KEEP_INVESTABLE_PREFIX = "NL00_"

ASSET_FILES = ["asset.csv", "asset-both.csv", "asset-commission.csv",
               "asset-milestone.csv", "assets-profiles.csv"]
FLOW_FILES = ["flow.csv", "flow-both.csv", "flow-commission.csv",
              "flow-milestone.csv"]
COPY_FILES = ["rep-periods-data.csv", "rep-periods-mapping.csv",
              "timeframe-data.csv"]


def sha16(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


def transform(src: Path, dst: Path) -> dict:
    dst.mkdir(parents=True, exist_ok=True)
    stats = {"tr_asset_rows": 0, "tr_flow_rows": 0, "tr_profile_rows": 0,
             "investable_before": 0, "investable_after": 0}

    for f in ASSET_FILES:
        df = pd.read_csv(src / f)
        n0 = len(df)
        df = df[~df["asset"].astype(str).str.startswith(DROP_PREFIX)]
        stats["tr_asset_rows"] += n0 - len(df)
        if f == "asset-milestone.csv":
            inv = df["investable"].astype(str).str.lower() == "true"
            stats["investable_before"] = int(inv.sum())
            names = df["asset"].astype(str)
            # NL gas only — NO nuclear investment anywhere (user decision 2026-07-21)
            keep = (inv & names.str.startswith(KEEP_INVESTABLE_PREFIX)
                    & ~names.str.endswith("_Nuclear"))
            df["investable"] = df["investable"].astype(object)
            df.loc[inv & ~keep, "investable"] = "false"
            stats["investable_after"] = int(
                (df["investable"].astype(str).str.lower() == "true").sum())
        if f == "asset-commission.csv":
            for c in ("investment_limit", "investment_max_limit"):   # 0.22 / 0.23 schema
                if c in df.columns:
                    df[c] = pd.NA   # no caps needed: gas is uncapped
        df.to_csv(dst / f, index=False)

    for f in FLOW_FILES:
        df = pd.read_csv(src / f)
        n0 = len(df)
        df = df[~(df["from_asset"].astype(str).str.startswith(DROP_PREFIX)
                  | df["to_asset"].astype(str).str.startswith(DROP_PREFIX))]
        stats["tr_flow_rows"] += n0 - len(df)
        df.to_csv(dst / f, index=False)

    # profiles: chunked filter of the ~166MB file
    outp = dst / "profiles-rep-periods.csv"
    first = True
    for ch in pd.read_csv(src / "profiles-rep-periods.csv", chunksize=4_000_000):
        n0 = len(ch)
        ch = ch[~ch["profile_name"].astype(str).str.startswith(DROP_PREFIX)]
        stats["tr_profile_rows"] += n0 - len(ch)
        ch.to_csv(outp, index=False, mode="w" if first else "a", header=first)
        first = False

    for f in COPY_FILES:
        shutil.copy2(src / f, dst / f)

    prov = (src / "provenance.txt").read_text()
    prov += ("variant: NL-ONLY ADAPTATION, GAS-ONLY (2026-07-21) — investable "
             "restricted to NL00_{Gas_CCGT_new,Gas_OCGT_new}; nuclear investment "
             "disabled EVERYWHERE; all other zones frozen to "
             "TYNDP fleet; Turkey (TR*) removed entirely "
             f"({stats['tr_asset_rows']} asset rows, {stats['tr_flow_rows']} flow "
             f"rows, {stats['tr_profile_rows']} profile rows dropped). "
             "Expect symmetric DSR/ENS in short zones (DE 2040, FI).\n")
    (dst / "provenance.txt").write_text(prov)
    return stats


def main():
    # optional year filter: `python make_nlonly_scenarios.py 2050` rebuilds only that year's
    # folders (used after a targeted base fix, so the other years are not needlessly rewritten).
    only = {int(a) for a in sys.argv[1:] if a.isdigit()} or None
    OUTROOT.mkdir(exist_ok=True)
    rows = []
    jobs = []
    for year, bf in BASE_FOLDER.items():
        if only and year not in only:
            continue
        jobs.append((f"y{year}_l100_base", BASE_ROOT / bf))
        if year not in SWEEP_YEARS:
            continue
        for lvl in LEVELS:
            sid = f"y{year}_l{lvl}"
            jobs.append((sid, SCEN_ROOT / sid))
    for sid, src in jobs:
        if not src.exists():
            raise SystemExit(f"missing source folder: {src}")
        dst = OUTROOT / sid
        print(f"== {sid}  <-  {src.name}")
        st = transform(src, dst)
        if st["investable_after"] != 2:
            raise SystemExit(f"{sid}: expected exactly 2 investable NL gas assets, "
                             f"got {st['investable_after']} — STOP")
        rows.append(dict(scenario_id=sid, source=src.name,
                         asset_hash=sha16(dst / "asset.csv"),
                         milestone_hash=sha16(dst / "asset-milestone.csv"),
                         **st))
    pd.DataFrame(rows).to_csv(OUTROOT / "manifest.csv", index=False)
    print(f"\nwrote {len(rows)} folders + manifest.csv under {OUTROOT}")


if __name__ == "__main__":
    main()
