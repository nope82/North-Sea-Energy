"""H2 storage and SMR extraction (TYNDP 2026).

H2 STORAGES.xlsx (TEMPLATE): per-asset injection/withdrawal/working-gas with a
Flexibility flag (Daily/Weekly/Seasonal) -> seasonality carried per-asset (Register
'full temporal granularity'). SMR.xlsx (TEMPLATE): methane->H2 generators with heat
rate, VO&M and a CCS flag.
"""
from __future__ import annotations
import pandas as pd
import config, common


def _scenario_ok(v):
    s = str(v).strip().lower()
    return s in ("all", "nt", "nationaltrends", "national trends")


def extract_h2_storage(year=None) -> pd.DataFrame:
    year = year or config.SELECTED_YEAR
    path = config.HYDROGEN_DIR / "H2 STORAGES.xlsx"
    df = pd.read_excel(path, sheet_name="TEMPLATE")
    cols = {c.strip().lower(): c for c in df.columns if isinstance(c, str)}
    def col(sub):
        return next((cols[k] for k in cols if sub in k), None)
    c_node, c_flex, c_year, c_scn = col("node"), col("flexibility"), col("year"), col("scenario")
    c_cap, c_pow, c_load = col("capacity [gwh"), col("max power"), col("max load")
    c_ce, c_de = col("charge efficiency"), col("discharge efficiency")
    # 'Monthly'/'Seasonal' cycle beyond the likely rep-period length -> inter-period (seasonal);
    # 'Daily'/'Weekly' -> intra-period.
    SEASONAL = {"monthly", "seasonal"}

    # First pass: collect raw per-(node,flexibility) rows so we know which nodes have >1 class.
    raw = []
    for _, r in df.iterrows():
        node = str(r[c_node]).strip()
        if not common.in_scope(node):
            continue
        if int(pd.to_numeric(r[c_year], errors="coerce") or 0) != year:
            continue
        if not _scenario_ok(r[c_scn]):
            continue
        cap_gwh = pd.to_numeric(r[c_cap], errors="coerce")
        power = pd.to_numeric(r[c_pow], errors="coerce")
        load = pd.to_numeric(r[c_load], errors="coerce") if c_load else None
        if not (power and power > 0) and not (cap_gwh and cap_gwh > 0):
            continue
        raw.append((node, str(r[c_flex]).strip(), float(cap_gwh or 0.0), float(power or 0.0),
                    float(load or 0.0),
                    float((pd.to_numeric(r[c_ce], errors="coerce") or 100) / 100.0),
                    float((pd.to_numeric(r[c_de], errors="coerce") or 100) / 100.0)))

    from collections import Counter
    n_classes = Counter(node for node, *_ in raw)          # classes per node
    split_nodes, asym = [], []
    rows = []
    for node, flex, cap_gwh, power, load, ce, de in raw:
        multi = n_classes[node] > 1
        # de-collapse: one asset per (node, flexibility); suffix only when >1 class (preserve names)
        asset = f"{node}_H2_Storage_{flex.title()}" if multi else f"{node}_H2_Storage"
        if multi and node not in split_nodes:
            split_nodes.append(node)
        if load and power and abs(load - power) > 1.0:
            asym.append(f"{asset}(charge {load:.0f}/discharge {power:.0f} MW)")
        rows.append(dict(node=node, asset=asset, tulipa_type="storage", carrier="hydrogen",
                         capacity_mw=power,                 # discharge MW (charge asymmetry noted below)
                         capacity_storage_mwh=cap_gwh * 1000.0,
                         is_seasonal=(flex.lower() in SEASONAL
                                      and not getattr(config, "H2_STORAGE_SEASONAL_AS_HOURLY",
                                                      False)),
                         storage_charging_efficiency=ce, storage_discharging_efficiency=de,
                         flexibility=flex, charge_mw=load, pemmdb_sheet="H2 STORAGES"))
    config.note_assumption(
        "H2 storage from Hydrogen/H2 STORAGES.xlsx kept PER flexibility class (not collapsed): "
        "one storage asset per (node, Flexibility). MAX POWER->discharge MW, CAPACITY[GWh]->MWh; "
        "is_seasonal=True for Monthly/Seasonal, False for Daily/Weekly"
        + (" — OVERRIDDEN to False for all classes (config.H2_STORAGE_SEASONAL_AS_HOURLY): the "
           "inter-period route needs a multi-period timeframe, and this build has one annual "
           "period, which would leave a seasonal asset with no hourly level accounting."
           if getattr(config, "H2_STORAGE_SEASONAL_AS_HOURLY", False) else "."))
    if split_nodes:
        config.note_approximation(
            f"H2 storage de-collapsed into per-class assets (renamed with _<Class> suffix) for "
            f"nodes with multiple flexibility classes: {split_nodes} (interface rename, flagged).")
    if asym:
        config.note_approximation(
            "H2 storage charge!=discharge power; asset.capacity uses discharge MW, charge power "
            f"(MAX LOAD) not separately constrained in this build: {asym}")
    return pd.DataFrame(rows)


def extract_smr(year=None) -> pd.DataFrame:
    year = year or config.SELECTED_YEAR
    path = config.HYDROGEN_DIR / "SMR.xlsx"
    df = pd.read_excel(path, sheet_name="TEMPLATE")
    cols = {c.strip().lower(): c for c in df.columns if isinstance(c, str)}
    def col(sub):
        return next((cols[k] for k in cols if sub in k), None)
    c_node, c_year, c_scn = col("node"), col("year"), col("scenario")
    c_cap, c_hr, c_vom, c_ccs = col("capacity [mw"), col("heat rate"), col("vo&m"), col("ccs")
    prices = common.load_fuel_and_co2_prices(year)
    gas_price_gj = prices["fuel_price_eur_per_gj"].get("Gas", 0.0)
    co2_price = prices["co2_price_eur_per_t"]
    factors = common.load_co2_emission_factors(year)
    gas_ef = next((v for k, v in factors.items() if str(k[0]).lower() == "gas"), 41.04)  # kgCO2/GJ
    CCS_CAPTURE = 0.90       # SMR-CCS capture rate (documented assumption)
    rows = []
    for _, r in df.iterrows():
        node = str(r[c_node]).strip()
        if not common.in_scope(node):
            continue
        if int(pd.to_numeric(r[c_year], errors="coerce") or 0) != year:
            continue
        if not _scenario_ok(r[c_scn]):
            continue
        cap = pd.to_numeric(r[c_cap], errors="coerce")
        if not (cap and cap > 0):
            continue
        hr = pd.to_numeric(r[c_hr], errors="coerce")          # GJ(gas input)/MWh(H2 out)
        vom = pd.to_numeric(r[c_vom], errors="coerce") or 0.0
        hr = float(hr) if (hr and hr > 0) else 0.0
        eff = (config.GJ_PER_MWH / hr) if hr > 0 else 1.0
        ccs_on = bool(r[c_ccs]) is True or str(r[c_ccs]).strip().lower() in ("true", "yes", "1")
        commodity = gas_price_gj * hr                          # EUR/MWh_H2 gas cost
        ef_eff = gas_ef * ((1.0 - CCS_CAPTURE) if ccs_on else 1.0)   # kgCO2/GJ after capture
        carbon = (ef_eff / 1000.0) * hr * co2_price            # EUR/MWh_H2 (techno's formula)
        rows.append(dict(node=node, asset=f"{node}_Steam_methane_reformer", tulipa_type="producer",
                         carrier="hydrogen", capacity_mw=float(cap), efficiency=eff,
                         operational_cost=float(vom + carbon), commodity_price=float(commodity),
                         emission_factor=float(ef_eff / 1000.0 * hr),  # tCO2/MWh_H2 (reportable)
                         ccs=ccs_on, pemmdb_sheet="SMR"))
    config.note_assumption(
        "SMR from Hydrogen/SMR.xlsx modelled as an H2 PRODUCER (gas cost + CO2 in SRMC, like "
        "Hydrogen_CCGT), NOT an explicit CH4->H2 conversion: efficiency=3.6/HEAT RATE; "
        "commodity=gas price x heat rate; operational_cost=VO&M + (gas EF/1000 x heat rate x CO2 price); "
        f"SMR-CCS captures {CCS_CAPTURE:.0%}.")
    config.note_approximation(
        "SMR methane sourced via a gas commodity PRICE in SRMC (no explicit EU-wide gas fuel object / "
        "CH4 carrier yet) — consistent with the CO2-in-SRMC choice; EU gas object is the later upgrade.")
    if rows:
        g = pd.DataFrame(rows)
        return g.groupby(["node", "asset", "tulipa_type", "carrier"], as_index=False).agg(
            capacity_mw=("capacity_mw", "sum"), efficiency=("efficiency", "mean"),
            operational_cost=("operational_cost", "mean"), commodity_price=("commodity_price", "mean"),
            emission_factor=("emission_factor", "mean"))
    return pd.DataFrame(rows)


if __name__ == "__main__":
    print("=== H2 storage ===")
    print(extract_h2_storage().to_string())
    print("\n=== SMR ===")
    print(extract_smr().to_string())
