"""Demand extraction (TYNDP 2026).

Electricity = ELECTRICITY_MARKET + ELECTRICITY_PROSUMER (+ EV fixed-load folded in,
Register gap: EVs are never storage -> exogenous load).
Hydrogen   = Hydrogen_Zone 1 + Hydrogen_Zone 2 kept STRICTLY SEPARATE (hard rule:
NEVER sum Z1+Z2). Each H2 node becomes its own demand asset; the zone is encoded in
the node name (…Z1 = off-grid cluster, plain = Zone 2 backbone).

Produces, per the recycling seam, two wide intermediate CSVs and the demand-side
Tulipa frames + hourly profiles for the single central weather year.
"""
from __future__ import annotations
import pandas as pd
import config, common

HOURS = 8760


def _node_series(path, sheet) -> tuple[str, pd.Series] | None:
    """Return (node, hourly MW series) for the central weather year from one node sheet.

    Sheet layout (verified): r10 has Date|Hour|WS###..., data from r11. We locate the
    'Date' row, take the WS labels from it, pick the central populated WS column.
    """
    df = pd.read_excel(path, sheet_name=sheet, header=None)
    # find the row whose col0 == 'Date'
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
    series = pd.to_numeric(data[col], errors="coerce").fillna(0.0)
    series = series.iloc[:HOURS].reset_index(drop=True)
    if config.HISTORICAL_WEATHER_YEAR is not None:
        import historical_weather
        series = historical_weather.demand(path, sheet, data, ws_labels, series)
    return sheet, series


def _accumulate(path, acc: dict, scale=1.0):
    """Add every in-scope node sheet's central-year series into acc[node]."""
    if not path.exists():
        print(f"  [demand] MISSING {path.name}")
        return
    xl = pd.ExcelFile(path)
    for sheet in xl.sheet_names:
        if not common.in_scope(sheet):
            continue
        res = _node_series(path, sheet)
        if res is None:
            continue
        node, s = res
        s = s * scale
        if node in acc:
            acc[node] = acc[node].add(s, fill_value=0.0)
        else:
            acc[node] = s


def _accumulate_ev_flex(path, acc: dict, flex_by_node: dict):
    """Add the reconstructed FLEXIBLE EV share back as fixed load, per node.

    The EV_FIXED files carry only the fixed share; the flexible share has NO time series. For
    each node we add (fixed series) * flex/(1-flex) — the same shape grossed up to the flexible
    energy. Applied separately to the MARKET (street) and PROSUMER (home) files, so the
    reconstructed flexible energy keeps the same home/street proportions as the fixed energy.
    Nodes with no flex value, or flex>=100% (nothing to gross up from a zero fixed series), are
    skipped and flagged.
    """
    if not path.exists():
        print(f"  [demand] MISSING {path.name}")
        return
    xl = pd.ExcelFile(path)
    for sheet in xl.sheet_names:
        if not common.in_scope(sheet):
            continue
        res = _node_series(path, sheet)
        if res is None:
            continue
        node, s = res
        f = flex_by_node.get(node)
        if f is None:
            config.note_approximation(f"EV flex: no EV_flex_share for {node} -> flexible EV omitted.")
            continue
        if f >= 1.0:
            config.note_approximation(
                f"EV flex: {node} is 100% flexible -> cannot gross up from a zero fixed series; "
                "flexible EV omitted (needs demand-response modelling).")
            continue
        s = s * (f / (1.0 - f))                       # flexible-share / fixed-share
        if node in acc:
            acc[node] = acc[node].add(s, fill_value=0.0)
        else:
            acc[node] = s


def _resolve_demand_file(d, stem, year):
    """Resolve a demand workbook tolerantly, FAILING LOUDLY when it cannot be found.

    Found the hard way (2035 HEV): ENTSO-E's High-Economy 2035 folder ships
    'ELECTRICITY_MARKET 2035_H.xlsx' (suffix anomaly, content complete). The old exact-name
    lookup silently skipped it, building prosumer-only demand for 39 zones and NO consumer at
    all for 15 (NO/UK/TR/UA/Balkans) -> their fleets were orphaned and 19 inflow-fed hydro
    storages became cyclically infeasible (inflow with no outlet). A missing market file must
    never pass silently again."""
    exact = d / f"{stem} {year}.xlsx"
    if exact.exists():
        return exact
    cands = sorted(d.glob(f"{stem} {year}*.xlsx"))
    if len(cands) == 1:
        config.note_approximation(
            f"Demand file '{exact.name}' not found; using the single name-variant "
            f"'{cands[0].name}' from the same folder (upstream naming anomaly, flagged).")
        return cands[0]
    raise SystemExit(
        f"DEMAND FILE MISSING: '{exact}' not found and {len(cands)} name-variants matched "
        f"({[c.name for c in cands]}). A silently absent market file orphans whole countries "
        "and makes inflow-fed hydro infeasible — STOP.")


def build_electricity_wide(year=None) -> pd.DataFrame:
    year = year or config.SELECTED_YEAR
    d = config.DEMAND_DIR / str(year)
    acc: dict[str, pd.Series] = {}
    _accumulate(_resolve_demand_file(d, "ELECTRICITY_MARKET", year), acc)
    _accumulate(_resolve_demand_file(d, "ELECTRICITY_PROSUMER", year), acc)
    if config.ENABLE_EV_AS_LOAD:
        ev_mkt = d / f"EV_FIXED_LOAD_PROFILES_ELECTRICITY_MARKET {year}.xlsx"
        ev_pro = d / f"EV_FIXED_LOAD_PROFILES_ELECTRICITY_PROSUMER {year}.xlsx"
        _accumulate(ev_mkt, acc)          # fixed share, street -> market node
        _accumulate(ev_pro, acc)          # fixed share, home   -> prosumer node
        config.note_approximation(
            "EV FIXED charging folded into exogenous electricity demand (fixed share ONLY here; "
            "street=MARKET file, home=PROSUMER file).")
        if config.EV_FLEX_AS_FIXED:
            flex_by_node = common.load_ev_flex_share(year)
            _accumulate_ev_flex(ev_mkt, acc, flex_by_node)   # + flexible share, added as fixed
            _accumulate_ev_flex(ev_pro, acc, flex_by_node)
            config.note_approximation(config.EV_FLEX_TAG)
    # Behind-the-meter net load (ELECTRICITY_PROSUMER_BEHIND_THE_METER_FIXED_LOAD): deliberately NOT
    # read (decision 2026-07-10). It is the externally pre-optimised NET residual of BTM PV+battery
    # systems (Methodology Annex VII; AT/CH/DE/HU only) — only DE00 is populated (~0.4-0.8 TWh/yr,
    # ~0.1% of DE demand) and the series can go negative (fights the peak-normalised profile
    # convention). BTM PV capacity is consistently EXCLUDED from market PV (dashboard convention).
    config.note_approximation(
        "Behind-the-meter net-load file ignored (DE00-only, ~0.7 TWh in 2040, can be negative); "
        "BTM PV capacity consistently excluded from market PV — matches dashboard convention.")
    wide = pd.DataFrame({f"{config.SCENARIO_PRICE_KEY}_{year}_{n}": s for n, s in sorted(acc.items())})
    wide.insert(0, "hour", range(1, len(wide) + 1))
    return wide


def build_hydrogen_wide(year=None) -> pd.DataFrame:
    """Zone 1 and Zone 2 kept separate (NEVER summed). One column per H2 node."""
    year = year or config.SELECTED_YEAR
    d = config.DEMAND_DIR / str(year)
    acc: dict[str, pd.Series] = {}
    for zfile in (f"Hydrogen_Zone 1_{year}.xlsx", f"Hydrogen_Zone 2_{year}.xlsx"):
        _accumulate(d / zfile, acc)   # different node names per zone -> no cross-zone sum
    config.note_assumption(
        "H2 demand: Zone 1 and Zone 2 read as separate nodes; never summed to a country total.")
    wide = pd.DataFrame({f"{config.SCENARIO_PRICE_KEY}_{year}_{n}": s for n, s in sorted(acc.items())})
    wide.insert(0, "hour", range(1, len(wide) + 1))
    return wide


# ---------------------------------------------------------------- Tulipa frames
def demand_assets_and_profiles(elec_wide, h2_wide, year=None):
    """Build demand asset rows + hourly profiles from the two wide tables.

    Returns dict: assets [asset,type], assets_profiles, profiles_rep_periods (normalized),
    peaks {asset: peak_MW}.
    """
    year = year or config.SELECTED_YEAR
    assets, profiles, prof_rp, peaks = [], [], [], {}

    def add(colname, carrier_code):
        node = colname.split("_", 2)[2]          # NT_2040_NL00 -> NL00
        asset = f"{node}_{carrier_code}_Demand_{year}"
        series = elec_wide[colname] if carrier_code == "E" else h2_wide[colname]
        series = pd.to_numeric(series, errors="coerce").fillna(0.0)
        peak = float(series.max())
        peaks[asset] = peak
        assets.append(dict(asset=asset, type="consumer"))
        profiles.append(dict(asset=asset, profile_type="demand", profile_name=asset))
        norm = (series / peak) if peak > 0 else series * 0.0
        for t, v in enumerate(norm.iloc[:HOURS], start=1):
            prof_rp.append(dict(profile_name=asset, rep_period=1, timestep=t,
                                milestone_year=year, value=round(float(v), 6)))
        return asset

    for c in elec_wide.columns:
        if c == "hour":
            continue
        add(c, "E")
    for c in h2_wide.columns:
        if c == "hour":
            continue
        add(c, "H")
    return dict(assets=pd.DataFrame(assets),
                assets_profiles=pd.DataFrame(profiles),
                profiles_rep_periods=pd.DataFrame(prof_rp),
                peaks=peaks)


def run(year=None):
    """Compute wide tables, cache them, and return the demand frames."""
    year = year or config.SELECTED_YEAR
    config.INTERMEDIATE_DIR.mkdir(parents=True, exist_ok=True)
    elec = build_electricity_wide(year)
    h2 = build_hydrogen_wide(year)
    elec.to_csv(config.INTERMEDIATE_DIR / "Tulipa_electricity_demand_2026.csv", index=False)
    h2.to_csv(config.INTERMEDIATE_DIR / "Tulipa_hydrogen_demand_2026.csv", index=False)
    frames = demand_assets_and_profiles(elec, h2, year)
    return frames, elec, h2


if __name__ == "__main__":
    frames, elec, h2 = run()
    print("E demand nodes:", [c for c in elec.columns if c != "hour"])
    print("H2 demand nodes:", [c for c in h2.columns if c != "hour"])
    print("n demand assets:", len(frames["assets"]))
    pk = frames["peaks"]
    print("sample peaks (MW):", {k: round(v) for k, v in list(pk.items())[:8]})
