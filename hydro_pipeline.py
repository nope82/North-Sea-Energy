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

Min/max storage-level (Hydro Constraints MIN_RES/MAX_RES, weekly p.u. fractions of reservoir
energy capacity) exist for 19 node+code combinations in the TYNDP 2026 set — 14 reservoirs
(AT00 CH00 ES00 FR00 NOM1 NON1 NOS1 NOS2 NOS3 PT00 SE01-04) + 4 open-loop pumps (AT00 CH00
ES00 PT00) + an unreachable CH00 closed-loop file. Where present they are emitted as
min_storage_level / max_storage_level profiles (config.ENABLE_HYDRO_LEVEL_BOUNDS) and the
week-1 row also seeds initial_storage_level (config.HYDRO_INITIAL_LEVEL_RULE). The turbining
columns in the same files are NOT enforced (undocumented units — separate task).
"""
from __future__ import annotations
import numpy as np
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
    if config.HISTORICAL_WEATHER_YEAR is not None:
        import historical_weather
        vals = historical_weather.hydro(node, code, data, ws_row, vals)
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


def _week1_levels(node, code, year):
    """(MIN_RES, MAX_RES) week-1 fractions from the TYNDP Hydro Constraints file.

    Either element is None when the file, the WEEK column, the row or that column is absent.
    Values are the file's own dimensionless fractions of reservoir energy capacity (0-1),
    used verbatim — nothing is rescaled or invented."""
    p = _constraints_path(node, code, year)
    if not p.exists():
        return None, None
    try:
        df = pd.read_csv(p)
        df.columns = [str(c).strip().upper() for c in df.columns]
        if "WEEK" not in df.columns:
            return None, None                     # daily (run-of-river) files carry no levels
        row = df[pd.to_numeric(df["WEEK"], errors="coerce") == 1]
        if not len(row):
            return None, None

        def _frac(col, lo_ok):
            if col not in df.columns:
                return None
            v = pd.to_numeric(row[col].iloc[0], errors="coerce")
            if v is None or pd.isna(v):
                return None
            v = float(v)
            return v if ((0 <= v <= 1) if lo_ok else (0 < v <= 1)) else None

        return _frac("MIN_RES", True), _frac("MAX_RES", False)
    except Exception:
        return None, None


def _initial_level_frac(node, code, year):
    """Initial reservoir level as a fraction of energy capacity, per the centralised rule
    config.HYDRO_INITIAL_LEVEL_RULE. None when no usable MAX_RES exists (no file / no column),
    in which case the asset keeps a blank initial level and Tulipa runs it cyclically."""
    lo, hi = _week1_levels(node, code, year)
    if hi is None:
        return None
    rule = getattr(config, "HYDRO_INITIAL_LEVEL_RULE", "week1_mid")
    if rule == "week1_max":
        return hi
    if rule == "week1_mid":
        if lo is None:
            config.note_approximation(
                f"{node} {code}: Hydro Constraints week-1 row has MAX_RES but no usable MIN_RES "
                f"-> initial level falls back to week1_max ({hi:.3f}). MIN_RES is NOT assumed 0.")
            return hi
        return 0.5 * (lo + hi)
    raise SystemExit(f"config.HYDRO_INITIAL_LEVEL_RULE={rule!r} not recognised "
                     "(expected 'week1_mid' or 'week1_max') — STOP.")


def _read_level_bounds_hourly(node, code, year):
    """(min_series, max_series) of HOURS p.u. values from the weekly MIN_RES/MAX_RES columns.

    (None, None) when the constraints file has no usable level columns. The weekly rows are
    expanded with the SAME 53x168 -> truncate/pad-to-8760 convention used for the weekly inflow
    files (_read_inflow_hourly), so bounds and inflows share one temporal grid. Unlike inflows
    these are STATE fractions, not period energies, so a week's value is repeated (never
    divided by the block length)."""
    p = _constraints_path(node, code, year)
    if not p.exists():
        return None, None
    try:
        df = pd.read_csv(p)
        df.columns = [str(c).strip().upper() for c in df.columns]
        if "WEEK" not in df.columns or not {"MIN_RES", "MAX_RES"} <= set(df.columns):
            return None, None
        df = df.sort_values("WEEK")
        ovr = getattr(config, "HYDRO_LEVEL_OVERRIDES", {}).get((node, code), {})
        out = []
        for col in ("MIN_RES", "MAX_RES"):
            vals = pd.to_numeric(df[col], errors="coerce").to_numpy(dtype=float)
            if col in ovr:                       # documented modelling override (config), logged
                vals = np.full(len(vals), float(ovr[col]))
            if len(vals) == 0 or pd.isna(vals).any() or (vals < 0).any() or (vals > 1).any():
                return None, None             # out-of-convention file -> skip, never clamp
            hourly = []
            for v in vals:
                hourly.extend([float(v)] * 168)
            s = pd.Series(hourly[:HOURS], dtype=float)
            if len(s) < HOURS:
                s = pd.concat([s, pd.Series([s.iloc[-1]] * (HOURS - len(s)))], ignore_index=True)
            out.append(s.reset_index(drop=True))
        lo, hi = out
        if (lo > hi + 1e-9).any():
            return None, None                 # MIN above MAX somewhere -> refuse the file
        return lo, hi
    except Exception:
        return None, None


def _reachable_storage_ceilings(ceilings, max_discharge, cyclic):
    """Plan earlier reservoir ceilings so future ceilings remain reachable."""
    count = len(ceilings)
    planned = np.tile(ceilings, 2) if cyclic else np.array(ceilings, copy=True)
    for timestep in range(len(planned) - 2, -1, -1):
        planned[timestep] = min(planned[timestep], planned[timestep + 1] + max_discharge)
    return planned[:count]


def build_hydro_profiles(cap_df, year=None):
    """Return (assets_profiles rows, profiles_rep_periods rows, milestone_updates dict).

    milestone_updates: {asset: {storage_inflows, max_energy_timeframe_partition,
    initial_storage_level (p.u., where a Hydro Constraints file provides week-1 MAX_RES)}}.
    """
    year = year or config.SELECTED_YEAR
    if "hydro" not in cap_df.columns:
        return pd.DataFrame(), pd.DataFrame(), {}
    hydro = cap_df[cap_df["hydro"].notna()]
    profiles, prof_rp, milestone = [], [], {}
    missing, seeded, bounded, pinned = [], [], [], []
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
            # file still delivers 2.4 TWh). Physically a hydro plant
            # always CAN spill water, so the impossible excess is spilled AT SOURCE here (greedy
            # max-discharge simulation), quantified and flagged — never silently, never fabricated
            # into extra turbine capacity.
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
            # live on LV00 pondage 2050). This margin can reduce retained inflow.
            turb_m = turb * 0.99
            cap_m = sto_mwh * 0.99
            # CEILING = the bound the asset is actually judged against. Once weekly level bounds
            # are enforced (ENABLE_HYDRO_LEVEL_BOUNDS) the binding ceiling is MAX_RES(t) x
            # reservoir MWh, which is far BELOW physical capacity for several assets (FR00 down
            # to 0.483, SE02 to 0.231, NOS1 to 0.240). Spilling only against physical capacity
            # would leave the level above its own enforced ceiling -> infeasible with no spill
            # path (found on NOS1: 0.41 TWh above ceiling even discharging flat out). So the
            # pre-spill uses the SAME time-varying ceiling Tulipa will enforce.
            _lo_pre, _hi_pre = (_read_level_bounds_hourly(node, code, year)
                                if getattr(config, "ENABLE_HYDRO_LEVEL_BOUNDS", False)
                                else (None, None))
            if _hi_pre is not None and sto_mwh > 0:
                ceil_t = (_hi_pre.to_numpy() * sto_mwh * 0.99)
                # FLOOR MATTERS TOO: the sim discharges at full turbine capacity to decide what
                # cannot fit, but the enforced MIN_RES floor STOPS the level falling that far —
                # so water the sim assumed could be released actually stays in the reservoir and
                # must be spilled instead. Ignoring this under-computes spill and the solver then
                # declares the storage-balance row infeasible (found live: SE02 2050, 1.275 TWh
                # short, presolve 'Row cXXXX infeasible, all entries at implied bounds').
                floor_t = (_lo_pre.to_numpy() * sto_mwh)
            else:
                ceil_t = floor_t = None            # fall back to the flat physical ceiling
            tolerance = 1e-9 * max(cap_m, 1.0)
            if ceil_t is not None:
                ceil_t = _reachable_storage_ceilings(
                    np.maximum(ceil_t, floor_t), turb_m, cyclic=frac0 is None)
                impossible = np.flatnonzero(ceil_t + tolerance < floor_t)
                if len(impossible):
                    raise ValueError(
                        f"Hydro {asset}: reservoir floor makes the later ceiling unreachable "
                        f"at timestep {int(impossible[0]) + 1}; check the source bounds and "
                        "pre-spill assumptions.")
            if frac0 is None:
                def cycle_end_level(start):
                    level = start
                    for t, v in enumerate(vals):
                        c_t = cap_m if ceil_t is None else min(cap_m, float(ceil_t[t]))
                        f_t = 0.0 if floor_t is None else float(floor_t[t])
                        level = min(max(f_t, level + float(v) - turb_m), max(c_t, f_t))
                    return level

                start = 0.0
                if cycle_end_level(start) > tolerance:
                    lower = 0.0
                    upper = max(cap_m, float(np.max(floor_t)) if floor_t is not None else 0.0)
                    while upper - lower > tolerance:
                        middle = (lower + upper) / 2.0
                        if cycle_end_level(middle) > middle:
                            lower = middle
                        else:
                            upper = middle
                    start = upper
                lvl = start
            for t in range(len(vals)):
                c_t = cap_m if ceil_t is None else min(cap_m, float(ceil_t[t]))
                f_t = 0.0 if floor_t is None else float(floor_t[t])
                if f_t > c_t:                 # 1% ceiling margin must never invert the band
                    c_t = f_t
                lvl = lvl + vals[t] - turb_m              # discharge at (margined) turbine capacity
                lvl = max(f_t, lvl)                       # ...but never below the enforced floor
                if lvl > c_t:
                    sp = lvl - c_t
                    if sp > vals[t] + tolerance:
                        raise ValueError(
                            f"Hydro {asset}: reservoir ceiling at timestep {t + 1} cannot be "
                            "reached by spilling available incoming water; check initial "
                            "storage, source bounds and pre-spill assumptions.")
                    sp = min(sp, vals[t])
                    vals[t] -= sp; spilled += sp; lvl -= sp
            if spilled > 0:
                s = pd.Series(vals)
                config.note_approximation(
                    f"Hydro {asset}: {spilled/1e6:.2f} TWh of inflow structurally exceeds the "
                    f"turbine throughput ({turb:.0f} MW x 8760 h) plus the headroom under its "
                    + ("ENFORCED WEEKLY CEILING (MAX_RES x reservoir MWh, min "
                       f"{float(_hi_pre.min()):.3f} p.u.)" if ceil_t is not None
                       else f"reservoir capacity ({sto_mwh:,.0f} MWh)")
                    + " and is SPILLED at source using an hourly maximum-discharge estimate "
                    f"({100*spilled/max(float(pd.Series(vals).sum())+spilled,1e-9):.0f}% of the file's inflow) — "
                    "the estimate applies a 1% margin to turbine and reservoir limits and does "
                    "not account for actual dispatch; check the PEMMDB capacity and source inflows.")
            annual_mwh = float(s.sum())                   # MW summed over hours = MWh/year
            norm = (s / annual_mwh) if annual_mwh > 0 else s * 0.0   # normalise: sum over year = 1
            pname = f"{asset}_inflow"
            profiles.append(dict(asset=asset, profile_type="inflows", profile_name=pname))
            for t, v in enumerate(norm.iloc[:HOURS], start=1):
                prof_rp.append(dict(profile_name=pname, rep_period=1, timestep=t, milestone_year=year,
                                    value=round(float(v), 9)))
            milestone[asset] = dict(storage_inflows=round(annual_mwh, 3),
                                    max_energy_timeframe_partition=round(annual_mwh, 3))
            # Tulipa 0.23.2 stores initial_storage_level as a fraction of storage energy.
            frac = _initial_level_frac(node, code, year)
            if frac is not None:
                milestone[asset]["initial_storage_level"] = round(frac, 6)
                seeded.append(f"{asset}={frac:.2f}")
            # weekly MIN_RES/MAX_RES -> Tulipa min_storage_level / max_storage_level profiles
            # (p.u. of reservoir energy capacity, same units as the file). Only emitted where
            # BOTH columns exist; assets without them keep Tulipa's defaults (0 / 1).
            if getattr(config, "ENABLE_HYDRO_LEVEL_BOUNDS", False) and sto_mwh > 0:
                lo_s, hi_s = _read_level_bounds_hourly(node, code, year)
                if lo_s is not None:
                    for ptype, series in (("min_storage_level", lo_s),
                                          ("max_storage_level", hi_s)):
                        bname = f"{asset}_{ptype}"
                        profiles.append(dict(asset=asset, profile_type=ptype,
                                             profile_name=bname))
                        for t, v in enumerate(series.iloc[:HOURS], start=1):
                            prof_rp.append(dict(profile_name=bname, rep_period=1, timestep=t,
                                                milestone_year=year, value=round(float(v), 6)))
                    bounded.append(f"{asset}[{lo_s.min():.2f}-{hi_s.max():.2f}]")
                    if (hi_s - lo_s).max() <= 1e-9:
                        pinned.append(asset)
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
        _rule = getattr(config, "HYDRO_INITIAL_LEVEL_RULE", "week1_mid")
        _rule_txt = {"week1_mid": "0.5 x (week-1 MAX_RES + week-1 MIN_RES)",
                     "week1_max": "week-1 MAX_RES"}.get(_rule, _rule)
        config.note_assumption(
            f"Hydro initial_storage_level seeded for {len(seeded)} inflow-fed storages from the "
            f"TYNDP Hydro Constraints file, rule '{_rule}' = {_rule_txt}, x reservoir MWh "
            f"(data-sourced): {seeded[:6]}{'...' if len(seeded) > 6 else ''}. Storages with NO "
            "constraints file keep a blank initial level (Tulipa then runs them cyclically: "
            "start level = end level, chosen by the solver).")
    if bounded:
        config.note_assumption(
            f"Hydro weekly level bounds ENFORCED for {len(bounded)} storages: the Hydro "
            "Constraints MIN_RES/MAX_RES weekly fractions are emitted verbatim as Tulipa "
            "min_storage_level / max_storage_level profiles (p.u. of reservoir energy "
            "capacity, weekly value held over its 168 h). Assets whose file lacks both "
            f"columns keep Tulipa's defaults (0/1 = unbounded): {bounded[:6]}"
            f"{'...' if len(bounded) > 6 else ''}.")
    _ovr = getattr(config, "HYDRO_LEVEL_OVERRIDES", {})
    if _ovr and bounded:
        config.note_approximation(
            "Hydro level bounds: DELIBERATE config overrides applied to the published TYNDP "
            f"values (config.HYDRO_LEVEL_OVERRIDES) — {{{', '.join(f'{k}: {v}' for k, v in _ovr.items())}}}. "
            "Rationale is documented at the config entry; every other asset uses its file verbatim.")
    if pinned:
        config.note_approximation(
            f"Hydro level bounds DEGENERATE for {len(pinned)} asset(s): the TYNDP file gives "
            f"MIN_RES == MAX_RES for every week, so the storage level is PINNED and the asset "
            f"can no longer shift energy (it becomes inert storage): {pinned}. This is the "
            "source data as published (e.g. CH00 open-loop pump is a flat 0.5/0.5) — the value "
            "is NOT altered here. Decide whether to keep the bound or exclude these assets.")
    _n_unbounded = len([a for a in milestone if a not in
                        {b.split('[')[0] for b in bounded}])
    config.note_approximation(
        f"Hydro weekly level bounds are available for {len(bounded)} of {len(milestone)} "
        f"inflow-fed storages only — {_n_unbounded} have no MIN_RES/MAX_RES in the TYNDP Hydro "
        "Constraints set (no file at all for FI00/DE00/TR00/RO00/...; Italian and BG/CZ/GR/RS "
        "files carry turbining columns but no level columns; pondage and closed-loop pumps have "
        "none). Those keep unbounded levels, so the bounded and unbounded fleets are NOT "
        "symmetric — accepted deliberately (no series are invented for the rest). The turbining "
        "columns (MAX_TURB/MIN_TURB/MAX_TURB_EN/MIN_TURB_EN/MAX_PUMP) remain unenforced: their "
        "units are undocumented and do not reconcile with PEMMDB capacities (separate task).")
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
