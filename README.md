# Tulipa TYNDP 2026 pipeline — snapshot WITH investment (2026-07-19)

Self-contained copy of the Python pipeline that converts TYNDP 2026 ENTSO-E data
into TulipaEnergyModel v0.23.2 input CSVs, **with the investment module wired in**
(gas CCGT/OCGT + capped nuclear investable, costs in real 2024 EUR, r = 4% real,
VoLL 5000 EUR/MWh). Snapshot taken after all investment-readiness gates were
signed and the toy validation passed 11/11 (see docs/).

## What it needs (NOT included)

- The **TYNDP 2026 data folder** (PEMMDB, PECD, Demand, Heat, prices workbooks,
  '2.4. Draft Technology costs - TYNDP 2026 Scenarios.xlsx', ...).
  Point the env var `TYNDP_DATA_2026` at it.
- Python with pandas + openpyxl (the durable venv: `~/.tulipa_pipeline_venv`).
- The Julia/Tulipa solve is a SEPARATE step (TulipaEnergyModel v0.23.2); this
  pipeline only builds the input CSV folders.

## How to build the input folders

```bash
export TYNDP_DATA_2026="/path/to/TYNDP 2026"
for Y in 2035 2040 2050; do
  TYNDP_YEAR=$Y python run.py       # writes tulipa_input_north_sea_2026[_$Y]/
done
```

Each output folder gets a `provenance.txt` stamping scenario, year, investment
mode and VoLL. Guardrails run before export; **G10 (CRITICAL)** refuses any
build where an investable asset lacks lifetime/discount/cost (Tulipa would
silently charge full capex per year otherwise).

## Key files

| File | Role |
|---|---|
| run.py | entry point: orchestrator.assemble -> guardrails.gate -> export |
| config.py | ALL switches & user parameters (see below) |
| orchestrator.py | assembles the 13 Tulipa frames; calls investment_pipeline LAST |
| investment_pipeline.py | investment enrichment + NL00 greenfield gas synthesis |
| extract_technology_costs.py | ENTSO-E cost workbook -> costs CSVs (re-runnable) |
| costs_harmonised.csv | the model's cost interface (investable set, 2024 EUR) |
| guardrails.py | pre-export gates G1..G10 |
| make_res_sweep_scenarios.py | RES-value sweep scenario generator (NL VRE lever) |
| dump_emission_factors.py | per-asset EF/efficiency dump for post-processing |
| input-schemas-0.23.2.json | Direct Tulipa v0.23.2 input contract (column schema) |
| mustrun_validated_cells.csv | validated must-run cells (read from next to code) |

## Choosing what is investable (the colleague knob)

**`config.py: INVESTABLE_TECHS`** is the single decision point. The default
investment snapshot selects the supported storage, conversion, renewable and
generation expansion menu. Nuclear is omitted automatically when its target-year
fleet is fixed separately from the previous-horizon baseline.

How it works: assets are matched on the name suffix `_{stem}`; `_MR` must-run
splits and hub-folded offshore assets are never made investable. Costs,
lifetimes and the discount rate per stem come from `costs_harmonised.csv`. To
add a NEW technology to the menu: add its workbook row to `CANDIDATES` in
`extract_technology_costs.py`, re-run that script, then select the stem.

Caveats baked into the menu (see docs/cost_provenance.md):
- **Nuclear** — external LOW-confidence cost anchor; keep its build cap and the
  ±40% sensitivity.
- **Wind_Offshore** — capex excludes the export cable/station system; 30y
  lifetime is a convention, not a workbook value; hub-folded assets stay fixed.
- **Storage and conversion options use technology-specific cost wiring.** H2
  storage translates energy CAPEX through the source charging duration; batteries,
  electrolysers, SMR and hydrogen turbines have distinct candidate construction.
  Hydro remains fixed/non-investable without site-specific build potential.

## Other user-defined parameters (change -> re-run extractor if needed -> rebuild)

| Parameter | Value | Where |
|---|---|---|
| Discount rate (real, "the WACC") | 0.04 | extract_technology_costs.py: DISCOUNT_RATE_REAL |
| Technology menu (costs, confidence, lifetimes) | 14 producer stems plus H2 storage assumptions | extract_technology_costs.py: CANDIDATES / config.py |
| Nuclear capex/FOM (external, LOW conf) | 8.0/7.25/6.5/5.5 MEUR/MW; 120 kEUR/MW/a | extract_technology_costs.py: EXTERNAL_TECHS |
| Investment master switch | True | config.py: ENABLE_INVESTMENT |
| **Investable selection** | **Supported expansion menu; nuclear depends on snapshot baseline** | **config.py: INVESTABLE_TECHS** |
| Per-tech build caps | Nuclear: 1.6/3.2/6.4/12.8 GW per node (FR00 x2); others uncapped | config.py: INVESTMENT_LIMITS_MW / INVESTMENT_LIMIT_NODE_FACTOR |
| Greenfield gas nodes | ["NL00"] (only acts if a gas stem is selected) | config.py: GREENFIELD_GAS_NODES |
| VoLL / ENS price | 5000 EUR/MWh | config.py: ENS_PRICE_EUR_PER_MWH |

Full documentation: `docs/Investment_Pipeline_Summary.pdf` (4-page overview),
`docs/investment_mechanics.md`, `docs/cost_provenance.md`,
`docs/cost_conversion.md`, `docs/model_facts.md`.

## Solver note (from the sweep campaign)

CPLEX config that works for the solves: `LPMethod=4, Threads=8, ScreenOutput=1`.
If a run dies with CPLEX 1256 "Basis singular" (known for the 2035 base:
massively degenerate optimal face), re-run that folder with
`CPXPARAM_SolutionType => 2` added (barrier point, no crossover, interior duals)
and record it in the run manifest.
