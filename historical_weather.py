"""Historical weather year on the TYNDP 2026 system, from TYNDP 2024 data (switch: config.HISTORICAL_WEATHER_YEAR).

The TYNDP 2026 files carry only climate-model projections (3 weather columns for demand and heat, 30 for wind,
solar and hydro). TYNDP 2024 ships historical years 1982-2016 for every input (wind/solar to 2019, hydro to 2017,
demand of 12 zones to 2016, Northern Ireland to 2015). This module replaces the
weather-dependent series of a 2026 build by one historical year and keeps the 2026 levels:

  wind, solar     2024 capacity factor of the weather year x k, capped at 1. k makes the capped mean over all 2024
                  years equal to the mean over all populated 2026 columns (per zone and technology).
  hydro inflows   2024 daily / weekly inflow of the weather year x (2026 mean annual inflow / 2024 mean annual).
  electricity     2026 mean of the populated columns + the weather year's deviation of the 2024 National Trends
  demand          demand from its all-years mean, x (2026 / 2024 annual energy). The 2026 daily and weekly shape is
  (market and     kept: the 2024 one belongs to an older demand mix (daily peak at 13:00 in NL and 21:00 in FR,
  prosumer files) against 17:00 and 18:00 in the 2026 files).
  heat demand     2026 mean of the populated columns x a fitted daily factor. 2024 heat demand exists for 1995,
  (hybrid heat    2008 and 2009 only. Per country and calendar month, the daily deviation of heat from its 3-year
  pumps)          mean is regressed on the daily deviation of the 2024 National Trends electricity demand. The fit
                  gives the daily heat of every 2024 year; each 2026 day is multiplied by the ratio of the weather
                  year's fitted heat to the mean fitted heat of all 2024 years on that day (capped at 0-3, then
                  levelled), so that the average over all weather years is the 2026 level on every day. Relative,
                  not additive: 2026 heat is up to 22 times the 2024 heat (ES), and an added, scaled deviation
                  turned the noise of small 2024 series into spikes.
  unchanged       hydrogen and synthetic-fuel demand, EV profiles, demand response, other RES / non-RES, exchanges,
                  hydro level bounds, heat-pump COP: the same in every 2026 weather column (or an annual mean).

Zones without 2024 data: NOS1-3 take NOS0. Other wind and solar zones (the offshore hubs among them) take the 2024
series of the 2026 zone of the same technology whose 2026 series correlates best with theirs. Anything else keeps
its 2026 series. Dutch solar takes the Dutch series of Renewables.ninja for the same year (FROM_NINJA below says
why). 2024 horizon used: 2030 for 2030; 2040 for 2035, 2040 and 2050. For 2035 the 2040-horizon wind shapes sit closer to the 2026 profiles: the
2030-horizon ones have lower capacity factors, need a larger k and then sit at the cap of 1 in about 20 % of the
hours in several North Sea zones. Every substitution is listed in historical_weather_report.csv in the output folder,
the heat fit in historical_weather_heat_fit.csv.
"""
from __future__ import annotations
import re
import numpy as np
import pandas as pd
import openpyxl
import config, common

HOURS = 8760
SRC_HORIZON = {2030: 2030, 2035: 2040, 2040: 2040, 2050: 2040}
ZONE_ALIAS = {"NOS1": "NOS0", "NOS2": "NOS0", "NOS3": "NOS0"}
# Series taken from Renewables.ninja instead of TYNDP 2024. The Dutch solar file of TYNDP 2024 has a ceiling: flat at
# 0.42-0.46 of capacity in the 2030 file, 0.35-0.39 in the 2040 file and 0.29-0.32 in the 2050 file (one level per
# year, about 350 / 790 / 1,390 hours a year exactly on it; the files are identical in 83-85 % of the hours). Its
# energy is plausible (889 / 831 / 758 full-load hours), so it reads as an assumed feed-in limit, not an error; but
# TYNDP 2026 has no such limit and the output above the ceiling is not in the TYNDP 2024 data. Scaled to the TYNDP 2026 mean, the Dutch ninja series has
# the distribution of the Dutch TYNDP 2026 utility profile (p95 0.53, p99 0.64, 567 against 574 hours a year above
# half of capacity) and follows the Dutch TYNDP 2024 series where that is not cut (hourly correlation 0.92).
FROM_NINJA = {("Solar_Photovoltaic", "NL00"), ("Solar_Rooftop", "NL00")}
HEAT_FIT_YEARS = (1995, 2008, 2009)
_PECD24_NAMES = {"Wind_Onshore": ["Wind_Onshore"], "Wind_Offshore": ["Wind_Offshore"],
                 "Solar_Photovoltaic": ["LFSolarPVUtility", "LFSolarPV"],
                 "Solar_Rooftop": ["LFSolarPVRooftop", "LFSolarPV"]}
_HYDRO_SHEET = {"HRR": "Run of River - Year Dependent", "HRI": "Reservoir - Year Dependent",
                "HOL": "PS Open - Year Dependent", "HPI": "Pondage - Year Dependent"}
_REPORT: list[dict] = []
_HEAT_FIT: list[dict] = []
_CACHE: dict = {}


def reset_run() -> None:
    """Clear per-run historical sources and reports before assembling another case."""
    for key, value in _CACHE.items():
        if key[0] == "wb":
            value.close()
    _CACHE.clear()
    _REPORT.clear()
    _HEAT_FIT.clear()


def _wy() -> int:
    return int(config.HISTORICAL_WEATHER_YEAR)


def _src() -> int:
    return SRC_HORIZON[config.SELECTED_YEAR]


def _populated(data: pd.DataFrame, labels: pd.Series) -> pd.DataFrame:
    """The populated 2026 weather columns (WS###) of a table, numeric."""
    cols = [c for c in data.columns if re.fullmatch(r"WS\d{3}", str(labels[c]).strip())]
    b = data[cols].apply(pd.to_numeric, errors="coerce")
    keep = [c for c in cols if b[c].notna().mean() > 0.9 and b[c].abs().sum() > 0]
    return b[keep].fillna(0.0)


def _year_columns(header) -> dict[int, int]:
    out = {}
    for j, v in enumerate(header):
        t = str(v).strip()
        if re.fullmatch(r"(19|20)\d\d(\.0)?", t):
            out[int(float(t))] = j
    return out


def _keep_populated(t: pd.DataFrame) -> pd.DataFrame | None:
    t = t.apply(pd.to_numeric, errors="coerce")
    t = t.loc[:, (t.notna().mean() > 0.9) & (t.abs().sum() > 0)].fillna(0.0)
    return t if t.shape[1] else None


def _xlsx_years(path, sheet) -> pd.DataFrame | None:
    """Hourly table (8760 x populated years) of a TYNDP 2024 demand sheet, or None. Reading the 260 MB National
    Trends workbook takes under a minute per build, so nothing is cached on disk."""
    key = ("xlsx", str(path), sheet)
    if key in _CACHE:
        return _CACHE[key]
    out = None
    if path.exists():
        wkey = ("wb", str(path))
        if wkey not in _CACHE:
            _CACHE[wkey] = openpyxl.load_workbook(path, read_only=True)
        wb = _CACHE[wkey]
        if sheet in wb.sheetnames:
            rows, ycols = [], None
            for row in wb[sheet].iter_rows(values_only=True):
                if ycols is None:
                    if row and str(row[0]).strip() == "Date":
                        ycols = _year_columns(row)
                    continue
                rows.append([row[j] if j < len(row) else None for j in ycols.values()])
                if len(rows) >= HOURS:
                    break
            if ycols and len(rows) == HOURS:
                out = _keep_populated(pd.DataFrame(rows, columns=list(ycols)))
    _CACHE[key] = out
    return out


def _nt_electricity(zone) -> pd.DataFrame | None:
    p = (config.HISTORICAL_DEMAND_ROOT / "NT" / "Electricity demand profiles"
         / f"{_src()}_National Trends.xlsx")
    return _xlsx_years(p, zone)


def _csv_years(path) -> pd.DataFrame | None:
    key = ("csv", str(path))
    if key not in _CACHE:
        raw = pd.read_csv(path, header=None, low_memory=False)
        r = next((i for i in range(min(20, len(raw))) if str(raw.iloc[i, 0]).strip() == "Date"), None)
        out = None
        if r is not None:
            ycols = _year_columns(raw.iloc[r])
            body = raw.iloc[r + 1:r + 1 + HOURS, list(ycols.values())].reset_index(drop=True)
            body.columns = list(ycols)
            out = _keep_populated(body) if len(body) == HOURS else None
        _CACHE[key] = out
    return _CACHE[key]


def _pecd24(tech, zone) -> tuple[pd.DataFrame, str] | None:
    """2024 PECD capacity factors (8760 x years) for a 2026 technology and zone, with the file's technology name."""
    d = config.HISTORICAL_PECD_ROOT / str(_src())
    for name in _PECD24_NAMES.get(tech, []):
        hits = sorted(d.glob(f"PECD_{name}_{_src()}_{zone}_edition*.csv"))
        if hits:
            t = _csv_years(hits[0])
            if t is not None:
                return t, name
    return None


def _ninja_nl() -> pd.DataFrame:
    """Dutch PV capacity factors (8760 x years 1982-2019) from the Renewables.ninja file, on the clock of the TYNDP
    2024 files. Mean of the file's columns (provinces, or the one national column). Each hour is the mean of that hour
    and the one before it: the ninja daily curve sits half an hour earlier than the TYNDP 2024 one.
    Remove February 29 to match the TYNDP 8760-hour calendar. Where a preceding hour is unavailable,
    retain the original value instead of discarding the year."""
    key = ("ninja", str(config.NINJA_PV_NL))
    if key not in _CACHE:
        with open(config.NINJA_PV_NL) as f:
            skip = next(i for i, line in enumerate(f) if line.startswith("time"))
        v = pd.read_csv(config.NINJA_PV_NL, skiprows=skip, index_col=0, parse_dates=True)
        v = v.apply(pd.to_numeric, errors="coerce").mean(axis=1)
        v = ((v + v.shift(1)) / 2).fillna(v)
        v = v[~((v.index.month == 2) & (v.index.day == 29))]
        years = {y: v[v.index.year == y].to_numpy()[:HOURS] for y in range(1982, 2020)}
        _CACHE[key] = pd.DataFrame({y: x for y, x in years.items() if len(x) == HOURS and not np.isnan(x).any()})
    return _CACHE[key]


def _series24(tech, zone) -> tuple[pd.DataFrame, str] | None:
    """Historical capacity factors (8760 x years) for a 2026 technology and zone, with the name of the source."""
    if (tech, zone) in FROM_NINJA:
        return _ninja_nl(), "Renewables.ninja PV"
    found = _pecd24(tech, zone)
    return None if found is None else (found[0], f"TYNDP 2024 PECD {found[1]}")


def _parse_pecd26(name) -> tuple[str, str] | None:
    """(technology, zone) of a 2026 PECD file name."""
    m = re.fullmatch(r"(\w+?)(?:_OFF)?_CapacityFactors_Wind_(Onshore|Offshore)_\d{4}\.csv", name)
    if m:
        return f"Wind_{m.group(2)}", m.group(1)
    m = re.fullmatch(r"Solar PV (Utility|Rooftop) (\w+)\.csv", name)
    if m:
        return ("Solar_Photovoltaic" if m.group(1) == "Utility" else "Solar_Rooftop"), m.group(2)
    return None


def _central_cf26(path) -> np.ndarray | None:
    """The 2026 series of a PECD file at the build's own weather column (the pipeline's selection)."""
    key = ("cf26", str(path))
    if key not in _CACHE:
        df = pd.read_csv(path, header=None)
        r = next((i for i in range(min(20, len(df))) if str(df.iloc[i, 0]).strip().lower() == "date"), None)
        out = None
        if r is not None:
            data = df.iloc[r + 1:].reset_index(drop=True)
            col = common.select_weather_column(data, df.iloc[r])
            if col is not None:
                out = pd.to_numeric(data[col], errors="coerce").fillna(0.0).to_numpy()[:HOURS]
        _CACHE[key] = out
    return _CACHE[key]


def _proxy_zone(tech, zone, s26, year_dir) -> tuple[str, float] | None:
    """The 2026 zone of the same technology, with a historical series, whose 2026 series correlates best with s26."""
    best = None
    for f in sorted(year_dir.iterdir()):
        parsed = _parse_pecd26(f.name)
        if not parsed or parsed[0] != tech or parsed[1] == zone:
            continue
        if _series24(tech, ZONE_ALIAS.get(parsed[1], parsed[1])) is None:
            continue
        c = _central_cf26(f)
        if c is None or len(c) != HOURS or c.std() == 0 or s26.std() == 0:
            continue
        r = float(np.corrcoef(s26, c)[0, 1])
        if best is None or r > best[1]:
            best = (parsed[1], r)
    return best


def _scale_capped(x: np.ndarray, target: float) -> float:
    """k such that mean(min(k x, 1)) = target (bisection; x over all 2024 years)."""
    lo, hi = 0.0, 10.0
    for _ in range(60):
        k = (lo + hi) / 2
        if np.minimum(x * k, 1.0).mean() < target:
            lo = k
        else:
            hi = k
    return (lo + hi) / 2


def vre(path, data, labels, s26: pd.Series) -> pd.Series:
    """Wind or solar capacity factor of the weather year for one 2026 PECD file."""
    parsed = _parse_pecd26(path.name)
    if parsed is None:
        _REPORT.append(dict(family="vre", item=path.name, source="kept 2026", note="file name not recognised"))
        return s26
    tech, zone = parsed
    projected = _populated(data, labels).iloc[:HOURS].clip(0.0, 1.0)
    if projected.empty:
        _REPORT.append(dict(family=tech, item=zone, source="kept 2026",
                            note="no sufficiently populated 2026 weather series for calibration"))
        return s26
    target = float(projected.mean().mean())
    src_zone, note = ZONE_ALIAS.get(zone, zone), ""
    found = _series24(tech, src_zone)
    if found is None:
        p = _proxy_zone(tech, zone, s26.to_numpy(), path.parent)
        if p is None:
            _REPORT.append(dict(family=tech, item=zone, source="kept 2026", note="no 2024 series and no proxy"))
            return s26
        src_zone, note = p[0], f"no 2024 series for {zone}; proxy by 2026 correlation {p[1]:.2f}"
        found = _series24(tech, ZONE_ALIAS.get(src_zone, src_zone))
    t24, name24 = found
    if _wy() not in t24.columns:
        _REPORT.append(dict(family=tech, item=zone, source="kept 2026", note=f"{_wy()} not in {name24} {src_zone}"))
        return s26
    if (tech, ZONE_ALIAS.get(src_zone, src_zone)) in FROM_NINJA:
        note = (note + "; " if note else "") + "TYNDP 2024 solar file of NL00 not used: its top is cut off"
    k = _scale_capped(t24.to_numpy(), target)
    out = pd.Series(np.minimum(t24[_wy()].to_numpy()[:HOURS] * k, 1.0))
    _REPORT.append(dict(family=tech, item=zone, source=f"{name24} {src_zone} {_wy()}",
                        k=k, mean_2026=target, mean_2024_all_years=float(t24.to_numpy().mean()),
                        mean_result=float(out.mean()), note=note))
    return out


def _hydro24(zone, code) -> pd.DataFrame | None:
    """2024 inflow (periods x years) of one zone and hydro type, or None."""
    key = ("hydro", zone, code)
    if key not in _CACHE:
        out = None
        path = config.HISTORICAL_HYDRO_ROOT / str(_src()) / f"PEMMDB_{zone}_Hydro_Inflows_{_src()}.xlsx"
        if path.exists() and code in _HYDRO_SHEET:
            d = pd.read_excel(path, _HYDRO_SHEET[code], header=None)
            r = next((i for i in range(min(6, len(d))) if str(d.iloc[i, 0]).strip() == "Variable"), None)
            if r is not None:
                ycols = _year_columns(d.iloc[r])
                body = d.iloc[r + 1:]
                body = body[body[1].astype(str).str.strip() == "INFLOW"][list(ycols.values())].reset_index(drop=True)
                body.columns = list(ycols)
                body = body.apply(pd.to_numeric, errors="coerce").fillna(0.0)
                out = body if body.to_numpy().sum() > 0 else None
        _CACHE[key] = out
    return _CACHE[key]


def hydro(node, code, data, labels, vals26: np.ndarray) -> np.ndarray:
    """Daily or weekly inflow of the weather year for one 2026 hydro inflow file, in 2026 units."""
    n = len(vals26)
    zone = ZONE_ALIAS.get(node, node)
    t24 = _hydro24(zone, code)
    if t24 is None or _wy() not in t24.columns:
        _REPORT.append(dict(family=f"hydro {code}", item=node, source="kept 2026",
                            note=f"no 2024 {_HYDRO_SHEET.get(code, code)} inflow for {zone} in {_wy()}"))
        return vals26
    t24 = t24.iloc[:n]
    projected = _populated(data, labels).iloc[:n]
    historical_mean = float(t24.sum().mean())
    if projected.empty or not np.isfinite(historical_mean) or historical_mean <= 0:
        _REPORT.append(dict(family=f"hydro {code}", item=node, source="kept 2026",
                            note="insufficient projected or historical inflow for calibration"))
        return vals26
    target = float(projected.sum().mean())
    k = target / historical_mean
    v = t24[_wy()].to_numpy() * k
    if len(v) < n:
        v = np.concatenate([v, np.full(n - len(v), v[-1])])
    _REPORT.append(dict(family=f"hydro {code}", item=node, source=f"TYNDP 2024 {_HYDRO_SHEET[code]} {zone} {_wy()}",
                        k=k, mean_2026=target, mean_2024_all_years=float(t24.sum().mean()), mean_result=float(v.sum()),
                        note="annual inflow" + ("" if zone == node else f"; {zone} shape")))
    return v


def demand(path, sheet, data, labels, s26: pd.Series) -> pd.Series:
    """Electricity demand (market or prosumer file) of the weather year: 2026 mean + scaled 2024 weather deviation."""
    if not path.name.startswith(("ELECTRICITY_MARKET", "ELECTRICITY_PROSUMER")) or "BEHIND" in path.name:
        return s26
    cols26 = _populated(data, labels).iloc[:HOURS]
    if cols26.empty:
        _REPORT.append(dict(family="electricity demand", item=f"{sheet} ({path.stem})",
                            source="kept 2026", note="no sufficiently populated 2026 weather series for calibration"))
        return s26
    mean26 = cols26.mean(axis=1).to_numpy()
    zone = ZONE_ALIAS.get(sheet, sheet)
    t24 = _nt_electricity(zone)
    if t24 is None or _wy() not in t24.columns:
        _REPORT.append(dict(family="electricity demand", item=f"{sheet} ({path.stem})", source="kept 2026",
                            note=f"no 2024 National Trends {_src()} series for {zone} in {_wy()}"))
        return s26
    clim = t24.mean(axis=1).to_numpy()
    s = mean26.sum() / clim.sum()
    out = np.maximum(mean26 + s * (t24[_wy()].to_numpy() - clim), 0.0)
    _REPORT.append(dict(family="electricity demand", item=f"{sheet} ({path.stem})",
                        source=f"TYNDP 2024 NT {_src()} {zone} {_wy()} minus {len(t24.columns)}-year mean", k=s,
                        mean_2026=float(mean26.sum()), mean_2024_all_years=float(clim.sum()),
                        mean_result=float(out.sum()), note="annual MWh; 2026 mean + scaled deviation"))
    return pd.Series(out)


def _heat_fit(zone) -> dict | None:
    """Monthly regression of daily heat deviation on daily electricity deviation (2024 data, 1995/2008/2009)."""
    key = ("heatfit", zone)
    if key in _CACHE:
        return _CACHE[key]
    h, src = None, None
    for sc in ("DE", "GA"):
        p = config.HISTORICAL_DEMAND_ROOT / sc / str(_src()) / f"CH4 HEAT DEMAND {sc} {_src()}.xlsx"
        h = _xlsx_years(p, zone)
        if h is not None and all(y in h.columns for y in HEAT_FIT_YEARS):
            src = f"TYNDP 2024 {sc} {_src()} CH4 heat {zone}"
            break
        h = None
    e = _nt_electricity(zone)
    if h is None or e is None or not all(y in e.columns for y in (*HEAT_FIT_YEARS, _wy())):
        _CACHE[key] = None
        return None
    daily = lambda s: s.to_numpy()[:HOURS].reshape(365, 24).sum(1)
    H = np.column_stack([daily(h[y]) for y in HEAT_FIT_YEARS])
    E = np.column_stack([daily(e[y]) for y in HEAT_FIT_YEARS])
    month = pd.date_range("2018-01-01", periods=365, freq="D").month.to_numpy()

    def fit(cols):
        dH = H[:, cols] - H[:, cols].mean(1, keepdims=True)
        dE = E[:, cols] - E[:, cols].mean(1, keepdims=True)
        b = np.zeros(13)
        for m in range(1, 13):
            sel = month == m
            den = float((dE[sel] ** 2).sum())
            b[m] = float((dH[sel] * dE[sel]).sum()) / den if den > 0 else 0.0
        return b

    # leave one year out: fit on two years, predict the third
    for i, y in enumerate(HEAT_FIT_YEARS):
        rest = [j for j in range(3) if j != i]
        base = H[:, rest].mean(1)
        pred = base + fit(rest)[month] * (E[:, i] - E[:, rest].mean(1))
        act = H[:, i]
        ss = ((act - act.mean()) ** 2).sum()
        _HEAT_FIT.append(dict(zone=zone, held_out=y, r2_daily_fit=1 - ((act - pred) ** 2).sum() / ss,
                              r2_daily_mean_only=1 - ((act - base) ** 2).sum() / ss,
                              annual_error_pct=100 * (pred.sum() / act.sum() - 1),
                              peak_day_error_pct=100 * (pred.max() / act.max() - 1)))
    b = fit([0, 1, 2])
    # Daily factor of every 2024 year: its fitted heat over the mean fitted heat of all years, capped at 0-3, then
    # levelled so that the factor averages exactly 1 over the years on every day. The weather year is thus measured
    # against the long run, not against the three fit years, which are not an average winter (measured against them,
    # Dutch heat averaged 6 % above the 2026 level over 1982-2016, Spanish 7 %, Belgian 2 %). Days without 2024 heat
    # keep the 2026 value.
    years = list(e.columns)
    h_bar = H.mean(1)
    E_all = np.column_stack([daily(e[y]) for y in years])
    fitted = np.maximum(h_bar[:, None] + b[month][:, None] * (E_all - E.mean(1)[:, None]), 0.0)
    ok = (h_bar > 0) & (fitted.mean(1) > 0)
    ratio = np.ones_like(fitted)
    ratio[ok] = (fitted[ok] / fitted[ok].mean(1, keepdims=True)).clip(0.0, 3.0)
    capped = int((ratio[:, years.index(_wy())] >= 3.0).sum())
    ratio[ok] /= ratio[ok].mean(1, keepdims=True)
    out = dict(source=src, ratio=ratio[:, years.index(_wy())], capped=capped, n_years=len(years),
               h_annual_mean=float(H.sum(0).mean()), b_jan=b[1], b_jul=b[7])
    _CACHE[key] = out
    return out


def heat(node, seg, path, sheet, s26: pd.Series, read_table) -> pd.Series:
    """Hybrid-heat-pump heat demand of the weather year: 2026 mean x fitted daily factor."""
    data, labels, _ = read_table(path, sheet)
    cols26 = _populated(data, labels).iloc[:HOURS] if data is not None else pd.DataFrame()
    if cols26.empty:
        _REPORT.append(dict(family="heat demand", item=f"{node}_{seg}", source="kept 2026",
                            note="no sufficiently populated 2026 weather series for calibration"))
        return s26
    mean26 = cols26.mean(axis=1).to_numpy()
    zone = ZONE_ALIAS.get(node, node)
    f = _heat_fit(zone)
    if f is None:
        _REPORT.append(dict(family="heat demand", item=f"{node}_{seg}", source="kept 2026",
                            note=f"no 2024 heat for {HEAT_FIT_YEARS} or electricity for {zone}"))
        return s26
    ratio, capped = f["ratio"], f["capped"]
    out = mean26 * np.repeat(ratio, 24)
    _REPORT.append(dict(family="heat demand", item=f"{node}_{seg}",
                        source=f"{f['source']} fit on {HEAT_FIT_YEARS}, NT {_src()} electricity {_wy()} against "
                               f"the mean of {f['n_years']} years",
                        k=float(out.sum() / mean26.sum()), mean_2026=float(mean26.sum()),
                        mean_2024_all_years=f["h_annual_mean"], mean_result=float(out.sum()),
                        note=f"annual GJ; k = result / 2026 mean; peak hour {out.max() / mean26.max():.2f} x 2026 mean "
                             f"peak; daily factor {ratio.min():.2f}-{ratio.max():.2f}, {capped} days capped at 3 before levelling; "
                             f"slope heat/electricity Jan {f['b_jan']:.2f}, Jul {f['b_jul']:.2f}"))
    return pd.Series(out)


def write_report(out_dir) -> None:
    """Write the substitution list and the heat fit next to the input folder, and note the switch in the audit."""
    rep = pd.DataFrame(_REPORT)
    if rep.empty:
        rep = pd.DataFrame(columns=["family", "item", "source", "note"])
    rep.to_csv(out_dir / "historical_weather_report.csv", index=False)
    if _HEAT_FIT:
        pd.DataFrame(_HEAT_FIT).drop_duplicates(["zone", "held_out"]).to_csv(
            out_dir / "historical_weather_heat_fit.csv", index=False)
    kept = rep[rep.source == "kept 2026"] if len(rep) else rep
    config.note_approximation(
        f"Historical weather {config.HISTORICAL_WEATHER_YEAR}: {len(rep) - len(kept)} series replaced from TYNDP "
        f"2024 at TYNDP 2026 levels, {len(kept)} kept from 2026 (no 2024 data); see historical_weather_report.csv.")
