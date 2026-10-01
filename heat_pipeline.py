"""Hybrid-heat-pump (HHP) heat sector — additive Tulipa module (TYNDP 2026).

Adds the TYNDP HHP heat demand and the hybrid devices that serve it, as an ADDITIVE,
TOGGLEABLE module (config.ENABLE_HEAT_HHP). With the flag off, the build is byte-for-byte
the baseline; with it on, every country that has HHP data gets two heat demand nodes plus
the heat-pump / boiler conversions, a global Methane_Heat producer, and a per-node shed
backstop. The module returns partial Tulipa frames that orchestrator.assemble() concatenates.

Design (mirrors the proven electrolyser conversion pattern already in the model):
  * Heat demand node  -> a `consumer` asset (peak x normalised profile), hard balance '=='.
  * Heat pump         -> a `conversion`: input <- {C}_E_Demand (electricity),
                         output -> heat node; conversion_efficiency = avg COP.
  * H2 / CH4 boiler   -> a `conversion`: input <- the H2 demand node / Methane_Heat,
                         output -> heat node; conversion_efficiency = 1 / boiler_heat_rate.
  * Methane_Heat      -> one EU-wide `producer` (methane) feeding every CH4 boiler; its
                         flow carries the gas+CO2 SRMC (priced identically to the gas fleet/SMR).
  * {C}_..._shed      -> a `producer` on each heat node priced at the existing VoLL (ens).

Hard rules honoured:
  * No hardcoded cost/efficiency/capacity numbers — all read from the input files / cost loaders.
  * Only literal is the GJ/h -> MW unit bridge (config.GJ_PER_MWH = 3.6).
  * UK has no HHP data (skip + flag); Denmark's HHP series are all-zero (skip + flag).
  * Demand is heat OUTPUT only (GJ/h -> MW); the model recomputes the pump/boiler split and
    the HP electricity / boiler fuel via the efficiencies. No electricity/fuel load added by hand.
"""
from __future__ import annotations
import re
import pandas as pd
import openpyxl
import config, common

# cached read-only workbooks (the COP file is ~174 MB — never reopen it per node)
_WB = {}

def _wb(path):
    key = str(path)
    if key not in _WB:
        _WB[key] = openpyxl.load_workbook(path, read_only=True)
    return _WB[key]

HOURS = 8760
GJH_TO_MW = 1.0 / config.GJ_PER_MWH        # 1 GJ/h = 1/3.6 MW = 0.2778 MW  (the only literal)

# ------------------------------------------------------------------ file helpers
def _heat_topology_paths():
    H = config.HEAT_DIR
    return dict(ch4_hp=H / "HHP_CH4_HEATPUMPS.xlsx", ch4_b=H / "HHP_CH4_BOILERS.xlsx",
                h2_hp=H / "HHP_H2_HEATPUMPS.xlsx", h2_b=H / "HHP_H2_BOILERS.xlsx",
                cop=H / f"COP_{config.SELECTED_YEAR}.xlsx")


def _thermal_paths(year):
    d = config.DEMAND_DIR / str(year)
    return (d / f"Thermal_energy_Hydrogen_{year}.xlsx",     # -HH2-HP sheets (heat-pump leg)
            d / f"Thermal_energy_Methane_{year}.xlsx")       # -HCH4-B  sheets (boiler leg)


def _read_topology(path, year):
    """One row per device; return {NODE: {max_cap_gjh, heat_rate(opt), node_from, node_to, e_node}}."""
    df = pd.read_excel(path, sheet_name="TEMPLATE", header=0)
    cols = {str(c).strip().lower(): c for c in df.columns}
    def col(sub):
        return next((cols[k] for k in cols if sub in k), None)
    c_year, c_node = col("year"), col("node")
    c_cap = col("max_capacity")
    c_hr = col("heat_rate")
    c_from, c_to, c_enode = col("node_from"), col("node_to"), col("e_node_connected")
    c_scn = col("scenario")
    out = {}
    for _, r in df.iterrows():
        if int(pd.to_numeric(r[c_year], errors="coerce") or 0) != year:
            continue
        if c_scn is not None:
            s = str(r[c_scn]).strip().lower()
            if s not in ("all", "nt", "nationaltrends", "national trends"):
                continue
        node = str(r[c_node]).strip()
        cap = pd.to_numeric(r[c_cap], errors="coerce")
        hr = pd.to_numeric(r[c_hr], errors="coerce") if c_hr is not None else None
        out[node] = dict(
            max_cap_gjh=float(cap) if pd.notna(cap) else None,
            heat_rate=(float(hr) if (c_hr is not None and pd.notna(hr)) else None),
            node_from=str(r[c_from]).strip() if c_from is not None else None,
            node_to=str(r[c_to]).strip() if c_to is not None else None,
            e_node=str(r[c_enode]).strip() if c_enode is not None else None)
    return out


# ------------------------------------------------------------------ weather-column alignment
_SHEETS = {}

def _sheet_names(path):
    key = str(path)
    if key not in _SHEETS:
        _SHEETS[key] = set(_wb(path).sheetnames)   # reuse the cached read-only workbook
    return _SHEETS[key]


def _date_row_and_labels(path, sheet):
    """Return (data_df, ws_label_row, climate_row) for a TYNDP hourly sheet.

    Layout: a 'Climate Year' row, then a row whose col0 == 'Date' carrying WS### labels,
    then hourly data. Mirrors demand_pipeline._node_series so the SAME weather-year selection
    logic applies (keeps heat aligned with the electricity/PECD central-populated choice).
    Returns (None, None, None) if the sheet does not exist.
    """
    if sheet not in _sheet_names(path):
        return None, None, None
    raw = pd.read_excel(path, sheet_name=sheet, header=None)
    date_row = clim_row = None
    for r in range(min(20, len(raw))):
        if str(raw.iloc[r, 0]).strip().lower() == "date":
            date_row = r
        # climate-year label row (col1 == 'Climate Year...') sits just above the Date row
        if clim_row is None and str(raw.iloc[r, 1]).strip().lower().startswith("climate"):
            clim_row = r
    if date_row is None:
        return None, None, None
    ws_labels = raw.iloc[date_row]
    clim = raw.iloc[clim_row] if clim_row is not None else None
    data = raw.iloc[date_row + 1:].reset_index(drop=True)
    return data, ws_labels, clim


# module-level cache of the canonical weather pick (label + climate-year string)
_WEATHER = {}

def _resolve_canonical_weather(year):
    """Pick the weather column the rest of the pipeline uses (central POPULATED WS column) from a
    known-populated thermal sheet, and record its WS label + climate-year. Used for COP + both legs."""
    if _WEATHER:
        return _WEATHER
    _h2_path, methane_path = _thermal_paths(year)
    # NL00 methane-boiler sheet is reliably populated; use it as the reference.
    ref_sheet = f"Methane_Heat-NL00_HCH4-B"
    data, ws_labels, clim = _date_row_and_labels(methane_path, ref_sheet)
    if data is None:
        raise ValueError(f"HHP: cannot read reference thermal sheet {ref_sheet} to fix weather year")
    col = common.select_weather_column(data, ws_labels)
    if col is None:
        raise ValueError("HHP: no weather column resolved from thermal reference sheet")
    label = str(ws_labels[col]).strip()
    clim_year = str(clim[col]).strip() if clim is not None else "(unknown climate-year label)"
    _WEATHER.update(ws_label=label, climate_year=clim_year)
    config.note_assumption(
        f"HHP heat uses weather column {label} ({clim_year}) — the central POPULATED column, the "
        "same selection the electricity demand / PECD use (climate-year alignment).")
    return _WEATHER


def _series_for_label(path, sheet, ws_label):
    """Hourly numeric series (length HOURS) for the given WS label in a sheet, or None if absent.

    Streams ONLY the target column from a cached read-only workbook (the COP file is ~174 MB; a
    per-node pd.read_excel of the whole sheet is the bottleneck at ring scale). Same row/column
    detection as the pandas path: locate the 'Date' row, match the WS label, read HOURS values.
    """
    if sheet not in _sheet_names(path):
        return None
    ws = _wb(path)[sheet]
    date_row = None
    target_idx = None
    for i, row in enumerate(ws.iter_rows(min_row=1, max_row=20, values_only=True)):
        c0 = row[0]
        if isinstance(c0, str) and c0.strip().lower() == "date":
            date_row = i
            target_idx = next((j for j, v in enumerate(row)
                               if str(v).strip() == ws_label), None)
            break
    if date_row is None:
        return None
    if target_idx is None:
        return None
    # openpyxl columns are one-based. Restricting min/max_col prevents the read-only
    # parser from materializing every unused weather column for all 8,760 hours.
    values = ws.iter_rows(
        min_row=date_row + 2, max_row=date_row + 1 + HOURS,
        min_col=target_idx + 1, max_col=target_idx + 1, values_only=True)
    vals = [row[0] for row in values]
    s = pd.to_numeric(pd.Series(vals), errors="coerce").fillna(0.0)
    return s.iloc[:HOURS].reset_index(drop=True)


def _cop_mean_for_label(cop_path, node, ws_label):
    """Annual mean COP for a node sheet at the given WS label."""
    s = _series_for_label(cop_path, node, ws_label)
    if s is None or len(s) == 0:
        return None
    s = pd.to_numeric(s, errors="coerce").dropna()
    return float(s.mean()) if len(s) else None


# ------------------------------------------------------------------ cost: Methane_Heat SRMC
def _methane_srmc_eur_per_mwh(year):
    """gas_price + CO2_price * methane_EF, read from the SAME inputs the gas fleet / SMR use.

    Returns (srmc_eur_per_mwh, provenance_dict). Fails loudly if any of the three is missing."""
    prices = common.load_fuel_and_co2_prices(year)
    gas_gj = prices["fuel_price_eur_per_gj"].get("Gas")
    co2_t = prices["co2_price_eur_per_t"]
    if gas_gj is None:
        raise ValueError("HHP Methane_Heat: gas price ('Gas') not found in fuel-price inputs — STOP.")
    if co2_t is None:
        raise ValueError("HHP Methane_Heat: CO2 price not found in fuel-price inputs — STOP.")
    factors = common.load_co2_emission_factors(year)
    gas_efs = {round(v, 6) for (fuel, typ), v in factors.items()
               if str(fuel).strip().lower() == "gas" and "ccs" not in str(typ).strip().lower()}
    if not gas_efs:
        raise ValueError("HHP Methane_Heat: methane/gas emission factor not found in CO2-factor inputs — STOP.")
    methane_ef = max(gas_efs, key=lambda x: sum(1 for (f, t), v in factors.items()
                     if str(f).strip().lower() == "gas" and round(v, 6) == x))  # modal non-CCS gas EF
    srmc_gj = gas_gj + co2_t * methane_ef / 1000.0          # EUR/GJ
    srmc_mwh = srmc_gj * config.GJ_PER_MWH                   # EUR/MWh
    prov = dict(gas_price_eur_gj=gas_gj, co2_price_eur_t=co2_t, methane_ef_kg_gj=methane_ef,
                srmc_eur_gj=srmc_gj, srmc_eur_mwh=srmc_mwh)
    return srmc_mwh, prov


# ------------------------------------------------------------------ main build
def build(year, e_nodes, h2_nodes):
    """Return (frames_dict, ctx). frames_dict keys match orchestrator's frame names; each holds
    ONLY the heat rows to append. ctx carries reporting info (provenance, per-node demand, COP)."""
    year = year or config.SELECTED_YEAR
    tp = _heat_topology_paths()
    h2_path, methane_path = _thermal_paths(year)
    weather = _resolve_canonical_weather(year)
    ws_label = weather["ws_label"]
    cop_path = tp["cop"]

    # topology dicts keyed by NODE (e.g. NL00)
    topo = dict(ch4_hp=_read_topology(tp["ch4_hp"], year), ch4_b=_read_topology(tp["ch4_b"], year),
                h2_hp=_read_topology(tp["h2_hp"], year), h2_b=_read_topology(tp["h2_b"], year))

    methane_srmc, cost_prov = _methane_srmc_eur_per_mwh(year)
    voll = float(config.ENS_PRICE_EUR_PER_MWH)

    # row buckets
    A, AB, AC, AM = [], [], [], []          # asset, asset_both, asset_commission, asset_milestone
    F, FC, FM = [], [], []                   # flow, flow_commission, flow_milestone
    AP, RP = [], []                          # assets_profiles, profiles_rep_periods
    ctx = dict(weather=weather, cost_prov=cost_prov, nodes=[], skipped=[], cop={}, provenance={})

    def add_asset(asset, atype, capacity=0.0, conv_eff=1.0, peak=0.0, sense=None):
        A.append(dict(asset=asset, type=atype, capacity=float(capacity),
                      capacity_storage_energy=0.0, energy_to_power_ratio=0.0,
                      consumer_balance_sense=sense, investment_method="none",
                      storage_method_energy="", use_inter_period_constraints="false"))
        AB.append(dict(asset=asset, commission_year=year, milestone_year=year,
                       initial_units=(1.0 if (capacity > 0 or atype == "consumer") else 0.0),
                       initial_storage_units=0.0, decommissionable="false"))
        AC.append(dict(asset=asset, commission_year=year, conversion_efficiency=float(conv_eff),
                       investment_cost=0.0, fixed_cost=0.0,
                       storage_charging_efficiency=1.0, storage_discharging_efficiency=1.0))
        AM.append(dict(asset=asset, milestone_year=year, investable="false",
                       peak_demand=float(peak), storage_inflows=0.0))

    def add_flow(frm, to, carrier, capacity, out_eff=1.0, op=0.0):
        # All heat flows are non-transport, so capacity is blank (#2 — the asset capacity governs).
        # operational_cost is all-in (e.g. Methane_Heat SRMC); commodity_price stays blank (#1 —
        # never split the fuel cost across operational_cost AND commodity_price). producer_efficiency
        # carries the conversion physics (COP / boiler efficiency) on the device output flow.
        F.append(dict(from_asset=frm, to_asset=to, carrier=carrier, is_transport="false",
                      capacity=pd.NA))
        FC.append(dict(from_asset=frm, to_asset=to, commission_year=year, capacity_coefficient=1.0,
                       conversion_coefficient=1.0, producer_efficiency=float(out_eff),
                       investment_cost=0.0, fixed_cost=0.0))
        FM.append(dict(from_asset=frm, to_asset=to, milestone_year=year, operational_cost=float(op),
                       commodity_price=pd.NA, investable="false"))

    def add_demand_profile(asset, series_mw):
        peak = float(series_mw.max())
        AP.append(dict(asset=asset, profile_type="demand", profile_name=asset, commission_year=year))
        norm = (series_mw / peak) if peak > 0 else series_mw * 0.0
        for t, v in enumerate(norm.iloc[:HOURS], start=1):
            RP.append(dict(profile_name=asset, rep_period=1, timestep=t, milestone_year=year,
                           value=round(float(v), 6)))
        return peak

    # which e-demand / h2-demand assets exist (buses the devices draw from)
    e_set = set(e_nodes)
    h2_set = set(h2_nodes)

    def e_demand_asset(node):
        return f"{node}_E_Demand_{year}" if node in e_set else None

    def h2_demand_asset_for(country, topo_from):
        # Prefer the exact TYNDP H2 node (strip nothing); fall back to the plain country backbone.
        # Denmark special case: both DK zones' H2 boilers share DKh2.
        cand = topo_from if topo_from in h2_set else None
        if cand is None:
            cc = country[:2]
            cand = next((n for n in h2_set if n.lower() == f"{cc.lower()}h2"), None)
            if cand is None:
                cand = next((n for n in h2_set if n[:2] == cc), None)
        return f"{cand}_H_Demand_{year}" if cand else None

    methane_boilers = []   # (boiler_asset, methane_capacity_mw) to size Methane_Heat + wire flows
    cop_by_node = {}

    # iterate the in-scope onshore zones from config (never a hardcoded list)
    onshore = [n for n in config.ONSHORE_NODES if common.in_scope(n)]
    hhp_nodes = set(topo["ch4_hp"]) | set(topo["h2_hp"])   # the real device list in the Heat folder
    for node in onshore:
        # gate: a zone has HHP data only if it carries heat-pump device rows in the topology.
        # UK00/UKNI have no HHP devices (UKNI has a COP sheet but no devices) -> skipped + flagged.
        if node not in hhp_nodes:
            ctx["skipped"].append(f"{node}: no HHP device rows in Heat topology -> skipped (no fabrication)")
            continue
        # one hybrid "leg" group per node: HCH4 (methane-boiler segment) and HH2 (H2-boiler segment)
        for seg, thermal_path, hp_topo, b_topo, b_input_kind in [
            ("HCH4", methane_path, topo["ch4_hp"], topo["ch4_b"], "methane"),
            ("HH2",  h2_path,      topo["h2_hp"],  topo["h2_b"],  "hydrogen"),
        ]:
            # thermal sheet name differs by leg file (HP leg vs B leg)
            if seg == "HCH4":
                sheet = f"Methane_Heat-{node}_HCH4-B"
            else:
                sheet = f"{node}RETE-{node}_HH2-HP"
            series_gjh = _series_for_label(thermal_path, sheet, ws_label)
            if series_gjh is None:
                ctx["skipped"].append(f"{node}_{seg}: no thermal sheet '{sheet}' (no HHP data)")
                continue
            if float(series_gjh.abs().sum()) == 0.0:
                ctx["skipped"].append(f"{node}_{seg}: thermal series all-zero (no HHP deployment)")
                continue
            series_mw = series_gjh * GJH_TO_MW

            # Segment devices must exist in the Heat topology. TYNDP's Economic Variants activate
            # heat demand for a few nodes (e.g. HEV: SK00_HH2 1.5 TWh, LU00_HH2 0.2 TWh) whose
            # devices are NOT in the (NT-only) HHP topology files — a TYNDP data inconsistency.
            # Per the no-fabrication rule these segments are SKIPPED + flagged with the dropped TWh
            # (same convention as UK, which has demand-side codes but no devices).
            if node not in hp_topo and node not in b_topo:
                ctx["skipped"].append(
                    f"{node}_{seg}: demand active ({series_mw.sum()/1e6:.2f} TWh) but NO {seg} "
                    "devices in the Heat topology -> segment skipped (TYNDP variant/topology gap)")
                continue

            heat_node = f"{node}_{seg}_heat"
            hp_asset = f"{node}_{seg}_heatpump"
            boiler_asset = f"{node}_{seg}_boiler"
            shed_asset = f"{node}_{seg}_shed"

            # --- heat demand node (consumer, hard '==') -------------------------------------
            peak = add_demand_profile(heat_node, series_mw)
            add_asset(heat_node, "consumer", capacity=0.0, peak=peak, sense="==")

            # --- heat pump (electricity -> heat, eff = avg COP) -----------------------------
            if node not in cop_by_node:
                cop_by_node[node] = _cop_mean_for_label(cop_path, node, ws_label)
            cop = cop_by_node[node]
            if cop is None or cop <= 0:
                raise ValueError(f"HHP: COP not found for node {node} at {ws_label} — STOP.")
            ctx["cop"][node] = cop
            hp_cap = (hp_topo.get(node, {}).get("max_cap_gjh") or 0.0) * GJH_TO_MW
            ed = e_demand_asset(node)
            if ed is None:
                raise ValueError(f"HHP: electricity demand node for {node} not found — STOP.")
            add_asset(hp_asset, "conversion", capacity=hp_cap, conv_eff=cop)
            add_flow(ed, hp_asset, "electricity", hp_cap, out_eff=1.0)        # input leg
            add_flow(hp_asset, heat_node, "heat", hp_cap, out_eff=cop)        # output leg (eff=COP)

            # --- boiler (fuel -> heat, eff = 1/heat_rate) -----------------------------------
            bt = b_topo.get(node)
            if bt is None:
                # device row absent (variant/topology gap): hybrid degrades to HP-only + shed, flagged
                ctx["skipped"].append(
                    f"{node}_{seg}: no boiler row in Heat topology -> HP-only (boiler omitted)")
                bt = {}
            hr = bt.get("heat_rate")
            if bt and (hr is None or hr <= 0):
                raise ValueError(f"HHP: boiler heat_rate missing for {node}_{seg} — STOP.")
            if not bt:
                # no boiler: still give the node its shed backstop below; skip the boiler asset
                shed_cap = max(peak, 1.0)
                add_asset(shed_asset, "producer", capacity=shed_cap)
                add_flow(shed_asset, heat_node, "heat", shed_cap, out_eff=1.0, op=voll)
                ctx["nodes"].append(dict(node=node, seg=seg, heat_node=heat_node, peak_mw=peak,
                                         annual_twh=float(series_mw.sum()) / 1e6, cop=cop,
                                         boiler_eff=None))
                continue
            b_eff = 1.0 / hr
            b_cap = (bt.get("max_cap_gjh") or 0.0) * GJH_TO_MW
            if b_input_kind == "methane":
                add_asset(boiler_asset, "conversion", capacity=b_cap, conv_eff=b_eff)
                # Methane_Heat -> boiler flow carries the gas+CO2 SRMC; wired after the loop.
                methane_boilers.append((boiler_asset, (b_cap / b_eff) if b_eff > 0 else b_cap))
                add_flow(boiler_asset, heat_node, "heat", b_cap, out_eff=b_eff)
            else:  # hydrogen boiler draws from the H2 demand bus
                hd = h2_demand_asset_for(node, bt.get("node_from"))
                if hd is None:
                    ctx["skipped"].append(f"{node}_{seg}: no H2 node for boiler input — boiler omitted (HP only)")
                else:
                    add_asset(boiler_asset, "conversion", capacity=b_cap, conv_eff=b_eff)
                    add_flow(hd, boiler_asset, "hydrogen", b_cap, out_eff=1.0)
                    add_flow(boiler_asset, heat_node, "heat", b_cap, out_eff=b_eff)

            # --- shed backstop (producer at VoLL) -------------------------------------------
            shed_cap = max(peak, 1.0)
            add_asset(shed_asset, "producer", capacity=shed_cap)
            add_flow(shed_asset, heat_node, "heat", shed_cap, out_eff=1.0, op=voll)

            ctx["nodes"].append(dict(node=node, seg=seg, heat_node=heat_node, peak_mw=peak,
                                     annual_twh=float(series_mw.sum()) / 1e6, cop=cop,
                                     boiler_eff=b_eff))

    # flag in-scope zones that have no HHP data at all (e.g. UK)
    built_nodes = {n["node"] for n in ctx["nodes"]}
    for node in onshore:
        if node not in built_nodes and not any(node in s for s in ctx["skipped"]):
            ctx["skipped"].append(f"{node}: no HHP data in Heat folder — skipped")
    for s in ctx["skipped"]:
        config.note_approximation(f"HHP: {s}")

    # --- global Methane_Heat producer (one, EU-wide) ------------------------------------
    if methane_boilers:
        methane_cap = sum(c for _, c in methane_boilers)
        add_asset("Methane_Heat", "producer", capacity=methane_cap)
        for boiler_asset, mcap in methane_boilers:
            # all-in methane SRMC on operational_cost only (commodity blanked in add_flow, #1)
            add_flow("Methane_Heat", boiler_asset, "methane", mcap, out_eff=1.0, op=methane_srmc)
        config.note_assumption(
            f"HHP Methane_Heat producer priced at {methane_srmc:.2f} EUR/MWh "
            f"(gas {cost_prov['gas_price_eur_gj']:.3f} EUR/GJ + CO2 {cost_prov['co2_price_eur_t']:.1f} "
            f"EUR/t x methane EF {cost_prov['methane_ef_kg_gj']:.2f} kg/GJ), same inputs as the gas fleet/SMR.")

    frames = {
        "asset": pd.DataFrame(A), "asset_both": pd.DataFrame(AB),
        "asset_commission": pd.DataFrame(AC), "asset_milestone": pd.DataFrame(AM),
        "flow": pd.DataFrame(F), "flow_commission": pd.DataFrame(FC),
        "flow_milestone": pd.DataFrame(FM),
        "assets_profiles": pd.DataFrame(AP), "profiles_rep_periods": pd.DataFrame(RP),
    }
    ctx["methane_srmc_eur_mwh"] = methane_srmc
    ctx["voll_eur_mwh"] = voll
    return frames, ctx


if __name__ == "__main__":
    import os
    fr, cx = build(config.SELECTED_YEAR,
                   ["NL00", "BE00", "DE00", "DKE1", "DKW1", "UK00", "UKNI"],
                   ["NLh2", "BEh2", "DEh2", "DEh2Z1", "DKh2", "UKh2"])
    print("weather:", cx["weather"])
    print("Methane_Heat SRMC EUR/MWh:", round(cx["methane_srmc_eur_mwh"], 3), "VoLL:", cx["voll_eur_mwh"])
    print("\nheat nodes built:")
    for n in cx["nodes"]:
        print(f"  {n['heat_node']:20} peak={n['peak_mw']:.1f}MW annual={n['annual_twh']:.2f}TWh "
              f"COP={n['cop']:.3f} boiler_eff={n['boiler_eff']:.3f}")
    print("\nskipped:")
    for s in cx["skipped"]:
        print("  -", s)
    print("\nframe row counts:", {k: len(v) for k, v in fr.items()})
