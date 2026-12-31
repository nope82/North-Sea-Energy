"""H2 storage and SMR extraction (TYNDP 2026).

H2 STORAGES.xlsx (TEMPLATE): per-asset injection/withdrawal/working-gas with a
Flexibility flag (Daily/Weekly/Seasonal) -> seasonality carried per-asset (Register
'full temporal granularity'). SMR.xlsx (TEMPLATE): methane->H2 generators with heat
rate, VO&M and a CCS flag.
"""
from __future__ import annotations
import pandas as pd
import config, common

SMR_CCS_CAPTURE = 0.90


def _scenario_ok(v):
    s = str(v).strip().lower()
    return s in ("all", "nt", "nationaltrends", "national trends")


def _is_ccs(value):
    return bool(value) is True or str(value).strip().lower() in ("true", "yes", "1")


def _smr_dispatch_economics(year, heat_rate, vom, ccs_on):
    prices = common.load_fuel_and_co2_prices(year)
    gas_price_gj = prices["fuel_price_eur_per_gj"].get("Gas", 0.0)
    factors = common.load_co2_emission_factors(year)
    gas_ef = next((value for key, value in factors.items()
                   if str(key[0]).lower() == "gas"), 41.04)
    effective_ef = gas_ef * ((1.0 - SMR_CCS_CAPTURE) if ccs_on else 1.0)
    return {
        "producer_efficiency": config.GJ_PER_MWH / heat_rate,
        "commodity_price": gas_price_gj * heat_rate,
        "operational_cost": vom + (effective_ef / 1000.0) * heat_rate
                            * prices["co2_price_eur_per_t"],
        "emission_factor": effective_ef / 1000.0 * heat_rate,
    }


def smr_investment_dispatch(year, ccs_on):
    """Return variant dispatch inputs, using the nearest source year if its fleet is absent."""
    df = pd.read_excel(config.HYDROGEN_DIR / "SMR.xlsx", sheet_name="TEMPLATE")
    cols = {c.strip().lower(): c for c in df.columns if isinstance(c, str)}
    col = lambda sub: next((cols[key] for key in cols if sub in key), None)
    c_node, c_year, c_scn = col("node"), col("year"), col("scenario")
    c_cap, c_hr, c_vom, c_ccs = col("capacity [mw"), col("heat rate"), col("vo&m"), col("ccs")
    candidates = df[
        df[c_node].map(lambda node: common.in_scope(str(node).strip()))
        & df[c_scn].map(_scenario_ok)
        & df[c_ccs].map(_is_ccs).eq(bool(ccs_on))
    ].copy()
    candidates["_year"] = pd.to_numeric(candidates[c_year], errors="coerce")
    candidates["_heat_rate"] = pd.to_numeric(candidates[c_hr], errors="coerce")
    candidates["_vom"] = pd.to_numeric(candidates[c_vom], errors="coerce")
    candidates["_capacity"] = pd.to_numeric(candidates[c_cap], errors="coerce").fillna(0.0)
    candidates = candidates[(candidates["_heat_rate"] > 0) & candidates["_year"].notna()]
    if candidates.empty:
        raise ValueError(f"No TYNDP SMR dispatch assumptions found for ccs={ccs_on}")
    source_year = int(candidates.loc[(candidates["_year"] - year).abs().idxmin(), "_year"])
    selected = candidates[candidates["_year"] == source_year]
    weights = selected["_capacity"].clip(lower=0.0)
    if weights.sum() <= 0:
        weights = pd.Series(1.0, index=selected.index)
    heat_rate = float((selected["_heat_rate"] * weights).sum() / weights.sum())
    vom = float((selected["_vom"].fillna(0.0) * weights).sum() / weights.sum())
    result = _smr_dispatch_economics(year, heat_rate, vom, bool(ccs_on))
    result["source_year"] = source_year
    return result


def extract_h2_adequacy(year=None) -> pd.DataFrame:
    """Build source-capacity H2 adequacy assets with the configured technology proxy."""
    year = year or config.SELECTED_YEAR
    path = config.REPO / "h2_adequacy_capacity.csv"
    source = pd.read_csv(path)
    selected = source[pd.to_numeric(source["year"], errors="coerce").eq(year)].copy()
    selected = selected[selected["node"].map(lambda node: common.in_scope(str(node).strip()))]
    columns = ["node", "asset", "tulipa_type", "carrier", "capacity_mw", "efficiency",
               "operational_cost", "commodity_price", "emission_factor", "technology_assumption",
               "source", "pemmdb_sheet"]
    if selected.empty:
        return pd.DataFrame(columns=columns)

    technology = config.H2_ADEQUACY_TECH_BY_YEAR.get(year)
    if technology not in {"SMR", "SMR_CCS"}:
        raise ValueError(f"No H2 adequacy technology mapping for TYNDP year {year}")
    if selected["node"].duplicated().any():
        duplicates = sorted(selected.loc[selected["node"].duplicated(False), "node"].unique())
        raise ValueError(f"Duplicate H2 adequacy capacity rows for {year}: {duplicates}")

    ccs_on = technology == "SMR_CCS"
    economics = smr_investment_dispatch(year, ccs_on)
    stem = "Steam_methane_reformer_CCS" if ccs_on else "Steam_methane_reformer"
    rows = []
    for _, row in selected.iterrows():
        capacity = float(pd.to_numeric(row["capacity_mw"], errors="coerce"))
        if not capacity > 0:
            raise ValueError(f"Non-positive H2 adequacy capacity for {row['node']} in {year}")
        node = str(row["node"]).strip()
        rows.append(dict(
            node=node,
            asset=f"{node}_{stem}_Adequacy",
            tulipa_type="producer",
            carrier="hydrogen",
            capacity_mw=capacity,
            efficiency=economics["producer_efficiency"],
            operational_cost=economics["operational_cost"],
            commodity_price=economics["commodity_price"],
            emission_factor=economics["emission_factor"],
            technology_assumption=technology,
            source=str(row["source"]),
            pemmdb_sheet="H2 Adequacy",
        ))
    config.note_assumption(
        f"TYNDP H2 Adequacy Units represented as {technology} for {year} by user decision; "
        f"{len(rows)} units / {sum(r['capacity_mw'] for r in rows):.0f} MW. Capacities from "
        f"{path.name}; dispatch economics and emission factor from Hydrogen/SMR.xlsx "
        f"(nearest source year {economics['source_year']}); SMR-CCS capture is "
        f"{SMR_CCS_CAPTURE:.0%}. TYNDP itself supplies no named technology for these units.")
    return pd.DataFrame(rows, columns=columns)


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

    # First pass: collect raw per-(node, flexibility) rows.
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

    split_nodes = sorted({
        node for node, *_ in raw
        if len({row[1] for row in raw if row[0] == node}) > 1
    })
    asym = []
    rows = []
    for node, flex, cap_gwh, power, load, ce, de in raw:
        asset = f"{node}_H2_Storage_{flex.title()}"
        if load and power and abs(load - power) > 1.0:
            asym.append(f"{asset}(charge {load:.0f}/discharge {power:.0f} MW)")
        rows.append(dict(node=node, asset=asset, tulipa_type="storage", carrier="hydrogen",
                         capacity_mw=power,                 # discharge MW (charge asymmetry noted below)
                         capacity_storage_mwh=cap_gwh * 1000.0,
                         energy_to_power_ratio=(cap_gwh * 1000.0 / power if power else 0.0),
                         charge_capacity_coefficient=(power / load if power and load else 1.0),
                         is_seasonal=(flex.lower() in SEASONAL
                                      and not getattr(config, "H2_STORAGE_SEASONAL_AS_HOURLY",
                                                      False)),
                         storage_charging_efficiency=ce, storage_discharging_efficiency=de,
                         flexibility=flex, charge_mw=load, pemmdb_sheet="H2 STORAGES"))
    config.note_assumption(
        "H2 storage from Hydrogen/H2 STORAGES.xlsx kept PER flexibility class (not collapsed): "
        "one storage asset per (node, Flexibility). MAX POWER->discharge MW, CAPACITY[GWh]->MWh; "
        "internal is_seasonal flag maps to use_inter_period_constraints=True for Monthly/Seasonal, "
        "False for Daily/Weekly"
        + (" — OVERRIDDEN to False for all classes (config.H2_STORAGE_SEASONAL_AS_HOURLY): the "
           "inter-period route needs a multi-period timeframe, and this build has one annual "
           "period, which would leave a seasonal asset with no hourly level accounting."
           if getattr(config, "H2_STORAGE_SEASONAL_AS_HOURLY", False) else "."))
    if split_nodes:
        config.note_approximation(
            f"H2 storage de-collapsed into per-class assets (renamed with _<Class> suffix) for "
            f"nodes with multiple flexibility classes: {split_nodes} (interface rename, flagged).")
    if asym:
        config.note_assumption(
            "H2 storage charge!=discharge power: asset.capacity uses MAX POWER (discharge MW); "
            "the incoming-flow capacity_coefficient MAX POWER/MAX LOAD enforces source charging "
            f"capacity. Asymmetric assets: {asym}")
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
    factors = common.load_co2_emission_factors(year)
    gas_ef = next((v for k, v in factors.items() if str(k[0]).lower() == "gas"), 41.04)  # kgCO2/GJ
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
        ccs_on = _is_ccs(r[c_ccs])
        economics = _smr_dispatch_economics(year, hr, float(vom), ccs_on)
        ef_eff = gas_ef * ((1.0 - SMR_CCS_CAPTURE) if ccs_on else 1.0)
        stem = "Steam_methane_reformer_CCS" if ccs_on else "Steam_methane_reformer"
        rows.append(dict(node=node, asset=f"{node}_{stem}", tulipa_type="producer",
                 carrier="hydrogen", capacity_mw=float(cap),
                 efficiency=economics["producer_efficiency"],
                 operational_cost=economics["operational_cost"],
                 commodity_price=economics["commodity_price"],
                         emission_factor=float(ef_eff / 1000.0 * hr),  # tCO2/MWh_H2 (reportable)
                         ccs=ccs_on, pemmdb_sheet="SMR"))
    config.note_assumption(
        "SMR from Hydrogen/SMR.xlsx split into separate Steam_methane_reformer and "
        "Steam_methane_reformer_CCS H2 PRODUCERS (gas cost + CO2 in SRMC, like "
        "Hydrogen_CCGT), NOT an explicit CH4->H2 conversion: efficiency=3.6/HEAT RATE; "
        "commodity=gas price x heat rate; operational_cost=VO&M + (gas EF/1000 x heat rate x CO2 price); "
        f"SMR-CCS captures {SMR_CCS_CAPTURE:.0%}.")
    config.note_approximation(
        "SMR methane sourced via a gas commodity PRICE in SRMC (no explicit EU-wide gas fuel object / "
        "CH4 carrier yet) — consistent with the CO2-in-SRMC choice; EU gas object is the later upgrade.")
    if rows:
        g = pd.DataFrame(rows)
        grouped = []
        for keys, part in g.groupby(
                ["node", "asset", "tulipa_type", "carrier", "ccs"], sort=False):
            capacity = float(part["capacity_mw"].sum())
            weights = part["capacity_mw"] / capacity
            grouped.append(dict(
                node=keys[0], asset=keys[1], tulipa_type=keys[2], carrier=keys[3], ccs=keys[4],
                capacity_mw=capacity,
                efficiency=float((part["efficiency"] * weights).sum()),
                operational_cost=float((part["operational_cost"] * weights).sum()),
                commodity_price=float((part["commodity_price"] * weights).sum()),
                emission_factor=float((part["emission_factor"] * weights).sum()),
                pemmdb_sheet="SMR"))
        return pd.DataFrame(grouped)
    return pd.DataFrame(rows)


if __name__ == "__main__":
    print("=== H2 storage ===")
    print(extract_h2_storage().to_string())
    print("\n=== SMR ===")
    print(extract_smr().to_string())
