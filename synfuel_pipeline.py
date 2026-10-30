"""Endogenous synthetic fuels (TYNDP NT+ replication) — additive Tulipa module.

Mirrors TYNDP's own topology 1:1 (signed off 2026-07-06):
  * Two EU-level demand nodes: EU_SNG_Demand, EU_ELiquids_Demand — flat hourly demand in
    MWh H2-EQUIVALENT from Demand/{year}/SYNTHETIC_FUELS_{year}.xlsx (sheets 'sng'/'e_liquids').
  * Per-country SYNTHESIS conversions {h2node}_SNG_Synthesis / {h2node}_ELiq_Synthesis:
    input <- the SHARED country H2 node (the same {cc}h2 bus electrolysers feed and H2
    turbines/boilers/demand draw from — this is the H2/electricity price coupling),
    output -> the EU fuel node; capacity = the TYNDP corridor limit [MW_h2] from
    Hydrogen/SYNTHETIC FUEL LINES 2026.xlsx; efficiency 1.0 (everything stays in H2-eq,
    per-fuel conversion efficiencies are already embedded in TYNDP's H2-eq basis).
  * Import producers SNG_Import / ELiq_Import on the EU nodes: unconstrained, offer price from
    Hydrogen/SYNTHETIC FUEL GENERATORS PROPERTIES.xlsx (2040: sng 145.74, e-liquids 164.58
    EUR/MWh_H2) — the marginal top-up, kept separate so domestic-vs-import is auditable.
  * CO2: post-check, NOT explicit flows (signed off). The EU BECCS cap and the kgCO2/MWh_H2
    ratios are read from the same files; at build time we verify the cap cannot bind even at
    full corridor utilisation and emit the post-solve check formula in the run log.

Hard guardrails:
  * SHARED-H2 ASSERTION: every synthesis input link must target an existing '{cc}h2*_H_Demand_*'
    node — the build FAILS otherwise (no dedicated/free H2 source).
  * No hardcoded numbers: demand, capacities, prices, ratios, CO2 cap all read from the files.
  * Additive & idempotent: config.ENABLE_SYNFUELS off -> byte-identical baseline.
"""
from __future__ import annotations
import pandas as pd
import config, common

HOURS = 8760


def _paths(year):
    H = config.HYDROGEN_DIR
    # Synfuel demand: the Economic Variants ship NO SYNTHETIC_FUELS file -> it deliberately stays
    # NT+ (TYNDP design). Explicit, logged fallback to the NT demand tree — never silent.
    dem = config.DEMAND_DIR / str(year) / f"SYNTHETIC_FUELS_{year}.xlsx"
    nt_dem = getattr(config, "NT_DEMAND_DIR", config.DEMAND_DIR) / str(year) / f"SYNTHETIC_FUELS_{year}.xlsx"
    if not dem.exists() and nt_dem.exists() and dem != nt_dem:
        config.note_approximation(
            f"Synfuels: scenario '{getattr(config, 'TYNDP_SCENARIO', 'NT')}' ships no "
            f"SYNTHETIC_FUELS_{year}.xlsx -> NT+ synfuel demand retained (TYNDP design).")
        dem = nt_dem
    return dict(
        demand=dem,
        lines=H / "SYNTHETIC FUEL LINES 2026.xlsx",
        gens=H / "SYNTHETIC FUEL GENERATORS PROPERTIES.xlsx",
        ratios=H / "CO2 SYNTHETIC FUEL RATIOS.xlsx",
    )


def _flat_series(path, sheet):
    """EU hourly demand series [MWh_H2-eq/h] via the pipeline's canonical weather-column pick."""
    raw = pd.read_excel(path, sheet_name=sheet, header=None)
    date_row = next((r for r in range(min(20, len(raw)))
                     if str(raw.iloc[r, 0]).strip().lower() == "date"), None)
    if date_row is None:
        raise ValueError(f"Synfuels: no 'Date' row in {path.name}/{sheet}")
    ws_labels = raw.iloc[date_row]
    data = raw.iloc[date_row + 1:].reset_index(drop=True)
    col = common.select_weather_column(data, ws_labels)
    if col is None:
        raise ValueError(f"Synfuels: no populated weather column in {path.name}/{sheet}")
    s = pd.to_numeric(data[col], errors="coerce").fillna(0.0).iloc[:HOURS].reset_index(drop=True)
    return s


def _import_price_and_co2(gens_path, ratios_path, year):
    g = pd.read_excel(gens_path, sheet_name=0, header=0)
    g.columns = [str(c).strip() for c in g.columns]
    gy = g[g["YEAR"] == year]
    def row(name):
        m = gy[gy.iloc[:, 2].astype(str).str.strip().str.lower() == name]
        if not len(m):
            raise ValueError(f"Synfuels: '{name}' row for {year} not found in {gens_path.name} — STOP.")
        return m.iloc[0]
    p_sng = float(row("sng")["OFFER PRICE [€/MWh_h2]"])
    p_eliq = float(row("e-liquids")["OFFER PRICE [€/MWh_h2]"])
    co2_cap_kt = float(row("co2-synfuels")["MAX ENERGY YEAR [GWh] (CO2: ktonnes)"])
    r = pd.read_excel(ratios_path, sheet_name=0, header=0)
    ry = r[r["YEAR"] == year]
    ratio = {str(x.iloc[2]).strip().lower(): float(x["CO2 - H2 RATIO [kg CO2/MWh H2]"])
             for _, x in ry.iterrows()}
    if "sng" not in ratio or "e-liquids" not in ratio:
        raise ValueError("Synfuels: CO2 ratios for sng/e-liquids not found — STOP.")
    return p_sng, p_eliq, co2_cap_kt, ratio


def build(year, h2_nodes):
    """Return (frames_dict, ctx). Frames hold ONLY the synfuel rows to append."""
    year = year or config.SELECTED_YEAR
    P = _paths(year)
    for k, p in P.items():
        if not p.exists():
            raise ValueError(f"Synfuels: required input missing: {p} — STOP (no fabrication).")

    dem_sng = _flat_series(P["demand"], "sng")
    dem_eliq = _flat_series(P["demand"], "e_liquids")
    p_sng, p_eliq, co2_cap_kt, ratio = _import_price_and_co2(P["gens"], P["ratios"], year)

    lines = pd.read_excel(P["lines"], sheet_name="H2 LIMITS", header=0)
    lines.columns = [str(c).strip() for c in lines.columns]
    ly = lines[(lines["YEAR"] == year)
               & (pd.to_numeric(lines["H2 - SYNTHETIC FUEL MAX CAPACITY [MW_h2]"],
                                errors="coerce") > 0)]

    h2_set = set(h2_nodes)
    A, AB, AC, AM, F, FC, FM, AP, RP = [], [], [], [], [], [], [], [], []
    ctx = dict(corridors=[], skipped=[], import_price={"sng": p_sng, "eliq": p_eliq},
               co2_cap_kt=co2_cap_kt, co2_ratio=ratio)

    def add_asset(asset, atype, capacity=0.0, peak=0.0, sense=None):
        A.append(dict(asset=asset, type=atype, capacity=float(capacity),
                      capacity_storage_energy=0.0, energy_to_power_ratio=0.0,
                      consumer_balance_sense=sense, investment_method="none",
                      storage_method_energy="", use_inter_period_constraints="False"))
        AB.append(dict(asset=asset, commission_year=year, milestone_year=year,
                       initial_units=1.0, initial_storage_units=0.0, decommissionable="False"))
        AC.append(dict(asset=asset, commission_year=year, conversion_efficiency=1.0,
                       investment_cost=0.0, fixed_cost=0.0,
                       storage_charging_efficiency=1.0, storage_discharging_efficiency=1.0))
        AM.append(dict(asset=asset, milestone_year=year, investable="False",
                       peak_demand=float(peak), storage_inflows=0.0))

    def add_flow(frm, to, carrier, capacity, op=0.0):
        F.append(dict(from_asset=frm, to_asset=to, carrier=carrier, is_transport="False",
                      capacity=float(capacity)))
        FC.append(dict(from_asset=frm, to_asset=to, commission_year=year, capacity_coefficient=1.0,
                       conversion_coefficient=1.0, producer_efficiency=1.0,
                       investment_cost=0.0, fixed_cost=0.0))
        FM.append(dict(from_asset=frm, to_asset=to, milestone_year=year,
                       operational_cost=float(op), commodity_price=0.0, investable="False"))

    # ---- EU demand nodes (flat profile, hard '==') ---------------------------------------
    groups = [("sng", "EU_SNG_Demand", dem_sng, "sng"),
              ("e-liquids", "EU_ELiquids_Demand", dem_eliq, "eliquids")]
    for key, node, series, carrier in groups:
        peak = float(series.max())
        add_asset(node, "consumer", peak=peak, sense="==")
        AP.append(dict(asset=node, profile_type="demand", profile_name=node, commission_year=year))
        norm = (series / peak) if peak > 0 else series * 0.0
        for t, v in enumerate(norm.iloc[:HOURS], start=1):
            RP.append(dict(profile_name=node, rep_period=1, timestep=t, milestone_year=year,
                           value=round(float(v), 6)))
        ctx[f"demand_twh_{key}"] = float(series.sum()) / 1e6

    # ---- per-country synthesis conversions (SHARED-H2 assertion) --------------------------
    import re
    for _, r in ly.iterrows():
        h2node = str(r["NODE FROM"]).strip()
        fuel = str(r["SYNTHETIC FUEL (E-FUEL / SNG)"]).strip().lower()
        cap = float(r["H2 - SYNTHETIC FUEL MAX CAPACITY [MW_h2]"])
        if not common.in_scope(h2node):
            ctx["skipped"].append(f"{h2node}->{fuel}: out of perimeter ({cap:.0f} MW)")
            continue
        if h2node not in h2_set:
            raise ValueError(
                f"Synfuels SHARED-H2 GUARDRAIL: corridor source '{h2node}' is not an existing H2 "
                f"demand node ({sorted(h2_set)[:6]}...) — the synthesis MUST draw from the shared "
                "H2 system. STOP.")
        h2_bus = f"{h2node}_H_Demand_{year}"
        if not re.match(r"^[A-Z]{2}h2.*_H_Demand_\d{4}$", h2_bus):
            raise ValueError(f"Synfuels SHARED-H2 GUARDRAIL: '{h2_bus}' does not look like a shared "
                             "H2 node — STOP.")
        tag = "SNG" if fuel == "sng" else "ELiq"
        target = "EU_SNG_Demand" if fuel == "sng" else "EU_ELiquids_Demand"
        carrier = "sng" if fuel == "sng" else "eliquids"
        asset = f"{h2node}_{tag}_Synthesis"
        add_asset(asset, "conversion", capacity=cap)
        add_flow(h2_bus, asset, "hydrogen", cap)             # H2 input from the SHARED node
        add_flow(asset, target, carrier, cap)                # H2-eq fuel output (eff 1.0)
        ctx["corridors"].append(dict(h2node=h2node, fuel=fuel, cap_mw=cap))

    # ---- import producers (marginal top-up, separate assets) ------------------------------
    for name, target, carrier, price, peak in (
            ("SNG_Import", "EU_SNG_Demand", "sng", p_sng, float(dem_sng.max())),
            ("ELiq_Import", "EU_ELiquids_Demand", "eliquids", p_eliq, float(dem_eliq.max()))):
        add_asset(name, "producer", capacity=99999.0)        # unconstrained per the input file
        add_flow(name, target, carrier, 99999.0, op=price)

    # ---- CO2 post-check (signed off: no explicit CO2 flows) -------------------------------
    cap_sng = sum(c["cap_mw"] for c in ctx["corridors"] if c["fuel"] == "sng")
    cap_el = sum(c["cap_mw"] for c in ctx["corridors"] if c["fuel"] != "sng")
    co2_max_mt = (cap_sng * HOURS * ratio["sng"] + cap_el * HOURS * ratio["e-liquids"]) / 1e9
    ctx["co2_max_mt"] = co2_max_mt
    ctx["co2_cap_mt"] = co2_cap_kt / 1000.0
    if co2_max_mt > ctx["co2_cap_mt"]:
        config.note_approximation(
            f"Synfuels CO2 post-check: corridor capacity COULD consume up to {co2_max_mt:.1f} Mt "
            f"vs BECCS cap {ctx['co2_cap_mt']:.1f} Mt — the cap CAN bind; verify post-solve "
            "(production x ratio) and add the explicit CO2 object if it does.")
    else:
        config.note_assumption(
            f"Synfuels CO2 (post-check, per sign-off): even at FULL corridor utilisation the "
            f"synthesis consumes <= {co2_max_mt:.1f} MtCO2 < BECCS cap {ctx['co2_cap_mt']:.1f} Mt "
            f"({year}) -> the EU BECCS constraint is structurally non-binding; post-solve check = "
            f"sum(synthesis MWh_H2 x ratio [sng {ratio['sng']:.1f}, e-liq {ratio['e-liquids']:.1f} "
            "kg/MWh]) <= cap.")

    config.note_assumption(
        f"Synfuels (TYNDP NT+ replication, all in MWh H2-EQUIVALENT): EU demand "
        f"sng {ctx['demand_twh_sng']:.2f} + e-liquids {ctx['demand_twh_e-liquids']:.2f} TWh (flat "
        f"8760 profile, SYNTHETIC_FUELS_{year}.xlsx); {len(ctx['corridors'])} per-country synthesis "
        f"conversions drawing from the SHARED {{cc}}h2 nodes with corridor caps from SYNTHETIC FUEL "
        f"LINES 2026.xlsx; imports at sng {p_sng:.2f} / e-liquids {p_eliq:.2f} EUR/MWh_H2 "
        "(SYNTHETIC FUEL GENERATORS PROPERTIES.xlsx). No distribution key: TYNDP's own per-country "
        "corridors used (signed off).")
    for s in ctx["skipped"]:
        config.note_approximation(f"Synfuels: corridor skipped — {s}")

    frames = {
        "asset": pd.DataFrame(A), "asset_both": pd.DataFrame(AB),
        "asset_commission": pd.DataFrame(AC), "asset_milestone": pd.DataFrame(AM),
        "flow": pd.DataFrame(F), "flow_commission": pd.DataFrame(FC),
        "flow_milestone": pd.DataFrame(FM),
        "assets_profiles": pd.DataFrame(AP), "profiles_rep_periods": pd.DataFrame(RP),
    }
    return frames, ctx


if __name__ == "__main__":
    fr, cx = build(config.SELECTED_YEAR,
                   ["ATh2","BEh2","BGh2","CHh2","CYh2","CZh2","DEh2","DEh2Z1","DKh2","EEh2","ESh2",
                    "FIh2","FIh2N","FIh2S","FRh2","FRh2N","FRh2S","FRh2SW","FRh2Va","GRh2","HRh2",
                    "HUh2","IEh2","ITh2","LTh2","LTh2Z1","LUh2","LVh2","MTh2","NLh2","PLh2","PTh2",
                    "PTh2Z1","ROh2","SEh2","SIh2","SKh2E","SKh2W","UKh2"])
    print("demand TWh:", round(cx["demand_twh_sng"],2), "+", round(cx["demand_twh_e-liquids"],2))
    print("import prices:", cx["import_price"])
    print("corridors:", len(cx["corridors"]))
    for c in cx["corridors"]:
        print(f"  {c['h2node']:6} {c['fuel']:10} {c['cap_mw']:9.1f} MW")
    print("skipped:", cx["skipped"])
    print(f"CO2: max {cx['co2_max_mt']:.1f} Mt vs cap {cx['co2_cap_mt']:.1f} Mt")
    print("frames:", {k: len(v) for k, v in fr.items()})
