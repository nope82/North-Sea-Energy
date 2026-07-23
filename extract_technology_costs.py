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
    # ---- additional menu entries (workbook-sourced; NOT part of the signed set) --
    1:  ("Solar_Rooftop",      "MEDIUM", 40, 40),   # DEA 2020 base; PV price volatility
    2:  ("Solar_Photovoltaic", "MEDIUM", 40, 40),   # utility-scale, same caveat
    6:  ("Wind_Onshore",       "HIGH",   30, 30),
    # Offshore: AC Radial Fixed taken as representative. CAVEAT: workbook capex
    # EXCLUDES the export cable/station system (separate rows) and the workbook
    # carries no offshore lifetime -> 30y set here by DEA convention.
    7:  ("Wind_Offshore",      "MEDIUM", 30, 30),
}
INVESTABLE = CANDIDATES   # backwards-compatible alias
DISCOUNT_RATE_REAL = 0.04   # real, system-wide; matches real-2024-EUR cost basis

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
                w.writerow([stem, row[6], row[12], row[4], row[7], row[5],
                            row[9], econ, tech, DISCOUNT_RATE_REAL, row[3], conf])
    wb.close()
    print(f"wrote {OUT_CSV.name}: {len(harm)} workbook + {len(EXTERNAL_TECHS)} "
          f"external technologies x {len(TARGET_YEARS)} years")


if __name__ == "__main__":
    main()
