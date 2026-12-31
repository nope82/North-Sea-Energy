# Tulipa TYNDP 2026 pipeline — snapshot WITH investment (2026-07-19)

Self-contained copy of the Python pipeline that converts TYNDP 2026 ENTSO-E data
into TulipaEnergyModel v0.23.2 input CSVs. It supports dispatch, investment from
the previous native TYNDP horizon, and greenfield investment snapshots. Costs
are in real 2024 EUR and VoLL is 5000 EUR/MWh.

Builds TulipaEnergyModel **v0.23.2** input CSVs from the TYNDP 2026 data bundle.
The Julia/Tulipa solve is a separate step — this repo only writes the inputs.

## What's fixed in this snapshot

**Electrolyser capacity units** (inherited, by Sander Blom — `capacity_pipeline.py:378-419`)
PEMMDB gives electrolyser capacity as electrical input (MW_e), but Tulipa caps a
conversion asset on its **output**, so the number was acting as a hydrogen ceiling and
every electrolyser was ~40% oversized. Now `capacity = MW_e × efficiency` (MW_h2).
Verified: pre-fix, five countries produced more H2 than physically possible (RO 147%,
HU 143%, BG 132%) — Romania implied 12,882 electrical full-load hours in an 8,760-hour
year. Post-fix: zero violations.
⚠️ **Our `asset.csv` capacity is now MW_h2; TYNDP publishes MW_e. Never compare them
directly** (2040: 180.8 GW_h2 here vs 243.6 GW_e published).

**Hydro reservoir level bounds** (`hydro_pipeline.py`, `config.ENABLE_HYDRO_LEVEL_BOUNDS`)
The weekly `MIN_RES`/`MAX_RES` series in the TYNDP *Hydro Constraints* files are now
emitted as Tulipa `min_storage_level` / `max_storage_level` profiles, for the 18 assets
that actually carry both columns (14 reservoirs + 4 open-loop pumps). Values are the
file's own 0–1 fractions — no rescaling, nothing invented. The other 50 inflow-fed
storages have no such data anywhere and keep Tulipa's defaults (0/1).

**Hydro initial level** (`config.HYDRO_INITIAL_LEVEL_RULE = "week1_mid"`)
Was week-1 `MAX_RES` — the top of the regulatory band. Now `0.5 × (MAX_RES + MIN_RES)`,
i.e. mid-band. Set `"week1_max"` to reproduce the old behaviour for an A/B.

**Spill pre-simulation, floor-aware** (`hydro_pipeline.py`)
Tulipa's storage balance has **no spill variable**, so water that cannot be stored or
turbined makes the model infeasible. The pipeline therefore removes structurally
un-storable inflow *from the input profile* (loudly flagged in the run log). It now
spills against the **enforced weekly ceiling**, and — critically — respects the **floor**,
which stops the reservoir discharging as freely as the simulation assumed. Missing that
made all seven 2050 runs infeasible (SE02 needed 1.275 TWh of spill, computed as 0).
The estimate now uses the original hourly inflows, assumes maximum generation, and
applies the existing 1% simulation-only margin to turbine and reservoir limits.
It anticipates falling weekly ceilings and spills incoming water earlier instead of
creating negative inflows. If the floor or initial level makes a later ceiling
unreachable under this estimate, the build fails; G9 also rejects negative inflows.
It does not add a spill variable or account for actual dispatch, so the resulting
inputs can still require additional spill or be infeasible in the full model.

**TYNDP H2 Adequacy Units** are included at the published node-level capacities in
`h2_adequacy_capacity.csv`. The TYNDP dashboards call them generic adequacy units and
do not specify a fuel or process. The model uses the explicit user-selected proxy
`SMR` in 2030/2035 and `SMR-CCS` in 2040/2050, with dispatch economics derived from
the nearest-year technology rows in `Hydrogen/SMR.xlsx`; the existing 90% CCS capture
assumption applies. This is not a TYNDP technology identification: it changes dispatch
merit order and assigns emissions relative to the dashboard's unspecified treatment.
The capacity CSV records source dashboard files and preserves multi-node allocations.

**H2 seasonal storage** (`config.H2_STORAGE_SEASONAL_AS_HOURLY = True`)
`NLh2_H2_Storage_Monthly` was the only `use_inter_period_constraints=true` asset, which routed it to the
inter-period level variable — meaningless under this build's single annual timeframe, so
it had no hourly level accounting and delivered hydrogen it never stored (level swung
−24.6 to +21.4 TWh against a 7.5 TWh nameplate). Now on the hourly machinery like every
other storage; in the solved 2040 run its level stays within 0.00–7.50 TWh.

## Usage

```bash
export TYNDP_DATA_2026="/path/to/TYNDP 2026"
for Y in 2030 2035 2040 2050; do TYNDP_YEAR=$Y python run.py; done          # central
for Y in 2035 2040; do for S in HEV LEV; do TYNDP_YEAR=$Y TYNDP_SCENARIO=$S python run.py; done; done
```

### Historical weather (optional)

Set `TYNDP_HISTORICAL_WEATHER` to a year from 1982 through 2016, and provide:

- `TYNDP_HISTORICAL_DEMAND_ROOT`: the TYNDP 2024 demand-data root, including
  `NT/Electricity demand profiles/<horizon>_National Trends.xlsx`.
- `TYNDP_HISTORICAL_PECD_ROOT`: the TYNDP 2024 PECD root with horizon folders.
- `TYNDP_HISTORICAL_HYDRO_ROOT`: the TYNDP 2024 hydro-inflow root with horizon folders.
- `TYNDP_NINJA_PV_NL`: the Dutch Renewables.ninja PV CSV.

For example, set those four paths and `TYNDP_HISTORICAL_WEATHER=1995` in the
environment before running `run.py`. The workflow uses 2030 historical inputs
for a 2030 target and 2040 historical inputs for later targets. It adjusts
electricity demand, wind, solar, hydro inflows and hybrid-heat demand using
historical patterns calibrated to TYNDP 2026 levels. Hydrogen demand, EV
profiles, heat-pump COP, hydro bounds and some other series retain their 2026
values. Missing historical data may use documented proxies or retain the 2026
profile. Wind and solar proxies use the same technology's most-correlated 2026
zone; Norwegian NOS1-3 use NOS0 historical profiles. Heat is estimated from a
monthly fit to 1995, 2008 and 2009 data, with daily factors capped at 0-3 before
re-levelling; it is not directly observed for every year. Dutch PV uses the
mean of the supplied Renewables.ninja columns, averaged with the previous hour
for time alignment; the first available hour is retained if there is no previous
value, and 29 February is removed to give 8,760 hours.

Historical runs use separate `_hw<year>` output folders and isolated
intermediate folders. Review `historical_weather_report.csv` and, when created,
`historical_weather_heat_fit.csv` in the output for sources, proxies and
fallbacks. Renewables.ninja data is CC BY-NC 4.0; cite Pfenninger and Staffell
(2016). With the historical-weather setting unset, the projected-weather
workflow is unchanged.

## Price-formation correction sets

`config.py` defines the individual switches and the `CORRECTION_SETS` dictionary,
which groups reviewed switch overrides. `apply_corrections()` applies the selected
set automatically when `config.py` is imported. The selection is controlled by
`TYNDP_CORRECTIONS`; it defaults to `baseline`. The optional `C3` set enables
the reviewed hub, transit, must-run, and seasonal-outage settings. Available sets are `baseline`, `C1`, `C2`,
`C2M6`, `C3`, and `C4`. See
[`docs/price_review_corrections.md`](docs/price_review_corrections.md) for each
set's contents.

To use the values assigned directly to the switches in `config.py`, select
`baseline`. It is an empty override set: it does not replace those values. Set it
in `config.py` before `apply_corrections()` runs:

```python
CORRECTIONS = "baseline"
```

Or select it for one run with the environment variable (which takes precedence
over the default in `config.py`):

```bash
TYNDP_CORRECTIONS=baseline python run.py
```

With no override, `baseline` leaves the individual `config.py` switch values as
assigned. Selecting `C3` overrides some of them: for example, it changes `OFFSHORE_HUB_MODE` from
`"radial"` to `"hub"`, so its output folder is stamped with `_obz_C3`.
In this repository, `baseline` leaves Polish virtual electricity nodes and H2
transit nodes disabled. `C1` enables both, but, like every non-baseline set,
also keeps electrolyser configurations separate instead of collapsing them.
Enabling H2 transit nodes also gives them ENS backstop links when ENS is enabled.

### Electrolyser aggregation (user decision)

With `CORRECTIONS="baseline"`, the capacity pipeline collapses the PEMMDB
e-market, Z1, shared-RES, dedicated-RES, and offshore electrolyser rows into one
electrolyser asset per model node. It sums electrical-input and hydrogen-output
capacity separately, then uses their ratio as aggregate efficiency; the build
prints a warning and records this choice in its assumptions. With any non-baseline
correction set (including C3), configurations remain separate so correction
logic can preserve hub-specific routing. The build also prints and records that
choice. This is an explicit modeling decision, not an automatic schema rule.

### Battery extraction

Set `BATTERY_EXTRACTION_MODE` in `config.py` to select the PEMMDB battery row:

- `"total"` (default): use Battery Total, including residential and utility-scale batteries.
- `"utility_scale"`: use only Battery Utility Scale, excluding residential batteries.

Both modes retain the asset name `<node>_Battery_Storage` and use the selected
row's power, energy capacity, and efficiency. If the selected row is absent or
has no positive power capacity, no existing battery asset is created; there is
no fallback to the other mode. Separate `Battery_Storage_4h` investment options
are unaffected.

## Build a greenfield investment snapshot

In PowerShell, from the repository root:

```powershell
$env:TULIPA_MODEL_MODE = "greenfield_snapshot"
$env:TYNDP_YEAR = "2040"
& .\.venv\Scripts\python.exe run.py
```

This writes `tulipa_input_north_sea_2026_de_greenfield/`. Change
`TYNDP_YEAR` to 2030, 2035, or 2050 as needed. The selected-year demand,
weather, topology, and economics are retained. Existing hydro storage remains
fixed, including its inflows and initial levels; other existing generation,
conversion, and storage units are set to zero. To avoid affecting later
terminal commands, clear the overrides with:

```powershell
Remove-Item Env:TULIPA_MODEL_MODE, Env:TYNDP_YEAR
```

For a previous-horizon investment snapshot, use `investment_snapshot` instead.
The baseline mapping is 2035 <- 2030, 2040 <- 2035, and 2050 <- 2040; a 2030
investment snapshot is greenfield.

Electricity and hydrogen cross-border networks use the selected target year's
reference grid, independently of the starting fleet year. These network capacities
are fixed infrastructure in the snapshot; transmission and pipeline investment
are not enabled.

### Target-year capacity exception (investment snapshots)

In a previous-horizon investment snapshot the existing fleet comes from
`EXISTING_CAPACITY_YEAR`, **except** for the following technologies, which take
their capacities from `SELECTED_YEAR` and stay fixed (non-investable):

| Category | Selection rule (seam columns) |
|---|---|
| Hydro | `hydro` set (RoR, reservoir, pondage, open/closed pumped storage) |
| Nuclear | `fuel` = Nuclear |
| Coal | `fuel` = Hard coal or Lignite (Oil shale is **not** included) |
| Biofuel on coal/nuclear hosts | `fuel` = Biofuel and `host_fuel` in the set above |
| DSR | `is_dsr` (`<node>_Demand_Side_Response`) |

Decisions:
- The thermal fuel set is `config.TARGET_YEAR_CAPACITY_FUELS`
  (`{"nuclear", "hard coal", "lignite"}`).
- Rows are selected by fuel/flag, not by asset name, so must-run `_MR` splits and
  biofuel splits follow their host plant even when the split differs between years.
  All baseline-year rows of these categories are dropped and replaced by the
  selected-year rows (`orchestrator._use_target_year_fixed`).
- `Nuclear` is removed from `INVESTABLE_TECHS` whenever
  `EXISTING_CAPACITY_YEAR != SELECTED_YEAR`; 2030, greenfield and dispatch runs
  keep the configured menu.
- Greenfield snapshots are unchanged: only hydro storage is retained there.

Example (2050 <- 2040): nuclear 150.3 GW, hard coal 10.0 GW, lignite 16.6 GW,
DSR 193.6 GW and hydro 319.0 GW are taken from 2050; all other assets keep their
2040 baseline. The per-category counts and MW are logged in `provenance.txt`.

## Batch builds (bash)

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

**`config.py: INVESTABLE_TECHS`** is the single decision point. The default set
contains these 16 supported technology stems:

- Storage and conversion: `H2_Storage_Daily`, `H2_Storage_Monthly`,
  `Battery_Storage_4h`, `Electrolyser`, `Steam_methane_reformer`, and
  `Steam_methane_reformer_CCS`.
- Renewables and nuclear: `Wind_Onshore`, `Wind_Offshore`,
  `Solar_Photovoltaic`, `Solar_Rooftop`, and `Nuclear`.
- Thermal generation: `Gas_CCGT_new`, `Gas_OCGT_new`, `Gas_CCGT_CCS`,
  `Hydrogen_CCGT`, and `Hydrogen_OCGT`.

List any supported subset to narrow the investment menu. Dispatch snapshots
ignore this menu and retain the dispatch-only behavior. In previous-horizon
investment snapshots `Nuclear` is dropped automatically, because its fleet is
fixed at `SELECTED_YEAR` (see *Target-year capacity exception*).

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
| `HYDRO_INITIAL_LEVEL_RULE` | `"week1_mid"` | `"week1_max"` = pre-fix behaviour |
| `ENABLE_HYDRO_LEVEL_BOUNDS` | `True` | emit min/max storage-level profiles |
| `HYDRO_LEVEL_OVERRIDES` | `{("CH00","HOL"): {"MAX_RES": 1.0}}` | documented deviation: the file pins MIN=MAX=0.5, freezing the pump |
| `H2_STORAGE_SEASONAL_AS_HOURLY` | `True` | route seasonal storage to hourly level accounting |
| `TULIPA_MODEL_MODE` | `investment_snapshot` | select dispatch, previous-horizon investment, or greenfield investment |
| `INVESTABLE_TECHS` | supported 16-technology set | ignored by dispatch snapshots; `Nuclear` dropped when the baseline year differs |
| `TARGET_YEAR_CAPACITY_FUELS` | `{"nuclear", "hard coal", "lignite"}` | thermal fuels whose fleet uses `SELECTED_YEAR` (plus hydro and DSR) |
| `ENS_PRICE_EUR_PER_MWH` | `5000` | was 1000, which sat *below* real DSR bids (HR 2999) |
| Per-tech build caps | TYNDP2024 residual total-ceiling headroom for solar, wind, and nuclear; batteries uncapped | investment_pipeline.py |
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
