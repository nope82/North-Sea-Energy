"""Pre-solve feasibility check for reservoirs under weekly MIN_RES/MAX_RES level bounds.

WHY THIS EXISTS: one-sided checks are not enough. Testing "can it stay under the
ceiling?" and "can it stay above the floor?" SEPARATELY passes even when the model is
infeasible, because the two couple: a high floor early in the year keeps the level up,
and the reservoir then cannot get under a lower ceiling weeks later. That is exactly how
SE02_Hydro_Reservoir 2050 slipped through and made all seven 2050 runs INFEASIBLE
("Row cXXXX infeasible, all entries at implied bounds" in CPLEX presolve).

WHAT IT DOES: forward interval propagation of the REACHABLE storage level. Each hour the
level can move anywhere in [level + inflow - turbine, level + inflow] (plus pumping for
pump-storage), intersected with that hour's [min, max] band. If the interval ever goes
empty, no feasible trajectory exists and the solver WILL declare the model infeasible.

Run it on every dataset before shipping it to the solver:
    python check_storage_level_feasibility.py <folder> [<folder> ...]
Exit code 1 if any asset is infeasible.
"""
from __future__ import annotations
import sys

import pandas as pd


def check(folder: str, label: str | None = None) -> int:
    label = label or folder
    a = pd.read_csv(f"{folder}/asset.csv")
    m = pd.read_csv(f"{folder}/asset-milestone.csv")
    ap = pd.read_csv(f"{folder}/assets-profiles.csv")
    rp = pd.read_csv(f"{folder}/profiles-rep-periods.csv")

    lb = ap[ap["profile_type"].astype(str).str.contains("storage_level")]
    if lb.empty:
        print(f"  {label}: no storage-level bounds in this dataset — nothing to check")
        return 0
    need = set(lb["profile_name"]) | set(ap[ap["profile_type"] == "inflows"]["profile_name"])
    piv = (rp[rp["profile_name"].isin(need)]
           .pivot_table(index="timestep", columns="profile_name", values="value"))

    cap = a.set_index("asset")["capacity_storage_energy"].to_dict()
    turb = a.set_index("asset")["capacity"].to_dict()
    init = m.set_index("asset")["initial_storage_level"].to_dict()
    infl = m.set_index("asset")["storage_inflows"].to_dict()

    bad = 0
    for asset in sorted(set(lb["asset"])):
        C = float(cap[asset]); T = float(turb[asset])
        I = float(init[asset]) * C; A = float(infl.get(asset, 0.0) or 0.0)
        v = piv[f"{asset}_inflow"].to_numpy() * A
        L = piv[f"{asset}_min_storage_level"].to_numpy() * C
        H = piv[f"{asset}_max_storage_level"].to_numpy() * C
        pump = "Pump_Storage" in asset            # can also charge from the grid
        lo = hi = I
        for t in range(len(v)):
            nlo = max(lo + v[t] - T, L[t])        # discharge flat out, but not below the floor
            nhi = min(hi + v[t] + (T if pump else 0.0), H[t])   # hold everything, but not above the ceiling
            if nlo > nhi + 1e-6:
                print(f"  {label} {asset}: INFEASIBLE at hour {t} (day {t // 24}) — "
                      f"band [{L[t]/1e6:.2f}, {H[t]/1e6:.2f}] TWh unreachable")
                bad += 1
                break
            lo, hi = nlo, nhi
    if bad == 0:
        print(f"  {label}: all {len(set(lb['asset']))} bounded assets FEASIBLE")
    return bad


def main() -> None:
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    total = sum(check(f, f.rstrip("/").split("/")[-1]) for f in sys.argv[1:])
    if total:
        sys.exit(f"\n{total} infeasible asset(s) — do NOT solve these datasets.")
    print("\nAll datasets feasible.")


if __name__ == "__main__":
    main()
