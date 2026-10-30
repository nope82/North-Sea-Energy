"""Extract TYNDP 2026 technology costs (harmonised 2024-EUR sheet) to CSV.

Source workbook: '2.4. Draft Technology costs - TYNDP 2026 Scenarios.xlsx'
(TYNDP 2026 data folder; published on the Scenarios 2026 download site,
referenced by Methodology Report section 5.3).

Reads BOTH cost sheets:
  - 'Technology costs for TYNDP 2026'  -> original values, native price year/currency
  - 'Technology costs for TYNDP_HICP'  -> ENTSO-E-harmonised values, real 2024 EUR
    (currency converted at source-year ECB FX where USD, then EU HICP -> 2024;
     verified: PV factor 1.22608 = HICP 130.21/106.20 (2020->2024),
     battery factor 1.09127 = 130.21/119.32 (2022->2024), USD at 0.94967 EUR/USD)

Emits: costs_tyndp2026_2024eur.csv — one row per (technology, target_year).
Idempotent: pure read of the workbook, deterministic output.

Run: ~/.tulipa_pipeline_venv/bin/python extract_technology_costs.py
"""
from __future__ import annotations
import csv
import os
from pathlib import Path

import openpyxl

REPO = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("TYNDP_DATA_2026",
                               REPO.parent / "TYNDP 2026"))
WORKBOOK = DATA_DIR / "2.4. Draft Technology costs - TYNDP 2026 Scenarios.xlsx"
OUT_CSV = REPO / "costs_tyndp2026_2024eur.csv"
OUT_HARMONISED = REPO / "costs_harmonised.csv"

# --- CANDIDATES: every technology that MAY be made investable --------------------
# Which of these actually become investable is decided in config.INVESTABLE_TECHS;
# this table only supplies signed costs + lifetimes for the menu. To add a
# technology: find its tech_no in the ENTSO-E workbook, add a row here, re-run
# this script, then add the stem to config.INVESTABLE_TECHS.
# tech_no -> (model asset stem, confidence, economic lifetime, technical lifetime)
CANDIDATES = {
    # ---- signed RES-value study set (Gates A-D, docs/) --------------------------
    29: ("Gas_OCGT_new",       "HIGH",   25, 25),
    30: ("Gas_CCGT_new",       "HIGH",   25, 25),
    90: ("Nuclear",            "LOW",    30, 60),   # external anchor, +/-40% sens.
    91: ("Steam_methane_reformer",     "MEDIUM", 25, 25),
    92: ("Steam_methane_reformer_CCS", "LOW",    25, 25),
    93: ("Gas_CCGT_CCS",       "LOW",    30, 30),
    94: ("Hydrogen_CCGT",      "MEDIUM", 30, 30),
    95: ("Hydrogen_OCGT",      "MEDIUM", 50, 50),
    # ---- additional menu entries (workbook-sourced; NOT part of the signed set) --
    1:  ("Solar_Rooftop",      "MEDIUM", 40, 40),   # DEA 2020 base; PV price volatility
    2:  ("Solar_Photovoltaic", "MEDIUM", 40, 40),   # utility-scale, same caveat
    # Bundled 60 MW / 240 MWh utility battery system: CAPEX and FOM are per MW
    # for the complete fixed four-hour system, not separable MW and MWh costs.
    4:  ("Battery_Storage_4h",  "HIGH",   30, 30),
    6:  ("Wind_Onshore",       "HIGH",   30, 30),
    # Offshore: AC Radial Fixed taken as representative. CAVEAT: workbook capex
    # EXCLUDES the export cable/station system (separate rows) and the workbook
    # carries no offshore lifetime -> 30y set here by DEA convention.
    7:  ("Wind_Offshore",      "MEDIUM", 30, 30),
    # Generic collapsed electrolyser: onshore PEM selected as representative.
    # Source CAPEX/FOM are per MW_e; investment_pipeline converts them to the model's
    # MW_H2 capacity basis using each collapsed node asset's weighted efficiency.
    26: ("Electrolyser",        "MEDIUM", 25, 25),
}
# ASSUMPTION: TYNDP 2026 does not publish hydrogen-turbine investment rows. A hydrogen
# turbine is therefore priced as the corresponding natural-gas turbine from the SAME
# TYNDP 2026 technology-cost trajectory. This treats the core turbine/plant cost as
# fuel-independent; hydrogen fuel, efficiency and dispatch remain technology-specific.
# H2-specific finance/lifetimes below are retained rather than copied from gas.
COST_ALIASES = {
    94: 30,  # Hydrogen_CCGT <- Gas_CCGT_new
    95: 29,  # Hydrogen_OCGT <- Gas_OCGT_new
}
INVESTABLE = CANDIDATES   # backwards-compatible alias
DISCOUNT_RATE_REAL = 0.04   # real, system-wide; matches real-2024-EUR cost basis
DISCOUNT_RATE_BY_ASSET = {
    "Electrolyser": 0.07,
    "Steam_methane_reformer_CCS": 0.07,
    "Gas_CCGT_CCS": 0.07,
    "Hydrogen_CCGT": 0.07,
    "Hydrogen_OCGT": 0.07,
}

TARGET_YEARS = (2030, 2035, 2040, 2050)
# column indices (0-based) in both cost sheets: F..I = 2030,2035,2040,2050
YEAR_COLS = (5, 6, 7, 8)

SOURCES = {}          # number -> (name, note)  from the 'Sources' sheet
ROW_KEYS = {"capex": "capex", "opex": "fom", "fixed o&m": "fom",
            "lifetime assumptions": "lifetime"}


def parse_blocks(ws):
    """Yield dicts: block header (No, source, price-year/currency, name) + data rows."""
    rows = list(ws.iter_rows(max_col=10, values_only=True))
    blocks, cur = [], None
    for i, r in enumerate(rows):
        no, src, eur, label, unit = r[0], r[1], r[2], r[3], r[4]
        if isinstance(no, (int, float)) and label:
            cur = {"no": int(no), "src": str(src), "base": str(eur),
                   "name": str(label).strip(), "sheet_row": i + 1,
                   "conv": None, "rows": {}}
            blocks.append(cur)
        elif cur is not None and label:
            key = str(label).strip().lower()
            if key == "capex" and isinstance(eur, (int, float)):
                cur["conv"] = eur          # HICP sheet stores factor beside CAPEX
            if key in ROW_KEYS:
                cur["rows"].setdefault(ROW_KEYS[key],
                                       (str(unit or ""), [r[c] for c in YEAR_COLS]))
    return blocks


# --- Technologies NOT in the TYNDP 2026 workbook, sourced externally -----------
# Nuclear: absent from TYNDP 2026/2024 cost tabs and from the DEA catalogues.
# Pragmatic anchor signed off 2026-07-16 (see cost_provenance.md §1): 2040 value
# 6.5 M EUR2024/MW = midpoint of IEA 'Path to a New Era for Nuclear Energy' (2025)
# 2040 trajectory (~4.2 M EUR/MW) and observed European FOAK (Flamanville/HPC,
# ~8-13 M EUR/MW). Other years follow the same declining shape. LOW confidence:
# sweep must carry a +/-40% sensitivity. FOM ~ IEA/NEA Projected Costs order.
EXTERNAL_TECHS = [
    {"no": 90, "name": "Nuclear new-build (external, LOW confidence)",
     "src": "ext-1", "src_name": "IEA Path to a New Era for Nuclear Energy (2025) "
                                 "+ European FOAK bracket; pragmatic midpoint",
     "base": "2024 EUR (chosen directly)", "conv": 1.0,
     "capex_unit": "€/MW", "fom_unit": "€/MW/a",
     "capex": {2030: 8_000_000, 2035: 7_250_000, 2040: 6_500_000, 2050: 5_500_000},
     "fom": {2030: 120_000, 2035: 120_000, 2040: 120_000, 2050: 120_000},
     "lifetime": 60},   # technical; economic lifetime = Gate C decision
    # TYNDP 2024 gives SMR CAPEX/FOM in 2017 EUR per kW-H2. ETM applies a 33.7%
    # CCS investment uplift for an IEA 2017 Case 1B plant with 66.9% capture. No
    # separate CCS FOM is available, so SMR FOM is reused. TYNDP's 90% capture
    # assumption is retained in dispatch, leaving the CCS estimate LOW confidence.
    # Eurostat EU27 annual-average all-items HICP: 2017=101.74, 2024=129.67.
    {"no": 91, "name": "Steam methane reformer (TYNDP 2024)",
     "src": "ext-2", "src_name": "TYNDP 2024 Additional techno-economic parameters; "
                                 "Eurostat HICP prc_hicp_aind",
     "base": "2017 EUR", "conv": 129.67 / 101.74,
     "capex_unit": "€/MW_H2", "fom_unit": "€/MW_H2/a",
     "capex": {year: 850_000 * (129.67 / 101.74) for year in TARGET_YEARS},
     "fom": {year: 34_000 * (129.67 / 101.74) for year in TARGET_YEARS},
     "lifetime": 25},
    {"no": 92, "name": "Steam methane reformer with CCS (TYNDP/ETM hybrid)",
        "src": "ext-3", "src_name": "TYNDP 2024 SMR base/FOM + ETDataset/ETSource "
                               "IEA 2017 33.7% CCS uplift at 66.9% capture; SMR FOM reused; "
                               "Eurostat HICP prc_hicp_aind",
     "base": "2017 EUR", "conv": 129.67 / 101.74,
     "capex_unit": "€/MW_H2", "fom_unit": "€/MW_H2/a",
     "capex": {year: 850_000 * 1.337 * (129.67 / 101.74) for year in TARGET_YEARS},
     "fom": {year: 34_000 * (129.67 / 101.74) for year in TARGET_YEARS},
     "lifetime": 25},
    # TYNDP 2024's asset table provides dispatch assumptions for Gas_CCGT_CCS but no
    # investment costs. ETSource therefore supplies plant-level investment and fixed O&M,
    # normalized by electricity_output_capacity. Its price year is not declared, so no
    # unsupported inflation conversion is made. Hydrogen turbines are not external entries:
    # COST_ALIASES above deliberately reuses the TYNDP 2026 gas-turbine trajectories.
    {"no": 93, "name": "Gas CCGT with CCS (ETSource)",
     "src": "ext-4", "src_name": "ETSource energy_power_combined_cycle_ccs_network_gas_"
                                         "dispatchable (revision bcae7b25, 2026-07-23)",
     "base": "ETSource EUR; price year not declared", "conv": 1.0,
     "capex_unit": "EUR/MW_e", "fom_unit": "EUR/MW_e/a",
     "capex": {year: (504_961_208.253592 + 207_224_646.783314) / 665
               for year in TARGET_YEARS},
     "fom": {year: 13_063_555.5555556 / 665 for year in TARGET_YEARS},
     "lifetime": 30},
]


def main() -> None:
    wb = openpyxl.load_workbook(WORKBOOK, read_only=True, data_only=True)
    for r in wb["Sources"].iter_rows(values_only=True):
        if isinstance(r[0], (int, float)):
            SOURCES[str(int(r[0]))] = (str(r[1] or "").strip(), str(r[4] or "").strip())

    raw = {b["no"]: b for b in parse_blocks(wb["Technology costs for TYNDP 2026"])}
    harm = parse_blocks(wb["Technology costs for TYNDP_HICP"])

    all_rows = []
    with open(OUT_CSV, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["tech_no", "tech_name", "source_id", "source_name",
                    "base_price_year_currency", "conversion_factor_to_2024eur",
                    "target_year",
                    "capex_2024eur", "capex_unit",
                    "fom_2024eur_per_a", "fom_unit",
                    "lifetime_years",
                    "capex_original", "fom_original"])
        for b in harm:
            src_name = SOURCES.get(b["src"].split()[0], ("", ""))[0]
            rb = raw.get(b["no"], {"rows": {}})
            for yi, year in enumerate(TARGET_YEARS):
                cap_u, cap = b["rows"].get("capex", ("", [None] * 4))
                fom_u, fom = b["rows"].get("fom", ("", [None] * 4))
                _, lt = b["rows"].get("lifetime", ("", [None] * 4))
                _, cap0 = rb["rows"].get("capex", ("", [None] * 4))
                _, fom0 = rb["rows"].get("fom", ("", [None] * 4))
                row = [b["no"], b["name"], b["src"], src_name,
                       b["base"], b["conv"], year,
                       cap[yi], cap_u, fom[yi], fom_u, lt[yi],
                       cap0[yi], fom0[yi]]
                w.writerow(row)
                all_rows.append(row)
        for t in EXTERNAL_TECHS:
            for year in TARGET_YEARS:
                row = [t["no"], t["name"], t["src"], t["src_name"],
                       t["base"], t["conv"], year,
                       t["capex"][year], t["capex_unit"],
                       t["fom"][year], t["fom_unit"],
                       t["lifetime"], "", ""]
                w.writerow(row)
                all_rows.append(row)
        for alias_no, source_no in COST_ALIASES.items():
            alias_name = CANDIDATES[alias_no][0]
            source_name = CANDIDATES[source_no][0]
            source_rows = [row for row in all_rows if row[0] == source_no]
            if len(source_rows) != len(TARGET_YEARS):
                raise ValueError(
                    f"Cannot create {alias_name} cost proxy: expected {len(TARGET_YEARS)} "
                    f"{source_name} rows, found {len(source_rows)}")
            for source_row in source_rows:
                row = list(source_row)
                row[0] = alias_no
                row[1] = f"{alias_name} (TYNDP 2026 {source_name} cost proxy)"
                row[3] = (f"{source_row[3]} — ASSUMPTION: {alias_name} uses the "
                          f"same plant CAPEX/FOM trajectory as {source_name}")
                w.writerow(row)
                all_rows.append(row)

    # spec-format harmonised CSV, investable set only (readiness spec §C4)
    with open(OUT_HARMONISED, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["asset", "target_year",
                    "value_original", "currency_base_year_original",
                    "value_2024_eur_real", "conversion_factor",
                    "fom_2024_eur_per_mw_a",
                    "economic_lifetime_y", "technical_lifetime_y",
                    "discount_rate_real", "source", "confidence"])
        for row in all_rows:
            no = row[0]
            if no in INVESTABLE:
                stem, conf, econ, tech = INVESTABLE[no]
                discount_rate = DISCOUNT_RATE_BY_ASSET.get(stem, DISCOUNT_RATE_REAL)
                w.writerow([stem, row[6], row[12], row[4], row[7], row[5],
                            row[9], econ, tech, discount_rate, row[3], conf])
    wb.close()
    print(f"wrote {OUT_CSV.name}: {len(harm)} workbook + {len(EXTERNAL_TECHS)} "
          f"external technologies x {len(TARGET_YEARS)} years")


if __name__ == "__main__":
    main()
