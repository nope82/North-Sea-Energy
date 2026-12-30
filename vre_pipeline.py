"""VRE availability profiles from PECD v4.2 (TYNDP 2026).

2024 filename: PECD_{tech}_{year}_{node}_edition*.csv. 2026 has TWO conventions:
  wind/CSP : {node}_CapacityFactors_{Tech}_{year}.csv
  solar    : 'Solar PV Utility {node}.csv' / 'Solar PV Rooftop {node}.csv' (year-agnostic)
Values are capacity factors (0-1). Single central weather year (first build).
"""
from __future__ import annotations
import pandas as pd
import config, common

HOURS = 8760

# VRE Tulipa technology -> PECD file resolver
def _pecd_path(node, tech, year):
    d = config.PECD_DIR / str(year)
    if tech == "Wind_Onshore":
        return d / f"{node}_CapacityFactors_Wind_Onshore_{year}.csv"
    if tech == "Wind_Offshore":
        return d / f"{node}_CapacityFactors_Wind_Offshore_{year}.csv"
    if tech == "Solar_Photovoltaic":
        return d / f"Solar PV Utility {node}.csv"
    if tech == "Solar_Rooftop":
        return d / f"Solar PV Rooftop {node}.csv"
    return None


VRE_TECH = ["Wind_Onshore", "Wind_Offshore", "Solar_Photovoltaic", "Solar_Rooftop"]

# Horizon years that ship PECD files (used for the same-node nearest-year fallback below).
_PECD_HORIZONS = [2030, 2035, 2040, 2050]


def _pecd_file(node, tech, year):
    """Resolve the PECD capacity-factor file for node+tech+year, with a SAME-NODE nearest-horizon
    fallback when the requested year's file is absent. Returns (path_or_None, used_year).

    Rationale: a few zones are missing a wind file from ONE horizon only (e.g. IE00 wind exists in
    2030/2035/2050 but not 2040). The hourly CF is weather-driven and _read_cf re-selects the column
    by CLIMATE YEAR (not WS label, which differs per horizon), so the adjacent-horizon file for the
    SAME node+tech yields the same weather realisation. This is the node's own data from a neighbour
    year — NOT a proxy from another country and NOT a fabricated/padded default.
    """
    p = _pecd_path(node, tech, year)
    if p and p.exists():
        return p, year
    for y in sorted([h for h in _PECD_HORIZONS if h != year], key=lambda h: (abs(h - year), h)):
        alt = _pecd_path(node, tech, y)
        if alt and alt.exists():
            return alt, y
    return None, None


def _read_cf(path) -> pd.Series | None:
    if not path.exists():
        return None
    df = pd.read_csv(path, header=None)
    date_row = None
    for r in range(min(20, len(df))):
        if str(df.iloc[r, 0]).strip().lower() == "date":
            date_row = r
            break
    if date_row is None:
        return None
    ws_labels = df.iloc[date_row]
    data = df.iloc[date_row + 1:].reset_index(drop=True)
    col = common.select_weather_column(data, ws_labels)
    if col is None:
        return None
    s = pd.to_numeric(data[col], errors="coerce").fillna(0.0).clip(0.0, 1.0)
    s = s.iloc[:HOURS].reset_index(drop=True)
    if config.HISTORICAL_WEATHER_YEAR is not None:
        import historical_weather
        s = historical_weather.vre(path, data, ws_labels, s)
    return s


def profileless_vre(cap_df, year=None):
    """Return the list of VRE assets that have NO PECD capacity-factor file.

    Such an asset, if emitted, would get no availability profile and Tulipa would run it at 100%
    on every hour — a phantom always-on plant (guardrail G1). The honest fix at perimeter scale is
    to DROP these assets (no fabricated proxy profile). The caller reports the dropped capacity.
    """
    year = year or config.SELECTED_YEAR
    if "vre" not in cap_df.columns:
        return []
    out = []
    for _, r in cap_df[cap_df["vre"] == True].iterrows():
        pecd_node = r.get("pecd_node")
        if isinstance(pecd_node, str) and pecd_node:
            path, _ = _pecd_file(pecd_node, "Wind_Offshore", year)
        else:
            path, _ = _pecd_file(r["node"], r["asset"].split("_", 1)[1], year)
        if path is None:                         # no file in ANY horizon -> genuinely profile-less
            out.append(r["asset"])
    return out


def build_vre_profiles(cap_df, year=None):
    """For each VRE producer asset, attach an availability profile. Returns
    (assets_profiles rows, profiles_rep_periods rows, missing[list])."""
    year = year or config.SELECTED_YEAR
    profiles, prof_rp, missing, fallbacks = [], [], [], []
    vre = cap_df[cap_df.get("vre") == True] if "vre" in cap_df.columns else cap_df.iloc[0:0]
    for _, r in vre.iterrows():
        asset = r["asset"]; node = r["node"]
        pecd_node = r.get("pecd_node")
        if isinstance(pecd_node, str) and pecd_node:
            # radially-folded offshore hub: use the HUB's own PECD profile, not the host zone's
            path, used_year = _pecd_file(pecd_node, "Wind_Offshore", year)
        else:
            tech = asset.split("_", 1)[1]  # NL00_Wind_Offshore -> Wind_Offshore
            path, used_year = _pecd_file(node, tech, year)
        s = _read_cf(path) if path else None
        if s is None:
            missing.append(asset)
            continue
        if used_year != year:
            fallbacks.append(f"{asset}<-{used_year}")
        profiles.append(dict(asset=asset, profile_type="availability", profile_name=asset))
        for t, v in enumerate(s.iloc[:HOURS], start=1):
            prof_rp.append(dict(profile_name=asset, rep_period=1, timestep=t,
                                milestone_year=year, value=round(float(v), 6)))
    if fallbacks:
        config.note_approximation(
            f"{len(fallbacks)} VRE assets had NO {year} PECD file -> used the SAME node+tech profile "
            f"from the nearest horizon (climate-year re-selected, so same weather): {fallbacks}. "
            "Node's own data from a neighbour year, not a cross-country proxy (e.g. IE00 wind: 2040 "
            "file absent, 2035 used).")
    if missing:
        config.note_approximation(
            f"{len(missing)} VRE assets had no PECD capacity-factor file -> no availability "
            f"profile attached (flagged): {missing[:8]}{'...' if len(missing) > 8 else ''}")
    config.note_assumption(
        "VRE availability from PECD v4.2 capacity factors, single central weather year.")
    return pd.DataFrame(profiles), pd.DataFrame(prof_rp), missing


if __name__ == "__main__":
    import capacity_pipeline as cap
    cdf = cap.collect_capacities()
    ap, rp, miss = build_vre_profiles(cdf)
    print("vre profiles:", len(ap), "| profile rows:", len(rp), "| missing:", len(miss))
    print("missing:", miss)
    if len(rp):
        import pandas as pd
        chk = rp.groupby("profile_name")["value"].agg(["mean", "max", "count"])
        print(chk.head(12).to_string())
