"""Hydro inflows -> Tulipa profiles (TYNDP 2026).

Inflow files (TYNDP 2026/Hydro-Inflow/.../Hydro Inflows/{yr}/):
  HRR : run-of-river, DAILY  energy (MWh/day), weather-scenario columns
  HRI : reservoir,    WEEKLY energy (MWh/week)
  HOL : open-loop pump, WEEKLY energy (MWh/week)
  (HPI pondage daily — not used in North Sea scope)

Tulipa mapping (per user steer — profile OR storage with min/max + max yearly throughput):
  Run-of-River -> producer + 'availability' profile = clip(inflow_MW / capacity, 0, 1)
  Reservoir / open-loop pump -> 'inflows' profile (normalised, sum=1 over the year) with
        storage_inflows = annual inflow [MWh]  AND
        max_energy_timeframe_partition = annual inflow [MWh]  (max yearly throughput)
  Closed-loop pure pump -> storage, no inflow.

Min/max storage-level (Hydro Constraints, MAX_TURB/MIN_TURB weekly fractions) exist only for
some reservoir countries — none in the North Sea scope here -> capability noted, skipped/flagged.
"""
from __future__ import annotations
import pandas as pd
import config, common

HOURS = 8760


def _inflow_path(node, code, year):
    return (config.DATA_2026 / "Hydro-Inflow" / "Hydro-Inflow" / "Hydro Inflows" /
            str(year) / f"{node}_Hydro_Inflows_{code}_{year}.csv")


def _read_inflow_hourly(node, code, year) -> pd.Series | None:
    """Return an 8760-hour MW inflow series (central weather year) for HRR/HRI/HOL."""
    path = _inflow_path(node, code, year)
    if not path.exists():
        return None
    df = pd.read_csv(path, header=None)
    period_label = str(df.iloc[0, 0]).strip().upper()      # 'DAY' or 'WEEK'
    ws_row = df.iloc[0]
    data = df.iloc[1:].reset_index(drop=True)
    col = common.select_weather_column(data, ws_row)
    if col is None:
        return None
    vals = pd.to_numeric(data[col], errors="coerce").fillna(0.0).to_numpy()
    # expand period energy (MWh per day/week) to hourly MW
    if period_label.startswith("DAY"):
        block = 24
    elif period_label.startswith("WEEK"):
        block = 168
    else:
        block = 24
    hourly = []
    for v in vals:
        hourly.extend([v / block] * block)               # MWh/period -> MW each hour
    s = pd.Series(hourly[:HOURS], dtype=float)
    if len(s) < HOURS:                                    # pad (e.g. 52*168=8736) to 8760
        s = pd.concat([s, pd.Series([s.iloc[-1]] * (HOURS - len(s)))], ignore_index=True)
    return s.reset_index(drop=True)


def _constraints_path(node, code, year):
    return (config.DATA_2026 / "Hydro-Inflow" / "Hydro-Inflow" / "Hydro Constraints" /
            str(year) / f"{node}_Hydro_Constraints_{code}_{year}.csv")


def _initial_level_frac(node, code, year):
    """Week-1 MAX_RES fraction from the TYNDP Hydro Constraints file (None if no file).

    Used to seed initial_storage_level (data-sourced, no invented number). The weekly MIN/MAX
    level + turbining constraints themselves are NOT yet enforced (deferred; run-log note)."""
    p = _constraints_path(node, code, year)
    if not p.exists():
        return None
    try:
        df = pd.read_csv(p)
        df.columns = [str(c).strip().upper() for c in df.columns]
        row = df[pd.to_numeric(df["WEEK"], errors="coerce") == 1]
        v = pd.to_numeric(row["MAX_RES"].iloc[0], errors="coerce") if len(row) else None
        return float(v) if v is not None and pd.notna(v) and 0 < v <= 1 else None
    except Exception:
        return None


def build_hydro_profiles(cap_df, year=None):
    """Return (assets_profiles rows, profiles_rep_periods rows, milestone_updates dict).

    milestone_updates: {asset: {storage_inflows, max_energy_timeframe_partition,
    initial_storage_level (MWh, where a Hydro Constraints file provides week-1 MAX_RES)}}.
    """
    year = year or config.SELECTED_YEAR
    if "hydro" not in cap_df.columns:
        return pd.DataFrame(), pd.DataFrame(), {}
    hydro = cap_df[cap_df["hydro"].notna()]
    profiles, prof_rp, milestone = [], [], {}
    missing, seeded = [], []
    for _, r in hydro.iterrows():
        asset = r["asset"]; node = r["node"]; sub = r["hydro"]; code = r.get("inflow_code")
        cap = float(r.get("capacity_mw") or 0.0)
        if sub == "ror":
            s = _read_inflow_hourly(node, "HRR", year)
            if s is None:
                missing.append(asset); continue
            avail = (s / cap).clip(0.0, 1.0) if cap > 0 else s * 0.0
            profiles.append(dict(asset=asset, profile_type="availability", profile_name=asset))
            for t, v in enumerate(avail.iloc[:HOURS], start=1):
                prof_rp.append(dict(profile_name=asset, rep_period=1, timestep=t, milestone_year=year,
                                    value=round(float(v), 6)))
        elif code in ("HRI", "HOL", "HPI"):
            s = _read_inflow_hourly(node, code, year)
            if s is None:
                missing.append(asset); continue
            # STRUCTURAL-OVERFLOW PRE-SPILL: Tulipa's storage balance has no spill path, so if the
            # inflow ever exceeds turbine capacity + storage headroom the model is INFEASIBLE (found
            # the hard way: LV00 pondage 2050, whose PEMMDB turbine drops 1592->30 MW while the HPI
            # file still delivers 2.4 TWh — a TYNDP data inconsistency). Physically a hydro plant
            # always CAN spill water, so the impossible excess is spilled AT SOURCE here (greedy
            # max-discharge simulation), quantified and flagged — never silently, never fabricated
            # into extra turbine capacity. No-op when inflows fit (verified byte-identical on 2040).
            turb = float(r.get("capacity_mw") or 0.0)
            sto_mwh = float(r.get("capacity_storage_mwh") or 0.0)
            frac0 = _initial_level_frac(node, code, year)
            lvl = (frac0 or 0.0) * sto_mwh
            spilled = 0.0
            vals = s.to_numpy().copy()
            # 1% SAFETY MARGIN on both limits in the spill simulation (the asset's real caps are
            # untouched): a zero-slack fit (inflow exactly = turbine*8760 + reservoir) is knife-edge
            # — profile rounding tips it past CPLEX's feasibility tolerance and presolve declares
            # the aggregated storage-balance row infeasible ('all entries at implied bounds', seen
            # live on LV00 pondage 2050). Spilling 1% more water is physically free.
            turb_m = turb * 0.99
            cap_m = sto_mwh * 0.99
            # CYCLIC-BALANCE CLOSURE (regime depends on initial_storage_level — Tulipa docs
            # 40-formulation.md 'Rep-period Cycling Constraint' + LV00 pondage 2050 IIS):
            #   * initial level MISSING (frac0 None: no Hydro-Constraints file for this node+code)
            #     -> balance is strictly cyclic (level[first] = level[last] + ...): the reservoir
            #     CANNOT absorb net annual inflow; retained inflow must exit through the turbine
            #     within the year -> spill proportionally down to the annual turbine throughput.
            #   * initial level DEFINED -> anchored: level[first] = init and level[last] >= init,
            #     so ending FULLER than init is legal and up to (reservoir - init) of net inflow
            #     is absorbable -> the greedy sim below (starts at frac0*sto, fills to cap) is the
            #     correct check on its own; no proportional pre-spill.
            # (Today both structural offenders — LV00 pondage, NOS2 pump-open — are unseeded/cyclic:
            # ENTSO-E ships constraints files for ~22 reservoir zones only; LV00 has none, NOS2
            # only HRI, not HOL.)
            if frac0 is None:
                annual_turb = turb_m * float(len(vals))
                tot = float(vals.sum())
                if tot > annual_turb:
                    spilled += tot - annual_turb
                    vals *= annual_turb / tot
                # CYCLIC START LEVEL (least fixed point): under the cyclic balance the solver
                # picks level[0] = level[8760] freely — it is NOT zero — so a start-empty pass is
                # blind to wet windows that WRAP the year boundary (found live: LV00 2050 needs
                # ~8,011 MWh extra spill for a Dec 3 -> Jan 27 window; annual ratio 0.815 looked
                # "fine"). Iterate the clamped max-discharge map to its least fixed point (the map
                # is monotone and bounded by cap -> the orbit from 0 converges, ~2 passes in
                # practice) and start the spilling pass there, so start == end: a genuinely cyclic
                # trajectory. Assets with no wrap violation converge with zero extra spill ->
                # their output is unchanged.
                start = 0.0
                for _ in range(16):
                    l = start
                    for v in vals:
                        l = min(max(0.0, l + float(v) - turb_m), cap_m)
                    if abs(l - start) <= 1e-9 * max(cap_m, 1.0):
                        break
                    start = l
                lvl = start
            for t in range(len(vals)):
                lvl = max(0.0, lvl + vals[t] - turb_m)    # discharge at (margined) turbine capacity
                if lvl > cap_m:
                    sp = lvl - cap_m
                    vals[t] -= sp; spilled += sp; lvl = cap_m
            if spilled > 0:
                s = pd.Series(vals)
                config.note_approximation(
                    f"Hydro {asset}: {spilled/1e6:.2f} TWh of inflow structurally exceeds the "
                    f"cyclic-year turbine throughput ({turb:.0f} MW x 8760 h; reservoir "
                    f"{sto_mwh:,.0f} MWh cannot absorb NET annual inflow — Tulipa balance is "
                    "cyclic) and is SPILLED at source "
                    f"({100*spilled/max(float(pd.Series(vals).sum())+spilled,1e-9):.0f}% of the file's inflow) — "
                    "check the PEMMDB turbine capacity for this asset/year (data inconsistency).")
            annual_mwh = float(s.sum())                   # MW summed over hours = MWh/year
            norm = (s / annual_mwh) if annual_mwh > 0 else s * 0.0   # normalise: sum over year = 1
            pname = f"{asset}_inflow"
            profiles.append(dict(asset=asset, profile_type="inflows", profile_name=pname))
            for t, v in enumerate(norm.iloc[:HOURS], start=1):
                prof_rp.append(dict(profile_name=pname, rep_period=1, timestep=t, milestone_year=year,
                                    value=round(float(v), 9)))
            milestone[asset] = dict(storage_inflows=round(annual_mwh, 3),
                                    max_energy_timeframe_partition=round(annual_mwh, 3))
            # initial storage level: week-1 MAX_RES from the constraints file x reservoir MWh
            sto_mwh = float(r.get("capacity_storage_mwh") or 0.0)
            frac = _initial_level_frac(node, code, year)
            if frac is not None and sto_mwh > 0:
                milestone[asset]["initial_storage_level"] = round(frac * sto_mwh, 3)
                seeded.append(f"{asset}={frac:.2f}")
        # closed-loop pure pump: no inflow, nothing to add
    if missing:
        config.note_approximation(
            f"{len(missing)} hydro assets lacked an inflow file -> no inflow/availability profile "
            f"(flagged): {missing}")
    config.note_assumption(
        "Hydro: RoR -> availability profile (HRR daily inflow / capacity); reservoir, open-loop "
        "pump & pondage -> normalised 'inflows' profile (HRI/HOL weekly, HPI daily) with "
        "storage_inflows and max_energy_timeframe_partition = annual inflow MWh (max yearly "
        "throughput); closed-loop pump = storage with no inflow.")
    if seeded:
        config.note_assumption(
            f"Hydro initial_storage_level seeded for {len(seeded)} inflow-fed storages from the "
            "TYNDP Hydro Constraints week-1 MAX_RES fraction x reservoir MWh (data-sourced): "
            f"{seeded[:6]}{'...' if len(seeded) > 6 else ''}. Storages with NO constraints file "
            "keep a blank initial level (solver-chosen).")
    config.note_approximation(
        "Hydro weekly MIN/MAX storage-level and turbining-energy constraints (Hydro Constraints "
        "files, 22 reservoir zones incl. all NO/SE/CH/AT/ES/FR/IT) are NOT yet enforced — only the "
        "week-1 MAX_RES is used (as the initial level). Seasonal reservoir dispatch is therefore "
        "over-flexible; wiring the weekly bounds is the next hydro refinement (deferred).")
    return pd.DataFrame(profiles), pd.DataFrame(prof_rp), milestone


if __name__ == "__main__":
    import capacity_pipeline as cap
    cdf = cap.collect_capacities()
    ap, rp, ms = build_hydro_profiles(cdf)
    print("hydro profiles:", len(ap), "| rows:", len(rp))
    if len(ap):
        print(ap.to_string())
    print("\nmilestone (storage_inflows / max yearly throughput, MWh):")
    for a, d in ms.items():
        print(f"  {a}: {d}")
