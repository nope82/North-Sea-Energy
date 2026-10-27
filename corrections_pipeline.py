"""Corrections from the 2026-10 price-formation review, applied to the assembled Tulipa frames.

Each function is switched by config (see the "price-formation review corrections" block there) and does
nothing at the default. They reproduce, inside the pipeline, the input-folder edits that were built and
solved in the review (review/experiments/<ID>/CHANGES.md); the review's regression test
(review/scripts/p4j_compare.py) checks that a pipeline build equals the solved folder.

  refine_hubs            [M2 refinement]  hub electrolysers on their hub bus; cable-less hubs as own buses
  outage_profiles        [M1 / M1s]       availability profile per PEMMDB Thermal asset, flat or seasonal
  storage_charge_cost    [D1]             cost on every consumer -> storage charging flow
  to_tulipa_023          (export)         TulipaEnergyModel 0.23 input schema
"""
from __future__ import annotations

import glob
import re
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd

import config

_MONTH_DAYS = [31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]
ASSET_TABLES = ["asset", "asset_milestone", "asset_both", "asset_commission"]
FLOW_TABLES_NT = ["flow", "flow_milestone", "flow_commission"]          # a non-transport flow has no flow_both row


def apply(frames: dict, supply: pd.DataFrame, year: int) -> None:
    """Run every switched correction, in the order the review applied them."""
    if getattr(config, "ENABLE_HUB_REFINEMENT", False):
        refine_hubs(frames, year)
    if getattr(config, "OUTAGE_DERATING", "none") != "none":
        outage_profiles(frames, supply, year, config.OUTAGE_DERATING)
    if float(getattr(config, "STORAGE_CHARGE_COST_EUR_MWH", 0.0) or 0.0) > 0:
        storage_charge_cost(frames, float(config.STORAGE_CHARGE_COST_EUR_MWH))


# ------------------------------------------------------------------------------------------ [M2 refinement]
def _hub_codes(year: int) -> set[str]:
    files = glob.glob(str(config.PEMMDB_DIR / str(year) / f"PEMMDB_*_OFF_*_{year}.xlsx"))
    if not files:
        raise SystemExit(f"ENABLE_HUB_REFINEMENT: no PEMMDB offshore node files for {year} — STOP.")
    return {re.search(r"PEMMDB_(\w+?)_OFF_", Path(f).name).group(1) for f in files}


def _offshore_grid_rows(year: int) -> list[tuple[str, str, float, float]]:
    import crossborder_pipeline as xb
    rg = xb._read_reference_grid(config.LINE_DIR / "ReferenceGrid_Electricity.xlsx", year)
    out = []
    for _, r in rg.iterrows():
        b = r["border"]
        if not isinstance(b, str) or "_OFF" not in b or "-" not in b:
            continue
        a, _, c = b.partition("-")
        num = lambda v: float(v) if pd.notna(pd.to_numeric(v, errors="coerce")) else 0.0
        out.append((a.strip().replace("_OFF", ""), c.strip().replace("_OFF", ""), num(r["dir1"]), num(r["dir2"])))
    return out


def refine_hubs(frames: dict, year: int) -> None:
    """(a) every offshore hub electrolyser <host>_Electrolyser_<hub> draws from <hub>_E_Demand_<year> instead of its
    host's node; (b) a hub with folded wind and/or such an electrolyser, no bus, and no cable with capacity in
    ReferenceGrid_Electricity Year_<year> becomes a zero-demand bus encoded like the pipeline's hub buses, its wind
    renamed <hub>_Wind_Offshore on that bus. A hub with no bus but a cable is left as built and logged."""
    if getattr(config, "OFFSHORE_HUB_MODE", "radial") != "hub":
        raise SystemExit("ENABLE_HUB_REFINEMENT needs OFFSHORE_HUB_MODE = 'hub' — STOP.")
    hubs = _hub_codes(year)
    grid = _offshore_grid_rows(year)
    bus = lambda n: f"{n}_E_Demand_{year}"
    A = frames["asset"]
    atype = dict(zip(A.asset, A.type))
    e_nodes = {a[: -len(f"_E_Demand_{year}")] for a, t in atype.items() if t == "consumer" and a.endswith(f"_E_Demand_{year}")}
    hub_buses = sorted(e_nodes & hubs)
    F = frames["flow"]
    folded, hub_ely, odd = {}, {}, []
    for a, t in atype.items():
        m = re.fullmatch(r"([A-Za-z0-9]+)_Wind_Offshore_([A-Za-z0-9]+)", a)
        if m and m.group(2) in hubs and t == "producer":
            assert m.group(2) not in folded, f"two folded wind assets for hub {m.group(2)}"
            folded[m.group(2)] = dict(asset=a, host=m.group(1))
        m = re.fullmatch(r"([A-Za-z0-9]+)_Electrolyser_([A-Za-z0-9]+?)(?:_(\w+))?", a)
        if m and m.group(2) in hubs and t == "conversion":
            # grid-type (no suffix) and dedicated/shared-RES hub electrolysers all sit at the hub. A dedicated-RES one
            # left on the host strands the hub's wind when the hub has no cable (NL0R 2050, found 2026-10-19).
            if m.group(3) and m.group(3) not in ("DedicatedRES", "SharedRES"):
                odd.append(a)
                continue
            fin = F[F.to_asset == a]
            assert len(fin) == 1 and fin.from_asset.iloc[0] == bus(m.group(1)), f"{a}: unexpected input flow {fin.from_asset.tolist()}"
            hub_ely.setdefault(m.group(2), []).append(dict(asset=a, host=m.group(1)))
    assert hub_buses, "hub mode built no hub bus to copy the encoding from"
    islands, left = {}, {}
    for hub in sorted((set(folded) | set(hub_ely)) - set(hub_buses)):
        hosts = ({folded[hub]["host"]} if hub in folded else set()) | {e["host"] for e in hub_ely.get(hub, [])}
        assert len(hosts) == 1, f"{hub}: wind and electrolyser on different hosts {hosts}"
        cables = [g for g in grid if hub in (g[0], g[1]) and max(g[2], g[3]) > 0]
        (left if cables else islands)[hub] = hosts.pop()
    # (b) new buses: copy a pipeline hub bus's rows; move the folded wind onto it under the hub-wind name
    tmpl = bus(hub_buses[0])
    renames = {}
    for hub in islands:
        for t in ASSET_TABLES:
            row = frames[t][frames[t].asset == tmpl].copy()
            assert len(row) == 1, (t, tmpl)
            row["asset"] = bus(hub)
            frames[t] = pd.concat([frames[t], row], ignore_index=True)
        if hub in folded:
            old, new, host_bus = folded[hub]["asset"], f"{hub}_Wind_Offshore", bus(islands[hub])
            assert new not in atype
            renames[old] = new
            for t in ASSET_TABLES:
                frames[t].loc[frames[t].asset == old, "asset"] = new
            ap = frames["assets_profiles"]
            ap.loc[ap.asset == old, "profile_name"] = ap.loc[ap.asset == old, "profile_name"].replace(old, new)
            ap.loc[ap.asset == old, "asset"] = new
            rp = frames["profiles_rep_periods"]
            rp.loc[rp.profile_name == old, "profile_name"] = new
            for t in FLOW_TABLES_NT:
                f = frames[t]
                sel = (f.from_asset == old) & (f.to_asset == host_bus)
                assert sel.sum() == 1, (t, old)
                f.loc[sel, "from_asset"] = new
                f.loc[sel, "to_asset"] = bus(hub)
    # (a) electrolyser input flows
    moved = []
    for hub, elys in sorted(hub_ely.items()):
        if hub in hub_buses or hub in islands:
            for e in elys:
                for t in FLOW_TABLES_NT:
                    f = frames[t]
                    sel = (f.from_asset == bus(e["host"])) & (f.to_asset == e["asset"])
                    assert sel.sum() == 1, (t, e)
                    f.loc[sel, "from_asset"] = bus(hub)
                moved.append(f"{e['asset']} -> {hub}")
    config.note_assumption(
        f"Hub refinement (review M2): {len(moved)} offshore hub electrolysers draw from their hub bus ({', '.join(moved)}); "
        f"{len(islands)} cable-less hubs made buses of their own ({', '.join(islands) or 'none'}; wind renamed "
        f"{', '.join(f'{o}->{n}' for o, n in renames.items()) or 'none'}).")
    if left or odd:
        config.note_approximation(
            f"Hub refinement left as built: hubs with a cable but no bus {sorted(left)}; "
            f"hub electrolysers of another kind {odd}.")


# ------------------------------------------------------------------------------------------ [M1 / M1s]
@lru_cache(maxsize=1)
def _class_defaults() -> dict:
    """PEMMDB_CommonData 'Unavailability' block: (fuel, type) -> forced % , planned days, winter %."""
    import openpyxl
    path = config.DATA_2026 / "PEMMDB_CommonData.xlsx"
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    R = [r for r in wb["Common Data"].iter_rows(values_only=True)]
    wb.close()
    h = next(i for i, r in enumerate(R) if any(isinstance(v, str) and v.strip() == "Unavailability" for v in r))
    assert R[h + 1][4] == "Forced outage" and R[h + 1][6] == "Planned outage" and R[h + 2][7] == "winter", R[h + 1:h + 3]
    out = {}
    for r in R[h + 4:]:
        if isinstance(r[2], str) and r[2].strip():
            out[(r[2].strip().lower(), str(r[3]).strip().lower())] = (float(r[4]) * 100.0, float(r[6]), float(r[7]) * 100.0)
    return out


def _winter_hours(months) -> np.ndarray:
    month_of_day = np.repeat(np.arange(1, 13), _MONTH_DAYS)
    return np.repeat(np.isin(month_of_day, list(months)), 24)


def outage_profiles(frames: dict, supply: pd.DataFrame, year: int, mode: str) -> None:
    """Availability profile on every asset built from a PEMMDB Thermal row (incl. biofuel and must-run splits):
    flat a = (1 - forced%) (1 - planned/365); seasonal a_w = (1 - forced%) (1 - planned w / D_w), a_s likewise with
    (1 - w) / D_s. Values from the asset's own PEMMDB row; CommonData class default for an empty cell."""
    th = supply[supply["pemmdb_sheet"].isin(["Thermal", "Thermal(MR)"])].copy()
    th = th[th.asset.isin(set(frames["asset"].asset))]
    ap = frames["assets_profiles"]
    have = set(ap.loc[ap.profile_type == "availability", "asset"])
    assert not (have & set(th.asset)), f"Thermal assets that already have an availability profile: {sorted(have & set(th.asset))[:5]}"
    D = None
    winter = _winter_hours(config.OUTAGE_WINTER_MONTHS)
    d_w = int(winter.sum() // 24)
    d_s = 365 - d_w
    rows_ap, values, names, n_default, clipped = [], [], [], 0, []
    for _, r in th.iterrows():
        fuel = str(r.get("host_fuel") if isinstance(r.get("host_fuel"), str) else r.get("fuel")).strip().lower()
        typ = str(r.get("fuel_type") or "-").strip().lower()
        f, p, w = (pd.to_numeric(r.get(k), errors="coerce") for k in ("forced_outage_pct", "planned_outage_days", "planned_winter_pct"))
        if pd.isna(f) or pd.isna(p) or (mode == "seasonal" and pd.isna(w)):
            D = D or _class_defaults()
            if (fuel, typ) not in D:
                raise SystemExit(f"OUTAGE_DERATING: {r.asset} has an empty unavailability cell and no CommonData class ({fuel}, {typ}) — STOP.")
            df_, dp_, dw_ = D[(fuel, typ)]
            f = df_ if pd.isna(f) else f
            p = dp_ if pd.isna(p) else p
            w = dw_ if pd.isna(w) else w
            n_default += 1
        f, p = float(f), float(p)
        if not (0 <= f <= 100 and 0 <= p <= 365):
            raise SystemExit(f"OUTAGE_DERATING: {r.asset} forced {f} %, planned {p} days out of domain — STOP.")
        if mode == "flat":
            v = np.full(8760, round((1 - f / 100.0) * (1 - p / 365.0), 6))
        else:
            w = float(w) / 100.0
            # numpy rounding, as the solved review folders (p4h_make_m1s.py); it differs from round() on exact ties
            a_w = float(np.round((1 - f / 100.0) * (1 - p * w / d_w), 6))
            a_s = float(np.round((1 - f / 100.0) * (1 - p * (1 - w) / d_s), 6))
            if not (0 < a_w <= 1 and 0 < a_s <= 1):
                raise SystemExit(f"OUTAGE_DERATING: {r.asset} seasonal availability {a_w}/{a_s} outside (0, 1] — STOP.")
            v = np.where(winter, a_w, a_s)
        if r.get("must_run") is True:
            # A must-run floor has no availability term in Tulipa: a floor above the unit's available capacity
            # in some hour is infeasible. PEMMDB can ask for both (e.g. FI00_Gas_CCGT_old_2 in 2030: obligated at
            # 49% all year, 97.5 planned-outage days almost all in summer). Rule: the floor never exceeds the
            # lowest availability. No asset in the solved 2035/2040 folders reaches it (highest 95%).
            A = frames["asset"]
            i = A.index[A.asset == r.asset]
            floor = float(pd.to_numeric(A.loc[i, "min_operating_point"]).iloc[0])
            if floor > float(v.min()) + 1e-12:
                A.loc[i, "min_operating_point"] = float(v.min())
                clipped.append(f"{r.asset} {floor:.4f}->{float(v.min()):.4f}")
        rows_ap.append(dict(asset=r.asset, commission_year=year, profile_name=r.asset, profile_type="availability"))
        names.append(r.asset)
        values.append(v)
    frames["assets_profiles"] = pd.concat([ap, pd.DataFrame(rows_ap)], ignore_index=True)
    rp = pd.DataFrame({"milestone_year": year, "profile_name": np.repeat(names, 8760), "rep_period": 1,
                       "timestep": np.tile(np.arange(1, 8761), len(names)), "value": np.concatenate(values)})
    frames["profiles_rep_periods"] = pd.concat([frames["profiles_rep_periods"], rp], ignore_index=True)
    config.note_assumption(
        f"Outage derating (review {'M1' if mode == 'flat' else 'M1s'}, {mode}): availability profile on {len(names)} PEMMDB "
        f"Thermal assets from their own forced-outage rate and planned-outage days"
        + (f" and winter share (winter = months {list(config.OUTAGE_WINTER_MONTHS)}, an assumption)" if mode == "seasonal" else "")
        + f"; {n_default} assets used a CommonData class default.")
    if clipped:
        config.note_approximation(
            "Must-run floor lowered to the unit's lowest availability (floor above available capacity in some hour "
            f"would be infeasible; PEMMDB obligation and outage data conflict): {'; '.join(clipped)}.")


def outage_profiles_greenfield(frames: dict, supply: pd.DataFrame, year: int, mode: str) -> list[str]:
    """Greenfield gas assets synthesised by investment_pipeline (no PEMMDB row, e.g. NL00_Gas_CCGT_new in 2040/2050)
    get the same derating as the fleet they would join: the PEMMDB_CommonData class default for gas CCGT new /
    OCGT new (forced %, planned days, winter share), flat or seasonal as the rest."""
    ap = frames["assets_profiles"]
    have = set(ap.loc[ap.profile_type == "availability", "asset"])
    known = set(supply.asset)
    D = _class_defaults()
    winter = _winter_hours(config.OUTAGE_WINTER_MONTHS)
    d_w = int(winter.sum() // 24)
    d_s = 365 - d_w
    rows, names, values = [], [], []
    for a in frames["asset"].asset:
        m = re.fullmatch(r"[A-Za-z0-9]+_Gas_(CCGT|OCGT)_new", str(a))
        if not m or a in known or a in have:
            continue
        f, p, w = D[("gas", f"{m.group(1).lower()} new")]
        if mode == "flat":
            v = np.full(8760, round((1 - f / 100.0) * (1 - p / 365.0), 6))
        else:
            a_w = float(np.round((1 - f / 100.0) * (1 - p * (w / 100.0) / d_w), 6))
            a_s = float(np.round((1 - f / 100.0) * (1 - p * (1 - w / 100.0) / d_s), 6))
            v = np.where(winter, a_w, a_s)
        rows.append(dict(asset=a, commission_year=year, profile_name=a, profile_type="availability"))
        names.append(a)
        values.append(v)
    if names:
        frames["assets_profiles"] = pd.concat([ap, pd.DataFrame(rows)], ignore_index=True)
        rp = pd.DataFrame({"milestone_year": year, "profile_name": np.repeat(names, 8760), "rep_period": 1,
                           "timestep": np.tile(np.arange(1, 8761), len(names)), "value": np.concatenate(values)})
        frames["profiles_rep_periods"] = pd.concat([frames["profiles_rep_periods"], rp], ignore_index=True)
        config.note_assumption(
            f"Outage derating of greenfield gas {names}: PEMMDB_CommonData class default (gas CCGT/OCGT new), {mode}.")
    return names


# ------------------------------------------------------------------------------------------ [D1]
def storage_charge_cost(frames: dict, cost: float) -> None:
    """operational_cost on every non-transport flow from a consumer into a storage asset (diagnostic tie-breaker)."""
    atype = dict(zip(frames["asset"].asset, frames["asset"].type))
    F = frames["flow"]
    nt = F[F.is_transport.astype(str).str.lower() == "false"]
    keys = {(a, b) for a, b in zip(nt.from_asset, nt.to_asset) if atype.get(b) == "storage" and atype.get(a) == "consumer"}
    into = {(a, b) for a, b in zip(F.from_asset, F.to_asset) if atype.get(b) == "storage"}
    assert keys == into, f"flows into a storage that are not consumer -> storage: {sorted(into - keys)[:5]}"
    fm = frames["flow_milestone"]
    sel = pd.Series([(a, b) in keys for a, b in zip(fm.from_asset, fm.to_asset)], index=fm.index)
    assert (pd.to_numeric(fm.loc[sel, "operational_cost"]) == 0).all(), "a charging flow already has a cost"
    fm.loc[sel, "operational_cost"] = cost
    config.note_approximation(
        f"Storage charging cost (review D1, diagnostic tie-breaker): {cost} EUR/MWh on {int(sel.sum())} charging flows; "
        "removes same-hour charging and discharging at zero price, prices unchanged.")


# ------------------------------------------------------------------------------------------ export, Tulipa 0.23
def to_tulipa_023(frames: dict) -> dict:
    """Frames already aligned to the 0.22 contract -> TulipaEnergyModel 0.23 input schema (the package's own migration
    rules, utils/scripts/migrate-*.py of 0.23.2). Only one value changes meaning: initial_storage_level MWh -> p.u."""
    out = dict(frames)
    a = out["asset"].copy()
    vals = set(a["is_seasonal"].dropna().astype(str).str.lower())
    if not vals <= {"false", ""}:
        raise SystemExit(f"TULIPA_INPUT_SCHEMA 0.23: is_seasonal must be false everywhere, found {vals} — STOP.")
    if a["unit_commitment"].dropna().astype(str).str.startswith("3var").any():
        raise SystemExit("TULIPA_INPUT_SCHEMA 0.23: '3var' unit commitment needs minimum up/down times — STOP.")
    a = a.drop(columns=["is_seasonal"])
    a["use_inter_period_constraints"] = "false"
    a["inter_period_storage_level_bounds"] = "inter_period_only"
    a["minimum_up_time"] = 1
    a["minimum_down_time"] = 1
    out["asset"] = a
    c = out["asset_commission"].rename(columns={"investment_limit": "investment_max_limit",
                                                "investment_limit_storage_energy": "investment_max_limit_storage_energy"})
    c["investment_min_limit"] = 0.0
    c["investment_min_limit_storage_energy"] = 0.0
    out["asset_commission"] = c
    fc = out["flow_commission"].rename(columns={"investment_limit": "investment_max_limit"})
    fc["investment_min_limit"] = 0.0
    fc["storage_coefficient"] = 1.0
    out["flow_commission"] = fc
    m = out["asset_milestone"].copy()
    b = out["asset_both"]
    units = b.groupby(["asset", "milestone_year"]).initial_storage_units.sum()
    decom = b.assign(d=b.decommissionable.astype(str).str.lower() == "true").groupby(["asset", "milestone_year"]).d.any()
    cap = a.set_index("asset").capacity_storage_energy.astype(float)
    lvl = pd.to_numeric(m["initial_storage_level"], errors="coerce")
    for i in m.index[lvl.notna() & (lvl != 0)]:
        k = (m.at[i, "asset"], m.at[i, "milestone_year"])
        if str(m.at[i, "investable"]).lower() == "true" or bool(decom.get(k, False)):
            raise SystemExit(f"TULIPA_INPUT_SCHEMA 0.23: {k} storage capacity depends on decisions — STOP.")
        e = float(cap[k[0]]) * float(units.get(k, 0.0))
        pu = float(lvl[i]) / e if e > 0 else np.inf
        if not 0 <= pu <= 1:
            raise SystemExit(f"TULIPA_INPUT_SCHEMA 0.23: {k} initial level {lvl[i]} MWh is {pu} of {e} MWh — STOP.")
        m.at[i, "initial_storage_level"] = pu
    m["min_available_units"] = np.nan
    m["max_available_units"] = np.nan
    out["asset_milestone"] = m
    return out
