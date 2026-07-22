"""Merit-order / marginal-cost build (TYNDP 2026), from components.

Hard rule:  SRMC = var O&M + fuel_price/efficiency + (emission_factor/efficiency x CO2_price)
            efficiency divides BOTH the fuel and the carbon terms.

Unit algebra (fuel price EUR/net GJ, emission factor kg/net GJ, CO2 price EUR/t):
   input_GJ_per_MWh = GJ_PER_MWH / efficiency
   fuel term  [EUR/MWh] = fuel_price_GJ * input_GJ_per_MWh
   carbon term[EUR/MWh] = emission_kg_GJ/1000 * input_GJ_per_MWh * CO2_price

CO2 handling (CHOSEN METHOD, per user decision): the CO2 cost is pre-computed into the
producer SRMC and seeded with TYNDP's per-scenario CO2 price. This deliberately does NOT
use an explicit CO2-to-atmosphere flow (the Guardrail Note suggests one, but the user
judged that guidance wrong for this build). The separate components (efficiency, fuel,
emission factor, CO2 price) are still carried through the seam, so emissions remain
reportable (emission_factor x generation) and the CO2 price stays a single tunable knob.
"""
from __future__ import annotations
import math
import pandas as pd
import config, common


def _g(x):
    """NaN/None-safe truthiness: return value if present & finite, else None."""
    if x is None:
        return None
    if isinstance(x, float) and math.isnan(x):
        return None
    return x


def build_cost_table(cap_df: pd.DataFrame, year=None) -> pd.DataFrame:
    year = year or config.SELECTED_YEAR
    prices = common.load_fuel_and_co2_prices(year)
    fuel_price = prices["fuel_price_eur_per_gj"]
    co2_price = prices["co2_price_eur_per_t"]
    co2_factor_year = common.load_co2_emission_factors(year)
    cd = common.load_common_data()
    # Case-insensitive (Fuel,Type) lookups: PEMMDB Thermal sheets are inconsistent about type
    # capitalisation ('Conventional old 2' vs CommonData's 'conventional old 2'). An exact-match
    # miss silently dropped efficiency AND emissions (fuel-only SRMC 42.4 EUR/MWh on 24 gas units).
    _norm = lambda f, t: (str(f).strip().lower(), str(t).strip().lower())
    co2_factor_norm = {_norm(f, t): v for (f, t), v in co2_factor_year.items()}
    cd_norm = {_norm(f, t): v for (f, t), v in cd.items()}
    config.note_assumption(
        "Merit order built from components (var O&M + fuel/eff + emis/eff x CO2price); "
        f"CO2 price seeded at {co2_price:.1f} EUR/t (TYNDP NT {year}). CO2 cost priced directly "
        "into the producer SRMC (chosen method; no separate atmosphere flow). Emissions remain "
        "reportable via emission_factor x generation; CO2 price is a single tunable knob.")
    config.note_assumption(
        "OtherNonRES SRMC = TSO market-offer price where given; else by-product fuel at ZERO "
        "opportunity cost + the unit's own PEMMDB CO2 intensity (t/MWh_el, CCS-adjusted) x CO2 "
        "price; Hydrogen sub-type = H2 commodity price / efficiency. Places the category ahead "
        "of the gas fleet per TYNDP Table 25 (coal/oil-based units excepted on real carbon).")

    out = []
    for _, r in cap_df.iterrows():
        asset = r["asset"]; fuel = _g(r.get("fuel")); ftype = _g(r.get("fuel_type"))
        eff = _g(r.get("efficiency")); srmc = None; emis = None; commodity = 0.0
        if _g(r.get("is_dsr")) or _g(r.get("is_h2_import")) or _g(r.get("is_boundary_import")):
            # DSR load-shed, H2 import backstop, boundary electricity import:
            # SRMC is the (activation/import) price directly
            srmc = _g(r.get("activation_price")) or 0.0
        elif fuel == "OtherNonRES":
            # PEMMDB 'Others non-RES' = by-product/derived-fuel & industrial-CHP thermal.
            # Pricing (TYNDP Table 25 intent: dispatches BEFORE the gas fleet):
            #   1) TSO-supplied Avg. Market Offer Price, when given (>0), IS the SRMC.
            #   2) Hydrogen sub-type burns a MARKET fuel with zero CO2 -> H2 price / efficiency
            #      (same fuel-price workbook as everything else).
            #   3) Otherwise: fuel opportunity cost = 0 (by-product fuel is burned anyway; this
            #      is what puts the category ahead of gas) + REAL carbon cost = the unit's own
            #      PEMMDB 'Avg. CO2 em. factor' (t/MWh_el, already efficiency- and CCS-adjusted;
            #      verified == fuel_EF/eff exactly) x the scenario CO2 price. Coal/oil-based
            #      units (PL00, ITN1/ITSA light oil) land ABOVE gas on carbon alone - data-
            #      faithful exception to the Table 25 ordering, flagged below.
            eff = _g(r.get("efficiency")); emis = _g(r.get("co2_factor_t_per_mwh"))
            offer = _g(r.get("market_offer_price")) or 0.0
            ftype_s = str(r.get("fuel_type") or "").lower()
            if offer > 0:
                srmc = offer
            elif "/hydrogen/" in ftype_s:
                h2_gj = fuel_price.get("Hydrogen")
                if h2_gj is None:
                    config.note_approximation(
                        f"OtherNonRES hydrogen unit {asset}: no Hydrogen fuel price found -> SRMC 0 (flagged).")
                    srmc = 0.0
                else:
                    srmc = float(h2_gj) * config.GJ_PER_MWH / float(eff or 1.0)
            else:
                srmc = float(emis or 0.0) * co2_price
                if srmc <= 0:
                    config.note_approximation(
                        f"OtherNonRES unit {asset}: no offer price and zero CO2 factor -> SRMC 0 (flagged).")
            if isinstance(ftype_s, str) and ("hard coal" in ftype_s or "light oil" in ftype_s):
                config.note_approximation(
                    f"OtherNonRES {asset} is {ftype_s.split('/')[1] if '/' in ftype_s else ftype_s}-based: "
                    f"CO2-only SRMC {srmc:.1f} EUR/MWh lands ABOVE the gas fleet (carbon-intensity is real; "
                    "deviates from the generic Table 25 'before gas' ordering - data-faithful).")
        elif isinstance(fuel, str) and fuel.strip().lower() == "hydrogen":
            # H2-fired plants are CONVERSIONS with an ENDOGENOUS H2 price: they draw molecules from
            # the H2 node (H2_demand -> plant -> E_demand), so the fuel term must NOT be in the SRMC
            # (it would double-count the modelled H2 cost). SRMC = var O&M only; combustion of H2
            # emits no CO2. Efficiency is carried as the conversion efficiency.
            info = cd_norm.get(_norm(fuel, ftype), {})
            eff = eff or _g(info.get("efficiency")) or 1.0
            srmc = _g(info.get("vom")) or 0.0
            emis = 0.0
            config.note_assumption(
                f"{asset}: H2-fired plant as CONVERSION with endogenous H2 price "
                f"(SRMC=VO&M only; eff={eff:.3f} on the output flow; no CO2).")
        elif isinstance(fuel, str) and fuel == "Biofuel":
            # Biofuel-converted thermal units (split in capacity_pipeline from the PEMMDB
            # 'Number of biofuel units' columns). Efficiency/VoM come from the HOST plant's
            # CommonData row (host_fuel + type); biofuel EF = 0 (biogenic - the CO2 workbook
            # carries no biofuel row, and methodology Table 24 ranks Biofuels as a renewable
            # tier). Price: the per-unit 'Custom biofuel price' (EUR/net GJ, Danish nodes)
            # where given, else config.BIOFUEL_PRICE_EUR_PER_GJ (TUNABLE - no TYNDP-published
            # biofuel commodity price exists; default chosen for Table-24 rank-4 placement:
            # below gas-with-CO2, above nuclear). Co-firing rows (usage < 100%) blend the
            # host fuel price and keep the prorated host CO2 on the fossil energy share.
            host = str(_g(r.get("host_fuel")) or "")
            info = cd_norm.get(_norm(host, ftype), {})
            eff = eff or _g(info.get("efficiency")) or 1.0
            vom = _g(info.get("vom")) or 0.0
            use = _g(r.get("bio_use_frac"))
            use = 1.0 if use is None else min(max(float(use), 0.0), 1.0)
            fp_bio = _g(r.get("biofuel_price_gj"))
            if fp_bio is None:
                fp_bio = config.BIOFUEL_PRICE_EUR_PER_GJ
                config.note_approximation(
                    f"{asset}: no PEMMDB custom biofuel price -> default "
                    f"{config.BIOFUEL_PRICE_EUR_PER_GJ:.1f} EUR/GJ (tunable knob; T5 publishes "
                    "no biofuel commodity price; value chosen for Table-24 rank-4 merit order).")
            fp_host, emis_host = 0.0, 0.0
            if use < 1.0:
                fp_host = fuel_price.get(common.FUEL_PRICE_LABEL.get(host, host))
                if fp_host is None:
                    config.note_approximation(
                        f"{asset}: co-firing host fuel '{host}' has no price row -> host fuel "
                        "term 0 (flagged).")
                    fp_host = 0.0
                emis_host = co2_factor_norm.get(_norm(host, ftype))
                if emis_host is None:
                    emis_host = info.get("co2_factor")
                emis_host = _g(emis_host) or 0.0
            input_gj = config.GJ_PER_MWH / eff
            fp = use * fp_bio + (1.0 - use) * fp_host
            emis = (1.0 - use) * emis_host           # biogenic share carries zero EF
            fuel_term = fp * input_gj
            carbon_term = (emis / 1000.0) * input_gj * co2_price
            srmc = vom + fuel_term + carbon_term
            commodity = fuel_term
        elif isinstance(fuel, str) and fuel in common.FUEL_PRICE_LABEL:
            info = cd_norm.get(_norm(fuel, ftype), {})
            eff = eff or _g(info.get("efficiency")) or 1.0
            vom = _g(info.get("vom")) or 0.0
            emis = co2_factor_norm.get(_norm(fuel, ftype))
            if emis is None:
                emis = info.get("co2_factor")
            emis = _g(emis) or 0.0
            if not info and (eff == 1.0):
                config.note_approximation(
                    f"{asset}: (Fuel='{fuel}', Type='{ftype}') not found in CommonData even case-"
                    "insensitively -> efficiency defaults to 1.0 (SRMC understated; flagged).")
            fp = fuel_price.get(common.FUEL_PRICE_LABEL[fuel])
            if fp is None:
                config.note_approximation(f"No fuel price for '{fuel}' -> fuel term set 0 for {asset} (flagged).")
                fp = 0.0
            # Hardcoded-list flag (guardrail #2): lignite uses the single DE group "Lignite G2" for
            # ALL countries, but the price sheet ships G1-G4 (regional groups). Non-DE lignite zones
            # (PL/CZ/GR/RO/RS/SI/BG/HU/...) are therefore mispriced. Flag, don't fabricate a mapping.
            if fuel == "Lignite" and not str(asset).startswith("DE"):
                config.note_approximation(
                    "Lignite priced with the single 'Lignite G2' (DE) group for a non-DE zone "
                    f"({asset}): the price sheet has G1-G4 regional groups but no per-country mapping "
                    "in the bundle -> non-DE lignite SRMC is approximate (merit-order effect; flagged).")
            input_gj = config.GJ_PER_MWH / eff
            fuel_term = fp * input_gj
            carbon_term = (emis / 1000.0) * input_gj * co2_price
            srmc = vom + fuel_term + carbon_term
            commodity = fp * input_gj   # report the fuel cost component as commodity price
        else:
            srmc = 0.0   # VRE, run-of-river, etc. -> ~zero marginal cost
        out.append(dict(asset=asset, operational_cost=round(float(srmc or 0.0), 4),
                        producer_efficiency=(float(eff) if eff else 1.0),
                        emission_factor=(float(emis) if emis else 0.0),
                        commodity_price=round(float(commodity), 4)))
    return pd.DataFrame(out)


if __name__ == "__main__":
    import capacity_pipeline as cap
    df = cap.collect_capacities()
    costs = build_cost_table(df)
    m = df.merge(costs, on="asset")
    show = m[m.node == "NL00"][["asset", "fuel", "capacity_mw", "operational_cost", "emission_factor"]]
    print(show.sort_values("operational_cost").to_string())
