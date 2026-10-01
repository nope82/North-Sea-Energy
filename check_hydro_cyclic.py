"""Post-build audit: hydro/storage inflow feasibility under Tulipa's storage balance.

Tulipa's rep-period storage balance is CYCLIC when initial_storage_level is blank
(level[first] = level[last] + ...) and ANCHORED when it is set (level[first] = init,
level[last] >= init) — docs 40-formulation.md 'Rep-period Cycling Constraint'.
A dataset is infeasible if any inflow-fed storage cannot pass its retained inflow
through the turbine on a trajectory consistent with that regime. The annual ratio
check (inflow <= capacity*8760) is NECESSARY but NOT SUFFICIENT: a wet window that
WRAPS the year boundary can overflow the reservoir even when the annual budget fits
(found live: LV00_Hydro_Pondage 2050, Dec 3 -> Jan 27 window, ~8 GWh short).

This script replays, per storage asset with an 'inflows' profile, the max-discharge
greedy trajectory with TRUE (unmargined) caps — cyclic assets from the least fixed
point of the clamped map, anchored assets from their initial level — and reports any
spill a feasible solver trajectory would still require. Any non-zero row = the model
WILL be declared infeasible by the solver on that dataset.

Usage:  python check_hydro_cyclic.py <dataset_folder> [<dataset_folder> ...]
Exit code 1 if any violation is found.
"""
import sys

import pandas as pd


def audit(folder: str) -> list[tuple[str, float, float, float]]:
    a = pd.read_csv(f"{folder}/asset.csv").set_index("asset")
    m = pd.read_csv(f"{folder}/asset-milestone.csv").set_index("asset")
    ap = pd.read_csv(f"{folder}/assets-profiles.csv")
    rp = pd.read_csv(f"{folder}/profiles-rep-periods.csv")
    # ORPHAN CHECK (found live, 2035 HEV): an inflow-fed storage with NO outgoing flow is
    # cyclically infeasible regardless of capacity — water in, no way out. The per-asset
    # trajectory audit below assumes a discharge path exists, so test that first.
    fl = pd.read_csv(f"{folder}/flow.csv")
    has_out = set(fl["from_asset"])
    inflow_assets = set(m.index[m["storage_inflows"].fillna(0) > 0])
    orphans = sorted(inflow_assets - has_out)
    if orphans:
        print(f"{folder}: {len(orphans)} ORPHANED inflow-fed storage(s) — no outgoing flow, "
              "cyclically INFEASIBLE regardless of sizes:")
        for o in orphans:
            print(f"  {o}: inflow {float(m.loc[o, 'storage_inflows']):,.0f} MWh/yr, no outlet")
    inflow_profiles = ap[ap["profile_type"] == "inflows"]
    prof_by_name = {n: g.sort_values("timestep")["value"].to_numpy()
                    for n, g in rp.groupby("profile_name")}
    bad = []
    for _, row in inflow_profiles.iterrows():
        asset, pname = row["asset"], row["profile_name"]
        cap = float(a.loc[asset, "capacity"])
        sto = float(a.loc[asset, "capacity_storage_energy"])
        annual = float(m.loc[asset, "storage_inflows"] or 0.0)
        init = m.loc[asset, "initial_storage_level"]
        seeded = pd.notna(init)
        vals = prof_by_name[pname] * annual
        n = len(vals)
        # start level: anchored -> init; cyclic -> least fixed point of the clamped
        # max-discharge map (monotone, bounded by sto -> the orbit from 0 converges).
        start = float(init) * sto if seeded else 0.0
        if not seeded:
            for _ in range(32):
                lvl = start
                for v in vals:
                    lvl = min(max(0.0, lvl + v - cap), sto)
                if abs(lvl - start) <= 1e-9 * max(sto, 1.0):
                    break
                start = lvl
        # spill required on that trajectory (0 => a feasible solver trajectory exists)
        lvl, spill = start, 0.0
        for v in vals:
            lvl = max(0.0, lvl + v - cap)
            if lvl > sto:
                spill += lvl - sto
                lvl = sto
        if not seeded:  # cyclic annual budget is binding regardless of reservoir size
            spill = max(spill, annual - cap * n)
        if spill > 1e-3:
            bad.append((asset, spill, annual, cap))
    for o in orphans:
        bad.append((o, float(m.loc[o, "storage_inflows"]), float(m.loc[o, "storage_inflows"]),
                    0.0))
    return bad


if __name__ == "__main__":
    any_bad = False
    for folder in sys.argv[1:]:
        try:
            bad = audit(folder)
        except FileNotFoundError as e:
            print(f"{folder}: SKIP ({e})")
            continue
        if bad:
            any_bad = True
            print(f"{folder}: {len(bad)} VIOLATION(S) -> solver will report INFEASIBLE")
            for asset, spill, annual, cap in bad:
                print(f"  {asset}: needs {spill:,.1f} MWh more spill "
                      f"(inflow {annual:,.0f} MWh/yr, turbine {cap:,.0f} MW)")
        else:
            print(f"{folder}: OK (all inflow-fed storages cyclically/anchored feasible)")
    sys.exit(1 if any_bad else 0)
