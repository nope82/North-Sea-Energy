"""TYNDP 2026 -> Tulipa pipeline — central configuration.

Single source of truth for the binding choices from the Decision Register.
Weather year is ONE value here (never hardcoded downstream), per the Register.
"""
from __future__ import annotations
import os
from pathlib import Path

# ---------------------------------------------------------------- repo layout
REPO = Path(__file__).resolve().parent
# Point this straight at your data folder (edit if you move it).
# Default is the workspace-local DATA_2026 folder; override on another machine by setting
# the TYNDP_DATA_2026 environment variable.
DATA_2026 = Path(os.environ.get(
    "TYNDP_DATA_2026",
    str(REPO / "DATA_2026")))
DATA_2024 = Path(os.environ.get(
    "TYNDP_DATA_2024",
    str(REPO / "DATA_2024")))
TYNDP2024_SUPPLY_INPUTS = Path(os.environ.get(
    "TYNDP2024_SUPPLY_INPUTS",
    str(DATA_2024 / "20231103 - Final Supply Inputs for TYNDP 2024 Scenarios.xlsx")))

# Sub-trees (the doubled folder names are how the archive unpacked)
PEMMDB_DIR   = DATA_2026 / "PEMMDB_2.X" / "PEMMDB_2.X"
DEMAND_DIR   = DATA_2026 / "Demand" / "Demand"
PECD_DIR     = DATA_2026 / "PECD" / "PECD"
LINE_DIR     = DATA_2026 / "Line-data" / "Line-data"
NODES_XLSX   = DATA_2026 / "Nodes" / "Nodes" / "LIST OF NODES.xlsx"
HYDROGEN_DIR = DATA_2026 / "Hydrogen" / "Hydrogen"
HEAT_DIR     = DATA_2026 / "Heat" / "Heat"
COMMON_DATA  = DATA_2026 / "PEMMDB_CommonData.xlsx"
CO2_FACTORS  = DATA_2026 / "CO2_emission_factors_in_TYNDP2026.xlsx"
FUEL_PRICES  = DATA_2026 / "TYNDP2026Scenarios_Fuel_CO2_Prices.xlsx"
# per-node fixed/flexible split ('EV_flex_share' %). In this 2026 bundle it ships under
# Electric-Vehicle/Electric-Vehicle/ (not Demand/); fall back to the Demand/ location if present.
EV_FLEX_SHARE = DATA_2026 / "Electric-Vehicle" / "Electric-Vehicle" / "EV_FLEX_SHARE.xlsx"
if not EV_FLEX_SHARE.exists() and (DEMAND_DIR / "EV_FLEX_SHARE.xlsx").exists():
    EV_FLEX_SHARE = DEMAND_DIR / "EV_FLEX_SHARE.xlsx"

TEMPLATE_JSON = REPO / "input-schemas-0.23.2.json"
OUTPUT_DIR    = REPO / "tulipa_input_north_sea_2026"
INTERMEDIATE_DIR = REPO / "intermediate_2026"

# ---------------------------------------------------------------- binding decisions
SCENARIO = "NationalTrends"     # PEMMDB filename token (capacities are NT+ in ALL variants, by design)
SCENARIO_PRICE_KEY = "NT"       # sheet/column key used in price & CO2 workbooks (overridden below)
SELECTED_YEAR = 2050            # 2030 | 2035 | 2040 | 2050 (Phase-0 inventory: all four COMPLETE for NT)
# Optional override for scripted year sweeps (env var TYNDP_YEAR), same validation:
SELECTED_YEAR = int(os.environ.get("TYNDP_YEAR", SELECTED_YEAR))
if SELECTED_YEAR not in (2030, 2035, 2040, 2050):
    raise SystemExit(f"config.SELECTED_YEAR={SELECTED_YEAR} is not a TYNDP horizon. "
                     "Allowed: 2030, 2035, 2040, 2050 (per the data on disk).")

# TYNDP2024 pathway used for scenario-specific investment ceilings in TRAJECTORY.xlsx.
# Rows marked "All" remain common to both pathways. Override scripted runs with
# TYNDP2024_PATHWAY=DE or TYNDP2024_PATHWAY=GA.
TYNDP2024_PATHWAY = os.environ.get("TYNDP2024_PATHWAY", "DE").upper()
_TYNDP2024_PATHWAYS = {"DE": "Distributed Energy", "GA": "Global Ambition"}
if TYNDP2024_PATHWAY not in _TYNDP2024_PATHWAYS:
    raise SystemExit(
        f"config.TYNDP2024_PATHWAY={TYNDP2024_PATHWAY!r} is not supported. "
        "Allowed: 'DE' (Distributed Energy), 'GA' (Global Ambition).")

# A snapshot always reads and emits one native TYNDP year. Keeping the run purpose explicit
# prevents a dispatch run, a brownfield investment run and a greenfield investment run from
# silently sharing different assumptions under the same configuration.
MODEL_MODE = os.environ.get("TULIPA_MODEL_MODE", "investment_snapshot")
_SNAPSHOT_MODES = {"dispatch_snapshot", "investment_snapshot", "greenfield_snapshot"}
if MODEL_MODE not in _SNAPSHOT_MODES:
    raise SystemExit(
        f"config.MODEL_MODE={MODEL_MODE!r} is not implemented. Allowed now: "
        f"{sorted(_SNAPSHOT_MODES)}. Fully endogenous multi-year expansion is the next phase: "
        "assemble each native TYNDP year, link investment vintages to later milestones, and add "
        "asset retirement dates before enabling it.")

MILESTONE_YEARS = (SELECTED_YEAR,)
ENABLE_INVESTMENT = MODEL_MODE != "dispatch_snapshot"
_PREVIOUS_TYNDP_YEAR = {2035: 2030, 2040: 2035, 2050: 2040}
# Investment snapshots represent additions from the preceding native TYNDP horizon to the
# selected horizon. There is no earlier TYNDP2026 horizon for 2030, so that case is greenfield.
# Explicit greenfield_snapshot remains greenfield for every selected year; dispatch uses the
# selected-year fleet. Demand, weather and operating economics always use SELECTED_YEAR.
GREENFIELD = MODEL_MODE == "greenfield_snapshot" or (
    MODEL_MODE == "investment_snapshot" and SELECTED_YEAR == 2030)
EXISTING_CAPACITY_YEAR = (
    _PREVIOUS_TYNDP_YEAR[SELECTED_YEAR]
    if MODEL_MODE == "investment_snapshot" and SELECTED_YEAR > 2030
    else SELECTED_YEAR)
# Thermal fuels (lowercase PEMMDB 'Fuel') whose existing fleet is taken from SELECTED_YEAR, like
# hydro and DSR, instead of EXISTING_CAPACITY_YEAR. Biofuel splits follow their host fuel.
TARGET_YEAR_CAPACITY_FUELS = {"nuclear", "hard coal", "lignite"}

# TODO(endogenous multi-year): add retirement dates/vintage survival rules, then support:
# - a 2030 TYNDP starting fleet with investments surviving into later milestones;
# - greenfield investment over one or several milestones.
# Do not recreate this by copying one selected-year snapshot to several milestone labels.

# ---------------------------------------------------------------- TYNDP scenario selector
# One selector for the TYNDP scenario the pipeline reads (Phase-1 diff report, 2026-07-09):
#   "NT"  — National Trends+ (default; reproduces current behaviour exactly)
#   "HEV" — High Economic Variant: demand +5..+10% elec / up to +12% H2, fuel & CO2 prices +10%,
#           H2-import offer prices shifted; folder TYNDP 2026/High-Economy
#   "LEV" — Low Economic Variant: demand -6..-9% / up to -14% H2, prices -10%; folder Low-Economy
# The variants OVERRIDE ONLY: Demand tree, fuel/CO2 price workbook (+sheet key), and the two
# H2-import files. Everything else deliberately STAYS NT+ (TYNDP design — supply is a shared
# cost-optimised expansion): PEMMDB capacities, PECD & hydro weather, grid, heat topology/COP,
# SYNTHETIC_FUELS demand, EV_FLEX_SHARE, CO2 emission factors. This mixing is logged at runtime.
TYNDP_SCENARIO = "NT"           # "NT" | "HEV" | "LEV"
# Optional override for scripted scenario sweeps (same validation applies; default stays "NT"):
TYNDP_SCENARIO = os.environ.get("TYNDP_SCENARIO", TYNDP_SCENARIO)

_VARIANT_DIRS = {"HEV": DATA_2026 / "High-Economy", "LEV": DATA_2026 / "Low-Economy"}
NT_DEMAND_DIR = DEMAND_DIR                                   # kept for documented NT+ fallbacks
H2_IMPORTS_PROPS = HYDROGEN_DIR / "H2 IMPORTS GENERATORS PROPERTIES.xlsx"
H2_IMPORTS_PROFILES = HYDROGEN_DIR / "H2 IMPORT PROFILES.xlsx"
_scen_suffix = ""
if TYNDP_SCENARIO not in ("NT", "HEV", "LEV"):
    raise SystemExit(f"config.TYNDP_SCENARIO='{TYNDP_SCENARIO}' is not a known scenario. "
                     "Allowed: 'NT' (National Trends+), 'HEV' (High-Economy), 'LEV' (Low-Economy).")
if TYNDP_SCENARIO != "NT":
    _vd = _VARIANT_DIRS[TYNDP_SCENARIO]
    DEMAND_DIR = _vd / "Demand"
    FUEL_PRICES = _vd / f"TYNDP2026Scenarios_Fuel_CO2_Prices_{TYNDP_SCENARIO}.xlsx"
    SCENARIO_PRICE_KEY = TYNDP_SCENARIO                       # 'HEV'/'LEV' sheet in the workbook
    H2_IMPORTS_PROPS = _vd / "Hydrogen" / "H2 IMPORTS GENERATORS PROPERTIES.xlsx"
    H2_IMPORTS_PROFILES = _vd / "Hydrogen" / "H2 IMPORT PROFILES.xlsx"
    _scen_suffix = f"_{TYNDP_SCENARIO.lower()}"
    _required = [DEMAND_DIR / str(SELECTED_YEAR), FUEL_PRICES, H2_IMPORTS_PROPS, H2_IMPORTS_PROFILES]
    _missing = [str(p) for p in _required if not p.exists()]
    if _missing:
        raise SystemExit(
            f"TYNDP_SCENARIO='{TYNDP_SCENARIO}' selected but its data is missing/incomplete on disk:\n  "
            + "\n  ".join(_missing)
            + "\nFix the data folder or select an available scenario ('NT'|'HEV'|'LEV'). "
              "No silent fallback to NT.")
# runtime provenance line (orchestrator logs it via note_assumption)
TYNDP_SCENARIO_NOTE = (
    f"TYNDP scenario = {TYNDP_SCENARIO}"
    + ("" if TYNDP_SCENARIO == "NT" else
       f" ({_VARIANT_DIRS[TYNDP_SCENARIO].name}): variant overrides = demand tree, fuel/CO2 price "
       f"workbook (sheet {SCENARIO_PRICE_KEY}), H2-import corridors. STAYS NT+: PEMMDB capacities, "
       "PECD/hydro weather, grid, heat topology/COP, SYNTHETIC_FUELS demand, EV_FLEX_SHARE, CO2 "
       "emission factors (TYNDP design; explicit, not silent)."))
# scenario- and year-stamped output folder: NT-2040 keeps the historical name (byte-identical
# default); other years/scenarios get their own folder so runs can never overwrite each other and
# every CSV self-identifies by path. Examples: NT-2030 -> ..._2030 ; HEV-2040 -> ..._hev ;
# HEV-2035 radial -> ..._2035_hev ; NT-2040 hub -> ..._obz.
_year_suffix = "" if SELECTED_YEAR == 2040 else f"_{SELECTED_YEAR}"
_mode_suffix = {"dispatch_snapshot": "_dispatch", "investment_snapshot": "",
                "greenfield_snapshot": "_greenfield"}[MODEL_MODE]
_pathway_suffix = f"_{TYNDP2024_PATHWAY.lower()}" if ENABLE_INVESTMENT else ""
OUTPUT_DIR = REPO / ("tulipa_input_north_sea_2026" + _year_suffix + _scen_suffix
                     + _pathway_suffix + _mode_suffix)

# ---------------------------------------------------------------- perimeter (switchable)
# PERIMETER selects the modelled footprint. "north_sea" reproduces the original 7-node build
# byte-for-byte; "ring" is the pan-European footprint = every node with FULL data coverage
# (electricity demand + PEMMDB generation + Line-data grid links + node-list entry), derived from
# the Step-1 coverage matrix (intermediate_2026/coverage_matrix_ALL.csv). The ONLY place the
# footprint is defined — every reader scopes off COUNTRY_PREFIXES / ONSHORE_NODES via in_scope().
PERIMETER = "ring"   # "north_sea" | "ring"

# Nodes EXCLUDED from "ring" despite a PEMMDB file, because they fail a coverage column (Step 1):
#   FR15, LUF1, LUV1            -> no electricity-demand sheet / not in node list (gen-only artifacts)
#   AZ,DZ,EG,GE,IL,LY,MA,PS,SA,TN -> external (no demand, not in node list): stay as the boundary edge.
_RING_ONSHORE = [
    "AL00", "AT00", "BA00", "BE00", "BG00", "CH00", "CY00", "CZ00", "DE00", "DKE1", "DKW1",
    "EE00", "ES00", "FI00", "FR00", "GR00", "GR03", "HR00", "HU00", "IE00",
    "ITCA", "ITCN", "ITCS", "ITN1", "ITS1", "ITSA", "ITSI", "LT00", "LUG1", "LV00",
    "MD00", "ME00", "MK00", "MT00", "NL00", "NOM1", "NON1", "NOS1", "NOS2", "NOS3",
    "PL00", "PT00", "RO00", "RS00", "SE01", "SE02", "SE03", "SE04", "SI00", "SK00",
    "TR00", "UA00", "UK00", "UKNI",
]

_PERIMETERS = {
    "north_sea": dict(
        country_prefixes=["NL", "BE", "DE", "UK", "DK"],
        onshore_nodes=["NL00", "BE00", "DE00", "UK00", "UKNI", "DKE1", "DKW1"],
        # out-of-perimeter neighbours imported as priced slabs (mutually exclusive with the full set)
        boundary_nodes={"FR": ["FR00"], "NO": ["NOS2", "NOSF"], "SE": ["SE03", "SE04"]},
        boundary_price={"FR": 50.0, "NO": 30.0, "SE": 35.0},
    ),
    "ring": dict(
        country_prefixes=sorted({n[:2] for n in _RING_ONSHORE}),
        onshore_nodes=_RING_ONSHORE,
        # Almost all of interconnected Europe is now internal. The only remaining external
        # neighbours are the North-African / Middle-Eastern / Caucasus nodes (DZ, MA, TN, LY, EG,
        # IL, PS, SA, AZ, GE), which ship NO demand sheet and are NOT in the node list -> they are
        # left as un-modelled external borders (their import edges are dropped, NOT fabricated with
        # a made-up price). Boundary set is EMPTY so it can never overlap the full perimeter.
        boundary_nodes={},
        boundary_price={},
    ),
}
_P = _PERIMETERS[PERIMETER]
# Country prefixes used by common.in_scope() (filters demand, H2, SMR, storage, H2 cross-border)
COUNTRY_PREFIXES = _P["country_prefixes"]
# Onshore electricity market nodes in scope (offshore folded radially into these)
ONSHORE_NODES = _P["onshore_nodes"]

# ---------------------------------------------------------------- weather year (single, first build)
# The demand / PECD sheets carry many weather scenarios as columns "WS###".
# FIRST BUILD: a single average/central year. If exactly one WS column is
# populated we use it; otherwise we pick the central one. Never hardcoded past here.
# The ONE canonical weather column, pinned explicitly (2026-07 input audit). TYNDP NT+ 2040 runs
# exactly three climate years — WS065=CMR5_2039, WS071=ECE3_2035, WS077=ECE3_2041 (the only
# populated columns in the demand files, and the three the KPI dashboard reports). Demand/heat/
# thermal files are populated ONLY for those three, so the old central-populated heuristic picked
# WS071 there — but PECD VRE and hydro files are populated for ALL 30 columns, where the same
# heuristic silently picked WS076 (ECE3_2040, a 10-22% windier year in NW-EU): RES/hydro weather
# did not match demand weather. Pinning WS071 here aligns every input family on one climate year;
# files where WS071 is absent/empty fall back to the central populated column (flagged).
# The canonical climate realization per TARGET YEAR = the MAX-WEIGHT representative from the
# TYNDP weather-year selection (Methodology Annex III + DataTables Table 35). Defined as
# (climate model, projected year) — NOT as a WS label — because WS numbering restarts per horizon
# window (2030:WS001-030 over 2025-34; 2035:WS031-060 over 2030-39; 2040:WS061-090 over 2035-44;
# 2050:WS091-120 over 2045-54; within a window: CMR5 block, then ECE3, then MEHR). The selector in
# common.select_weather_column translates (model, projyear) into the right WS label FOR EACH FILE'S
# OWN WINDOW — so e.g. IE00's 2035-window fallback file resolves ECE3_2035 to WS046 by construction.
_CANONICAL_CLIMATE = {          # year: (model, projected year, Table-35 weight)
    2030: ("CMR5", 2027, 0.63),
    2035: ("CMR5", 2036, 0.43),
    2040: ("ECE3", 2035, 0.40),   # tied with WS077/ECE3_2041 at 0.40; WS071 kept (continuity)
    2050: ("CMR5", 2046, 0.57),
}
CANONICAL_MODEL, CANONICAL_PROJYEAR, CANONICAL_WEIGHT = _CANONICAL_CLIMATE[SELECTED_YEAR]
WS_WINDOW = {1: 2025, 31: 2030, 61: 2035, 91: 2045}   # window base WS number -> first projected year
_MODEL_IDX = {"CMR5": 0, "ECE3": 1, "MEHR": 2}
_own_base = {2030: 1, 2035: 31, 2040: 61, 2050: 91}[SELECTED_YEAR]
CANONICAL_WS_LABEL = f"WS{_own_base + _MODEL_IDX[CANONICAL_MODEL]*10 + (CANONICAL_PROJYEAR - WS_WINDOW[_own_base]):03d}"
WEATHER_TAG = ("single weather year - not probability-weighted, "
               "not for adequacy conclusions")

# ---------------------------------------------------------------- physics constants
GJ_PER_MWH = 3.6                  # 1 MWh = 3.6 GJ  (heat-rate / fuel-price unit bridge)

# CO2 price seed comes from the per-scenario price workbook (TYNDP value), not here.

# ---------------------------------------------------------------- run controls
# Investment (RES value sweep Gate A, 2026-07-16 — was a dead register flag, now real):
# ON -> investment_pipeline.apply() makes {node}_Gas_CCGT_new, {node}_Gas_OCGT_new and
# {node}_Nuclear investable SYMMETRICALLY (base and every sweep arm; sweep spec cardinal
# rule 1), with annuity inputs from costs_harmonised.csv (real 2024 EUR, r=4% real,
# gas 25/25y, nuclear 30/60y — Gates B/C signed). Nuclear is a user-decided deviation
# from the sweep spec's default and uses TYNDP2024 National Trends node/year caps below.
# dispatch_snapshot disables this; both investment snapshot modes enable it.
INVESTMENT_COSTS_CSV = REPO / "costs_harmonised.csv"
# Greenfield gas: investment_pipeline automatically adds a zero-initial matching *_new option
# wherever an *_old CCGT/OCGT fleet exists but the TYNDP snapshot has no new row. This ensures
# an existing technology remains available for future investment. Nodes listed here are EXTRA
# overrides for cases with no old fleet; NL00 is retained explicitly for sweep continuity.
GREENFIELD_GAS_NODES = ["NL00"]

# ---------------------------------------------------------------- investable selection
# >>> THE KNOB: which technologies the optimiser may BUILD. <<<
# Assets are matched on the name suffix "_{stem}" ({node}_Gas_CCGT_new etc.);
# offshore wind also matches hub-profile assets (_Wind_Offshore_<hub>). _MR
# must-run splits are never made investable. Every stem listed here must have rows in
# costs_harmonised.csv — regenerate via extract_technology_costs.py (its
# CANDIDATES table defines cost source, discount rate and lifetimes per stem).
#
# H2 storage, the single collapsed electrolyser, new four-hour utility batteries, and
# VRE technologies are investable by default. Final Supply Inputs caps the supported set.
# Offshore wind candidates follow TYNDP2026 source geography/profiles and use country-total
# LOW/HIGH ceilings from TYNDP2024 Final Supply Inputs sheet 1.3.
# Hydrogen CCGT/OCGT options are synthesised at every electricity node whose country has an H2
# demand bus; source-fleet technology parameters are retained and additions remain uncapped.
INVESTABLE_TECHS: list = ["H2_Storage_Daily", "H2_Storage_Monthly", "Electrolyser",
                          "Battery_Storage_4h", "Steam_methane_reformer",
                          "Steam_methane_reformer_CCS", "Wind_Onshore",
                          "Wind_Offshore", "Solar_Photovoltaic", "Solar_Rooftop", "Nuclear",
                          "Gas_CCGT_new", "Gas_OCGT_new", "Gas_CCGT_CCS",
                          "Hydrogen_CCGT", "Hydrogen_OCGT"]
# Nuclear is fixed at its SELECTED_YEAR fleet whenever the brownfield baseline is an earlier year.
if EXISTING_CAPACITY_YEAR != SELECTED_YEAR:
    INVESTABLE_TECHS = [t for t in INVESTABLE_TECHS if t != "Nuclear"]

# Intentionally fixed: Biofuel rows are converted portions of existing host plants, not a
# homogeneous new-build technology. Other_RES combines small biomass, geothermal, marine and
# waste behind one node-level capacity/profile, so one CAPEX would create a fictitious technology.
# Neither category is added to INVESTABLE_TECHS unless the source fleet is disaggregated first.

# Preset 1 — the RES-value study set (all readiness gates signed):
# INVESTABLE_TECHS = ["Gas_CCGT_new", "Gas_OCGT_new", "Nuclear"]

# Preset 2 — everything currently supported (producer-type technologies):
# INVESTABLE_TECHS = ["Gas_CCGT_new", "Gas_OCGT_new", "Nuclear",
#                     "Wind_Onshore", "Solar_Photovoltaic", "Solar_Rooftop",
#                     "Wind_Offshore"]
#
# Existing Battery_Storage fleets use the PEMMDB "Battery Utility Scale" rows, retain their
# source MWh/MW ratios, and are dispatch-only. Residential batteries are excluded.
# New utility battery options use the separate Battery_Storage_4h stem: 1 MW / 4 MWh,
# 90% round-trip efficiency, and bundled TYNDP CAPEX/FOM per MW. Hydro storage remains
# unsupported as investable because it requires site-specific potential and inflow data.
# Electrolysers use the single asset stem "Electrolyser" after dispatch aggregation.
# Onshore PEM is the representative cost technology, with 7% real WACC, 25-year economic
# and technical lifetimes. Source costs are per MW_e and are converted to the model's MW_H2
# capacity basis using each node asset's weighted source efficiency. Final Supply Inputs has
# no electrolyser capacity trajectory, so these candidates are uncapped.
# Zero-initial 1 MW_H2 options are added at every electricity node that has a corresponding
# country H2 demand bus; nodes without source capacity use the existing fleet's aggregate
# MW_H2/MW_e efficiency for the selected snapshot.
# SMR and SMR-CCS use separate 1 MW_H2 investment options at every H2 demand node. Both use
# TYNDP 2024's 2017-EUR SMR base costs, inflated to 2024 with Eurostat EU27 HICP; CCS applies
# ETM's 33.7% investment uplift. SMR uses TYNDP's 4% WACC; CCS uses 7% as a new technology;
# both use 25-year lifetimes. No separate CCS FOM is available, so SMR FOM is reused. CCS is
# LOW confidence because ETM's cost uplift represents 66.9% capture while TYNDP dispatch
# retains 90% capture.
# H2 Daily/Monthly storage derives CAPEX and FOM per MW of source charging capacity, then
# translates them onto Tulipa's single fixed-ratio storage investment variable.

# Optional per-tech build caps: stem -> {year: MW per node per snapshot}, with
# per-node multipliers. Stems without an entry are UNCAPPED (watch sweep check V6).
INVESTMENT_LIMITS_MW = {}
INVESTMENT_LIMIT_NODE_FACTOR = {}

# Capacity ceilings come from TYNDP2024 Final Supply Inputs for solar, wind and nuclear.
# DE selects LOW and GA selects HIGH. Solar total PV is split into rooftop/utility with the
# workbook's rooftop share. Offshore rows are aggregated by country because offshore zones
# are folded into host-zone profile assets. The sheet 1.6 utility-battery trajectory is
# explicitly NOT used as a ceiling: it is no longer realistic against TYNDP2026/NCEP capacities,
# so new four-hour utility batteries remain uncapped.
# The workbook has no electrolyser capacity trajectory, so electrolysers remain uncapped.
# The workbook has no H2-storage, SMR, gas, CCS or hydrogen-turbine potentials.
ENABLE_TYNDP2024_SUPPLY_LIMITS = True

# H2 storage uses one assumed energy-CAPEX series (EUR/MWh) and FOM as a share of CAPEX.
# Costs are calculated from each node's source charge power and energy capacity; there is no
# separate power CAPEX. TYNDP2024's "Additional techno-economic
# parameters" leaves hydrogen-storage CAPEX/OPEX/FOM blank and supplies only a 40-year
# assumed lifetime. The same provisional series is applied to Daily and Monthly because
# the TYNDP2026 H2 STORAGES workbook identifies flexibility, not physical storage technology.
H2_STORAGE_INVESTMENT_COSTS = {
    2030: {"energy_capex_eur_per_mwh": 2000.0},
    2035: {"energy_capex_eur_per_mwh": 1750.0},
    2040: {"energy_capex_eur_per_mwh": 1500.0},
    2045: {"energy_capex_eur_per_mwh": 1350.0},
    2050: {"energy_capex_eur_per_mwh": 1200.0},
}
H2_STORAGE_FIXED_OPEX_SHARE = 0.02
# TYNDP 2024 classifies hydrogen storage in ETM as a new/immature technology and uses
# 7% WACC: https://tyndp2024.energytransitionmodel.com/scenario/costs/wacc/weighted-average-cost-of-capital-wacc
# The source cost table does not provide lifetimes; 40 years economic and technical life
# are explicit modelling assumptions applied equally to Daily and Monthly storage.
H2_STORAGE_DISCOUNT_RATE = 0.07
H2_STORAGE_ECONOMIC_LIFETIME_Y = 40
H2_STORAGE_TECHNICAL_LIFETIME_Y = 40
ENABLE_HEAT_HHP = True            # Register: include HHPs (two heat nodes/country)
ENABLE_DSR = True                 # Register: DSR as priced producer
# PEMMDB 'Other RES' sheet (Small Biomass/Geothermal/Marine/Waste): must-run-like producer per
# node with the sheet's own hourly output series as availability ceiling, SRMC 0. OFF -> the
# ~35-47 GW / ~197 TWh (EU27, 2030) category is absent (the pre-fix state).
ENABLE_OTHER_RES = True
# PEMMDB Thermal biofuel columns ('Number of biofuel units'/'Biofuel usage [%]'/'Custom biofuel
# price'): split biofuel-converted units out of their host fuel row into {node}_Biofuel_* assets
# (capacity prorated by UNIT share, matching the TYNDP dashboard's biofuel capacity; usage% =
# biofuel ENERGY share -> co-firing rows get a blended fuel price and prorated host-fuel CO2).
# OFF -> converted units stay (incorrectly) priced as their host fossil fuel (pre-fix state).
ENABLE_BIOFUEL_SPLIT = True
# No biofuel commodity price is published in TYNDP 2026 (T5 has none; biomethane ~14 EUR/GJ
# would put biofuel ABOVE gas-with-CO2, contradicting methodology Table 24 which ranks
# Biofuels 4th: below gas, above nuclear, and the observed near-baseload NL/BE biofuel FLH).
# Default chosen to land fleet SRMC ~55-65 EUR/MWh at coal-plant efficiencies (0.40-0.46) =
# rank-4 placement. TUNABLE KNOB - flagged in the audit trail; PEMMDB per-unit custom prices
# (Danish nodes) override it wherever provided.
BIOFUEL_PRICE_EUR_PER_GJ = 7.0
# PEMMDB Thermal 'MUST RUN OBLIGATIONS' (monthly must-run unit counts): adopted ONLY for the
# (year, country, fuel-KPI) cells where the hard interpretation (obligated units at min-stable,
# every hour) reconciles with the TYNDP dashboard's own generation (ratio <= 1.0; see
# mustrun_validated_cells.csv, generated 2026-07-14 from the calibration sweep). INVALID cells
# (e.g. DE Hydrogen GT: 2.1x the dashboard energy) are SKIPPED — the PLEXOS semantics there are
# evidently softer and are on the ENTSO-E clarification list. Implementation: obligated units
# split into a '<asset>_MR' sub-asset with unit_commitment='none' + min_operating_point scaled
# to the MINIMUM monthly obligation (hard hourly floor) + min_energy_timeframe_partition =
# the full seasonal obligation energy (annual minimum; our timeframe has one annual partition).
ENABLE_MUST_RUN = True
ENABLE_EV_AS_LOAD = True          # Register/gap: EV folded into exogenous demand
# The EV_FIXED files hold ONLY the fixed (imposed) charging share, split by LOCATION
# (street -> MARKET file, home -> PROSUMER file). The flexible/optimised share is endogenous
# in PLEXOS and exists in NO time-series file. Until Tulipa models demand response, we add the
# flexible share back as ADDITIONAL FIXED load, grossing the fixed series up PER NODE by
# flex/(1-flex), where the flex fraction is read from EV_FLEX_SHARE.xlsx (never hardcoded; for
# NL/DE/BE 2040 it is 50% -> factor 1.0 -> EV energy doubles, matching the ETM passenger total).
# Flip EV_FLEX_AS_FIXED=False once DSR / flexible-EV exists, and route that energy to a shiftable
# asset instead of folding it into fixed demand (otherwise the flexible half is silently dropped).
EV_FLEX_AS_FIXED = True
EV_FLEX_TAG = ("flexible passenger-EV charging added back as FIXED load, per-node gross-up "
               "flex/(1-flex) read from EV_FLEX_SHARE — interim until Tulipa models demand "
               "response; reuses the fixed profile shape (overstates peak coincidence; "
               "conservative on storage/peaker need).")
# Storage efficiencies (Task H — avoid lossless wash trades). Per-flow (charge & discharge);
# round-trip = product. PHS ~0.875x0.875=0.766 RTE; battery defaults if PEMMDB has none.
PHS_FLOW_EFFICIENCY = 0.875       # pumped-hydro charge & discharge (matches OBZ reference)
BATTERY_DEFAULT_RTE = 0.90        # used only if PEMMDB battery efficiency is missing
# ---------------------------------------------------------------- hydro reservoir levels
# Initial storage level for inflow-fed hydro storages, as a FRACTION of reservoir energy
# capacity, read from the WEEK-1 row of the TYNDP Hydro Constraints file
# (Hydro-Inflow/.../Hydro Constraints/{year}/{node}_Hydro_Constraints_{code}_{year}.csv).
# Both options are data-sourced; nothing is invented.
#   "week1_max" : MAX_RES                 — behaviour before 2026-08-04. MAX_RES is the weekly
#                                           regulatory CEILING, so the year starts pinned to the
#                                           top of the allowed band (mean ~0.78 across the 18
#                                           seeded assets, range 0.50-0.945).
#   "week1_mid" : 0.5*(MAX_RES+MIN_RES)   — chosen 2026-08-04. Starts inside the regulatory band
#                                           instead of on its ceiling, removing ~2-4 TWh of
#                                           early-horizon "free" stock on the large Nordic
#                                           reservoirs. Also gives the spill pre-simulation in
#                                           hydro_pipeline more headroom (spill can only fall).
# If a file supplies MAX_RES but no usable MIN_RES the build FLAGS it and falls back to
# week1_max — MIN_RES is never assumed to be 0.
HYDRO_INITIAL_LEVEL_RULE = "week1_mid"
# Wire the weekly MIN_RES/MAX_RES series as Tulipa min_storage_level / max_storage_level
# profiles (only for assets whose constraints file actually carries both columns; 18 assets
# in the 2026 dataset — 14 reservoirs + 4 open-loop pumps). OFF -> level bounds unenforced
# (historical behaviour), initial level unaffected.
ENABLE_HYDRO_LEVEL_BOUNDS = True
# DELIBERATE, DOCUMENTED overrides of published Hydro Constraints level values. Empty by
# default — every other asset uses the file verbatim. Each entry is a modelling judgement that
# must be defensible on its own; the build logs every applied override.
#   ("CH00","HOL"): the TYNDP file gives MIN_RES == MAX_RES == 0.5 for all 53 weeks, which PINS
#   the Swiss open-loop pump's level and makes it inert storage (it cannot shift any energy).
#   Read as a data artefact rather than a real operating rule, the CEILING is raised to 1.0 so
#   the pump can fill; the 0.5 floor is kept as published. Decided 2026-08-04.
HYDRO_LEVEL_OVERRIDES = {("CH00", "HOL"): {"MAX_RES": 1.0}}
# Tulipa's use_inter_period_constraints=True routes a storage asset to the INTER-PERIOD level variable, which is
# indexed by timeframe periods — it drops the hourly level variable entirely. That is only
# meaningful with a MULTI-period timeframe. This build ships ONE annual period (timeframe-data =
# <year>,8760,1), so a seasonal asset gets a single level variable for the whole year and no
# hour-to-hour level accounting: observed on NLh2_H2_Storage_Monthly in the 2040 solve, whose
# implied level swings -24.6/+21.4 TWh against a 7.5 TWh nameplate (i.e. it delivers hydrogen it
# never stored). True -> force every storage onto the hourly rep-period machinery used by the
# other 88 storages, so its level is bounded by its own energy capacity.
# Set False only once a genuine multi-period timeframe (+ assets-timeframe-profiles) exists.
H2_STORAGE_SEASONAL_AS_HOURLY = True
ENABLE_H2_IMPORT_BACKSTOP = True  # H2 load-shed producer priced at the H2 import (commodity) price
H2_IMPORT_MARKUP = 1.0            # multiply the H2 commodity price (1.0 = import price as-is)
# TYNDP two-band extra-EU H2 imports (H2 IMPORTS GENERATORS PROPERTIES/PROFILES): LTC band at
# 0 EUR/MWh (take-or-pay, capped by contract/profile) + flexible band at corridor marginal cost.
# When ON, the flat 71.9 backstop above is DISABLED (it would underprice the marginal bands);
# feasibility stays guaranteed by the universal ENS at VoLL.
ENABLE_H2_IMPORT_BANDS = True
# Offshore wind hubs (PEMMDB *_OFF nodes): how to represent them.
#   "radial" — fold each hub's wind onto its host onshore zone; add the hub's external cables to
#              that zone's interconnectors (simple; pools capacity at the onshore node).
#   "hub"    — model each hub as its own zero-demand node with its wind + real cables to neighbours
#              (faithful topology; enforces each hub's own cable limits).
# DEFAULT = "radial" (multi-year brief 1.6d: onshore bidding zones only; OBZs excluded as ZONES but
# their offshore wind + external cables are RE-MAPPED onto the adjacent onshore zone — capacity is
# preserved and quantified in the run log, never silently dropped). Set "hub" to model OBZs.
OFFSHORE_HUB_MODE = "radial"
# Hub mode = offshore bidding zones (each cabled hub its own zero-demand zone with real cables).
# It writes to a SEPARATE folder so the radial dataset is never overwritten — appended AFTER the
# scenario stamp, so e.g. NT+hub -> ..._obz, HEV+radial -> ..._hev, HEV+hub -> ..._hev_obz.
if OFFSHORE_HUB_MODE == "hub":
    OUTPUT_DIR = OUTPUT_DIR.with_name(OUTPUT_DIR.name + "_obz")
# Boundary electricity imports from out-of-perimeter neighbours (sourced from the active perimeter).
ENABLE_BOUNDARY_IMPORTS = True
BOUNDARY_NEIGHBOR_NODES = _P["boundary_nodes"]   # external node(s) -> country tag (empty for "ring")
BOUNDARY_IMPORT_PRICE = _P["boundary_price"]     # EUR/MWh representative import price (tunable knob)

# Guardrail #3 (mutual exclusion): a country must never be both a full perimeter node AND a priced
# boundary import — that double-counts it. Assert the boundary tags don't intersect the full set.
_boundary_full_overlap = {cc for cc in BOUNDARY_NEIGHBOR_NODES
                          if any(n[:2] == cc for n in ONSHORE_NODES)}
assert not _boundary_full_overlap, (
    f"PERIMETER '{PERIMETER}': boundary neighbours {_boundary_full_overlap} are also modelled as "
    "full nodes — remove them from BOUNDARY_NEIGHBOR_NODES/BOUNDARY_IMPORT_PRICE (no double-count).")

# Unit-commitment core (PEMMDB Thermal: Number of units / Min stable power / Ramp rates).
# OFF -> exactly the current LP build (thermal = one aggregated unit, no UC fields).
# ON  -> per-unit capacity (total/units) + initial_units = unit count, unit_commitment method,
#        min_operating_point (= min stable %/100) and ramping limits (MW/h -> p.u./h of unit size).
# Assets missing min-stable/ramps in PEMMDB keep those fields empty (schema defaults; flagged) —
# no fabricated values. Min up/down times & start-up costs exist in PEMMDB_CommonData but have NO
# Tulipa construct in this schema -> NOT included (documented gap).
# Endogenous synthetic fuels (TYNDP NT+ replication): 2 EU demand nodes (sng / e-liquids, flat,
# MWh H2-equivalent) + per-country synthesis conversions drawing from the SHARED {cc}h2 nodes
# (corridor caps from SYNTHETIC FUEL LINES 2026.xlsx) + unconstrained imports at the TYNDP offer
# prices. CO2/BECCS handled as a post-check (signed off), not explicit flows. OFF -> baseline.
ENABLE_SYNFUELS = True

ENABLE_UNIT_COMMITMENT = True
UC_METHOD = "basic"               # schema oneOf: 'none' | 'basic' | '3var'
UC_INTEGER_UNITS = False          # False = relaxed (LP) units_on — recommended first; True = MILP

# Universal Energy-Not-Served (ENS) backstop — mirrors the 2024 build.
# One 'ens' producer wired by transport flow to EVERY electricity & hydrogen demand
# node, so the balance can always close; unmet demand shows up as ens usage in results.
ENABLE_ENS = True
ENS_CAPACITY_MW = 1_000_000.0     # huge -> never the binding limit (2024 value)
# VoLL raised 1000 -> 5000 (sweep Gate A decision, 2026-07-16): 1000 was a 2024-build
# placeholder BELOW the defensible VOLL band (3000-10000) and INVERTED below real DSR
# activation prices (EE00 2000, HR00 2999, NL00 1245.6 in 2030) -> the model shed load
# before dispatching declared demand response. 5000 restores the backstop ordering:
# every real generator / DSR band / import price sits below it. Applies to electricity
# ENS, hydrogen ENS and heat shed alike (all three read this constant).
# NOTE: changes the base — all pre-2026-07-16 result exports are on the old 1000 basis.
ENS_PRICE_EUR_PER_MWH = 5000.0

# Approximations / deviations accumulated at runtime for the final audit
INHERITED_ASSUMPTIONS: list[str] = []
APPROXIMATIONS: list[str] = []

def note_assumption(msg: str) -> None:
    if msg not in INHERITED_ASSUMPTIONS:
        INHERITED_ASSUMPTIONS.append(msg)

def note_approximation(msg: str) -> None:
    if msg not in APPROXIMATIONS:
        APPROXIMATIONS.append(msg)
