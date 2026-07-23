"""One-time dump: per-asset efficiency + emission factor per target year.

Runs the SAME code path as the build (capacity_pipeline + techno_pipeline.build_cost_table)
so the factors match what priced the model. Needed by sweep_phase4.py because Tulipa
outputs carry no emission data (CO2 is priced into SRMC; model_facts.md D1).

Greenfield NL00 gas clones (not in PEMMDB) get their stem's fleet values appended.

Run: TYNDP_DATA_2026=<data dir> ~/.tulipa_pipeline_venv/bin/python dump_emission_factors.py
Writes: emission_factors_<year>.csv  (asset, fuel, efficiency, emission_factor_kg_per_gj)
"""
from __future__ import annotations
import importlib
import os
import sys

import pandas as pd

YEARS = (2035, 2040, 2050)
GREENFIELD_STEMS = ("Gas_CCGT_new", "Gas_OCGT_new")

for year in YEARS:
    os.environ["TYNDP_YEAR"] = str(year)
    for m in ("config", "common", "capacity_pipeline", "techno_pipeline"):
        if m in sys.modules:
            importlib.reload(sys.modules[m])
    import config
    import capacity_pipeline as capmod
    import techno_pipeline as techno
    print(f"=== {year}: collecting capacities (PEMMDB read, be patient)")
    cap = capmod.collect_capacities()
    cost = techno.build_cost_table(cap, year=year)
    # cost table columns: asset, operational_cost, producer_efficiency, emission_factor,
    # commodity_price (techno_pipeline.py:186-190); fuel lives on the capacity frame.
    keep = cost.merge(cap[["asset", "fuel"]].drop_duplicates("asset"),
                      on="asset", how="left")
    keep = keep[["asset", "fuel", "producer_efficiency", "emission_factor"]].rename(
        columns={"producer_efficiency": "efficiency"})

    # greenfield clones: same stem -> same standard efficiency / EF as the fleet
    import config as cfg
    extra = []
    for node in getattr(cfg, "GREENFIELD_GAS_NODES", []):
        for stem in GREENFIELD_STEMS:
            name = f"{node}_{stem}"
            if name not in set(keep["asset"]):
                donor = keep[keep["asset"].str.contains(f"_{stem}$", regex=True)]
                if len(donor):
                    r = donor.iloc[0].copy()
                    r["asset"] = name
                    extra.append(r)
    if extra:
        keep = pd.concat([keep, pd.DataFrame(extra)], ignore_index=True)
    out = f"emission_factors_{year}.csv"
    keep = keep.rename(columns={"emission_factor": "emission_factor_kg_per_gj"})
    keep.to_csv(out, index=False)
    n_ef = int(keep["emission_factor_kg_per_gj"].fillna(0).gt(0).sum())
    print(f"    wrote {out}: {len(keep)} assets, {n_ef} with EF>0")
