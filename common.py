"""Shared helpers: node scope, weather-year selection, and techno-economic
source loaders (fuel prices, CO2 factors, standard efficiencies / var O&M).

Hard rules honoured here:
  * NEVER assume a column's meaning -> we locate header cells by text, not position.
  * Units pass through; the only conversions are the documented GJ<->MWh bridges.
"""
from __future__ import annotations
import re
import pandas as pd
import config


def slug(s: str) -> str:
    s = re.sub(r"\s+", "_", str(s).strip())
    s = re.sub(r"[^0-9A-Za-z_]", "", s)
    s = re.sub(r"_+", "_", s).strip("_")
    return s


def in_scope(node: str) -> bool:
    return any(str(node).startswith(p) for p in config.COUNTRY_PREFIXES)


# ---------------------------------------------------------------- weather years
WS_RE = re.compile(r"^WS\d+$")


def select_weather_column(df_data: pd.DataFrame, ws_label_row: pd.Series,
                          climate_year_row: pd.Series | None = None) -> int | None:
    """Return the column index of the single central weather year to use.

    df_data: the hourly block (rows are hours, cols positional).
    ws_label_row: the row holding 'WS###' labels (positional, same width).
    Strategy (first build, single year): prefer the column that actually has
    non-zero/non-null data; if several, take the central one. Records the tag.
    """
    ws_cols = [i for i, v in ws_label_row.items() if isinstance(v, str) and WS_RE.match(v.strip())]
    if not ws_cols:
        return None
    populated = []
    for i in ws_cols:
        col = pd.to_numeric(df_data[i], errors="coerce")
        if col.notna().sum() > 0 and col.abs().sum() > 0:
            populated.append(i)
    candidates = populated or ws_cols
    # Canonical climate realization first: config defines it as (model, projected year) — e.g.
    # 2040 -> (ECE3, 2035) — and we TRANSLATE it into this file's own WS numbering (windows restart
    # per horizon: WS001/031/061/091 = 2025/2030/2035/2045; CMR5 then ECE3 then MEHR blocks of 10).
    # This keeps VRE/hydro (30 populated cols) on the SAME weather as demand/heat (3 populated
    # cols), and makes nearest-horizon fallback files (e.g. IE00's 2035 PECD used for the 2040
    # build) align BY CONSTRUCTION instead of by the old central-column coincidence.
    model = getattr(config, "CANONICAL_MODEL", None)
    projyear = getattr(config, "CANONICAL_PROJYEAR", None)
    if model and projyear:
        nums = {}
        for i in candidates:
            m = WS_RE.match(str(ws_label_row[i]).strip())
            if m:
                nums[int(str(ws_label_row[i]).strip()[2:])] = i
        if nums:
            base = ((min(nums) - 1) // 30) * 30 + 1
            start = getattr(config, "WS_WINDOW", {1: 2025, 31: 2030, 61: 2035, 91: 2045}).get(base)
            midx = {"CMR5": 0, "ECE3": 1, "MEHR": 2}.get(model)
            if start is not None and midx is not None and 0 <= projyear - start <= 9:
                target = base + midx * 10 + (projyear - start)
                if target in nums:
                    config.note_approximation(config.WEATHER_TAG)
                    return nums[target]
        config.note_approximation(
            f"Weather column: canonical {model}_{projyear} not resolvable/populated in this file "
            "-> fell back to the central populated column (check climate-year alignment).")
    chosen = candidates[len(candidates) // 2]  # central
    config.note_approximation(config.WEATHER_TAG)
    return chosen


# ---------------------------------------------------------------- price / CO2 loaders
def _find_year_columns(row_values, years=(2030, 2035, 2040, 2050)):
    """Map target year -> column index by scanning a header row for the years."""
    out = {}
    for i, v in enumerate(row_values):
        try:
            yv = int(float(v))
        except (TypeError, ValueError):
            continue
        if yv in years:
            out[yv] = i
    return out


def load_fuel_and_co2_prices(year: int) -> dict:
    """From TYNDP2026Scenarios_Fuel_CO2_Prices.xlsx (NT sheet).

    Returns {'fuel_price_eur_per_gj': {fuel_label: value}, 'co2_price_eur_per_t': value}.
    Fuel prices are EUR/net GJ; CO2 price EUR/ton.
    """
    df = pd.read_excel(config.FUEL_PRICES, sheet_name=config.SCENARIO_PRICE_KEY, header=None)
    # locate the header row carrying the target years (row with 2030/2035/2040/2050)
    year_cols = {}
    hdr_row = None
    for r in range(min(8, len(df))):
        yc = _find_year_columns(list(df.iloc[r]))
        if {2030, 2040}.issubset(yc.keys()):
            year_cols, hdr_row = yc, r
            break
    if not year_cols:
        raise ValueError("Fuel price sheet: could not locate year header row")
    col = year_cols[year]
    fuel_price = {}
    co2_price = None
    label_col = 2  # column carrying the short fuel label (col index 2 in NT sheet)
    for r in range(hdr_row + 1, len(df)):
        label = df.iloc[r, label_col]
        if not isinstance(label, str) or not label.strip():
            continue
        val = pd.to_numeric(df.iloc[r, col], errors="coerce")
        if pd.isna(val):
            continue
        key = label.strip()
        if key.lower().startswith("co2 price"):
            co2_price = float(val)
        else:
            fuel_price[key] = float(val)
    if co2_price is None:
        raise ValueError("Fuel price sheet: CO2 price row not found")
    config.note_assumption(
        "Fuel prices read from TYNDP2026Scenarios_Fuel_CO2_Prices.xlsx 'NT' sheet (EUR/net GJ); "
        "CO2 price seeded from same sheet (EUR/ton).")
    return {"fuel_price_eur_per_gj": fuel_price, "co2_price_eur_per_t": co2_price}


def load_co2_emission_factors(year: int) -> dict:
    """From CO2_emission_factors_in_TYNDP2026.xlsx -> {(Fuel,Type): kg/net GJ} for NT{year}."""
    df = pd.read_excel(config.CO2_FACTORS, sheet_name="CO2 emission factor", header=None)
    # header rows: r1 labels (Fuel/Type), r2 has NT2030..NT2050 column tags
    tag = f"NT{year}"
    col = None
    fuel_c = type_c = None
    for r in range(0, 6):
        for c in range(0, df.shape[1]):
            v = df.iloc[r, c]
            if isinstance(v, str) and v.strip() == tag:
                col = c
            if isinstance(v, str) and v.strip().lower() == "fuel":
                fuel_c = c
            if isinstance(v, str) and v.strip().lower() == "type":
                type_c = c
    if col is None or fuel_c is None or type_c is None:
        raise ValueError("CO2 factor sheet: could not locate columns")
    factors = {}
    for r in range(0, len(df)):
        fuel = df.iloc[r, fuel_c]
        typ = df.iloc[r, type_c]
        val = pd.to_numeric(df.iloc[r, col], errors="coerce")
        if isinstance(fuel, str) and fuel.strip() and not pd.isna(val):
            factors[(fuel.strip(), str(typ).strip())] = float(val)
    config.note_assumption(
        f"CO2 emission factors read from CO2_emission_factors_in_TYNDP2026.xlsx column '{tag}' (kg/net GJ).")
    return factors


def load_common_data() -> dict:
    """From PEMMDB_CommonData.xlsx -> {(Fuel,Type): {efficiency, co2_factor, vom}}.

    Standard efficiency (fraction), CO2 emission factor (kg/net GJ), Variable O&M (EUR/MWh).
    """
    df = pd.read_excel(config.COMMON_DATA, sheet_name="Common Data", header=None)
    # locate header row containing 'Fuel','Type','Standard efficiency', 'Variable O&M cost'
    hdr = None
    for r in range(0, 10):
        rowvals = [str(x).strip().lower() for x in list(df.iloc[r])]
        if "fuel" in rowvals and "type" in rowvals:
            hdr = r
            break
    if hdr is None:
        raise ValueError("CommonData: header row not found")
    cols = {str(df.iloc[hdr, c]).strip().lower(): c for c in range(df.shape[1])
            if isinstance(df.iloc[hdr, c], str)}
    def findcol(substr):
        for k, c in cols.items():
            if substr in k:
                return c
        return None
    fuel_c = cols.get("fuel"); type_c = cols.get("type")
    eff_c = findcol("standard efficiency")
    vom_c = findcol("variable o&m")
    co2_c = findcol("co2 emission factor")
    out = {}
    for r in range(hdr + 1, len(df)):
        fuel = df.iloc[r, fuel_c]
        if not isinstance(fuel, str) or not fuel.strip():
            continue
        # The sheet holds a SECOND table ("Unavailability") below this one that
        # reuses the same (Fuel,Type) keys -> stop at its header to avoid overwrite.
        if fuel.strip().lower() in ("fuel", "category #"):
            break
        typ = str(df.iloc[r, type_c]).strip()
        eff = pd.to_numeric(df.iloc[r, eff_c], errors="coerce") if eff_c is not None else None
        vom = pd.to_numeric(df.iloc[r, vom_c], errors="coerce") if vom_c is not None else None
        co2 = pd.to_numeric(df.iloc[r, co2_c], errors="coerce") if co2_c is not None else None
        out[(fuel.strip(), typ)] = {
            "efficiency": None if pd.isna(eff) else float(eff),
            "vom": None if vom is None or pd.isna(vom) else float(vom),
            "co2_factor": None if co2 is None or pd.isna(co2) else float(co2),
        }
    config.note_assumption(
        "Standard efficiency & Variable O&M read from PEMMDB_CommonData.xlsx by (Fuel,Type).")
    return out


def load_ev_flex_share(year: int) -> dict:
    """From EV_FLEX_SHARE.xlsx -> {node: flexible_fraction} for the given year.

    'EV_flex_share' is the % of the passenger-EV fleet on FLEXIBLE (optimised) charging; the
    remainder is the fixed share that the EV_FIXED time-series files contain. Used to gross the
    fixed series up to the full fleet (flex/(1-flex)) while demand response is not modelled.
    Columns are located by text (Node / YEAR / EV_flex_share), never by position.
    """
    df = pd.read_excel(config.EV_FLEX_SHARE, sheet_name="EV_FLEX_SHARE")
    cols = {str(c).strip().lower(): c for c in df.columns}
    c_node, c_year, c_flex = cols.get("node"), cols.get("year"), cols.get("ev_flex_share")
    if c_node is None or c_year is None or c_flex is None:
        raise ValueError("EV_FLEX_SHARE: expected columns Node / YEAR / EV_flex_share not found")
    out = {}
    for _, r in df.iterrows():
        if int(pd.to_numeric(r[c_year], errors="coerce") or 0) != year:
            continue
        f = pd.to_numeric(r[c_flex], errors="coerce")
        if pd.isna(f):
            continue
        out[str(r[c_node]).strip()] = float(f) / 100.0
    config.note_assumption(
        "EV flexible share read from EV_FLEX_SHARE.xlsx ('EV_flex_share', %) per node/year.")
    return out


# fuel-label bridge: PEMMDB 'Fuel' -> price-sheet label. Lignite groups collapsed.
FUEL_PRICE_LABEL = {
    "Nuclear": "Nuclear",
    "Hard coal": "Hard coal",
    "Lignite": "Lignite G2",   # DE/SK/RS group; only DE has lignite in North Sea scope
    "Gas": "Gas",              # blended gas price (Natural Gas + biomethane + e-methane)
    "Light oil": "Light oil",
    "Heavy oil": "Heavy oil",
    "Oil shale": "Oil shale",
    "Hydrogen": "Hydrogen",
}
