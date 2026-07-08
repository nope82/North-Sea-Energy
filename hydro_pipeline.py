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
