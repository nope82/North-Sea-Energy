# Tulipa TYNDP 2026 pipeline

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
  TULIPA_MODEL_MODE=investment_snapshot TYNDP_YEAR=$Y python run.py
done
```

Output folder names carry year + scenario (2040 NT has no suffix, for historical reasons).
Guardrails G1–G10 run before export and stop the build on a CRITICAL failure.

**Always run the feasibility check before solving** — the guardrails do *not* catch the
floor/ceiling coupling that broke 2050:

```bash
python check_storage_level_feasibility.py tulipa_input_north_sea_2026 ...
```

## Key files

| File | Role |
|---|---|
| run.py | entry point: orchestrator.assemble -> guardrails.gate -> export |
| config.py | ALL switches & user parameters (see below) |
| orchestrator.py | assembles the 13 Tulipa frames; calls investment_pipeline LAST |
| investment_pipeline.py | candidate synthesis, costs, and investment ceilings |
| extract_technology_costs.py | ENTSO-E cost workbook -> costs CSVs (re-runnable) |
| costs_harmonised.csv | the model's cost interface (investable set, 2024 EUR) |
| guardrails.py | pre-export gates G1..G12 |
| make_res_sweep_scenarios.py | RES-value sweep scenario generator (NL VRE lever) |
| dump_emission_factors.py | per-asset EF/efficiency dump for post-processing |
| input-schemas-0.23.2.json | active Tulipa v0.23.2 input contract, selected by `config.TEMPLATE_JSON` |
| mustrun_validated_cells.csv | validated must-run cells (read from next to code) |

### RES sweep (optional)

Needs `ENABLE_INVESTMENT=True` and `INVESTABLE_TECHS` set (e.g. gas only) — the base must
carry the same investability as the arms, or level 1.00 isn't comparable.

```bash
python make_res_sweep_scenarios.py <year> <level>   # 15 combinations
python make_nlonly_scenarios.py [year]              # NL-only investable, drops Turkey
```

## Key config switches

## Choosing what is investable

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
splits are never made investable. In the default radial offshore mode, dedicated
offshore nodes are collapsed into their host onshore nodes, but the folded
`Wind_Offshore` assets remain distinct investment candidates. Costs, lifetimes
and the discount rate per stem come from `costs_harmonised.csv`. To add a NEW
technology to the menu: add its workbook row to `CANDIDATES` in
`extract_technology_costs.py`, re-run that script, then select the stem.

Caveats baked into the menu (see docs/cost_provenance.md):
- **Nuclear** — external LOW-confidence cost anchor; keep its build cap and the
  ±40% sensitivity.
- **Wind_Offshore** — capex excludes the export cable/station system; 30y
  lifetime is a convention, not a workbook value; radially folded assets are
  investable at their host onshore nodes when this stem is selected.
- **H2 Daily/Monthly storage** is supported with fixed source duration and
  EUR/MWh energy-capacity CAPEX. New utility batteries use a four-hour duration
  and deliberately have no TYNDP2024 total-capacity ceiling.
- **Electrolysers** are collapsed to one asset per model node and use onshore PEM
  costs, 7% real WACC and 25y lifetime. Source EUR/MW_e costs are converted to
  Tulipa's MW_H2 basis using each node asset's weighted source efficiency. A
  zero-initial option is added at every electricity node with a country H2 bus;
  nodes without source capacity use the snapshot fleet's aggregate efficiency.

## Key config switches

| Setting | Default here | Meaning |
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

## Known open items

- **50 of 68 inflow-fed storages have no level data anywhere** in the TYNDP set (incl.
  FI00, DE00, TR00, all Norwegian open pumps, all pondage). Bounded and unbounded fleets
  are therefore not symmetric — accepted deliberately; no series were invented.
- **Spill discards real energy**: 2050 loses ~5.4 TWh of Nordic inflow (NOS1 4.09,
  SE02 1.28) plus LV00's pre-existing 2.23 TWh. Defensible, but it is why 2050 hydro may
  read light against TYNDP. A cleaner long-term fix is a real spill flow to a sink node,
  which would also remove the forced-generation side effect.
- **Turbining columns unused**: `MAX_TURB`, `MIN_TURB`, `MAX_TURB_EN`, `MIN_TURB_EN`,
  `MAX_PUMP` are in the same files but their units are undocumented and don't reconcile
  with PEMMDB capacities. Deliberately not wired.
- **Conversion-capacity audit not finished**: the electrolyser fix is one instance of a
  general rule (a conversion asset's `capacity` must be in units of the carrier it
  produces). **Heat pumps were never checked** — with a COP of ~3.5, if their capacity is
  the electrical rating they are undersized ~3.5×. Worth doing before trusting heat results.
- **Electrolyser dispatch still ~33% above TYNDP** after the fix. Not a units problem:
  H2 demand ingestion is exact (NL 60.07 TWh vs TYNDP 60.07) and e-fuel demand matches
  (505.3 vs 505.29 TWh). The difference is that TYNDP *imports* ~315 TWh of e-fuels while
  this model synthesises them domestically. Check the `ELiq_Import`/`SNG_Import` prices.

Full detail: `docs/HYDRO_FINDINGS.md` (investigation + implementation + validation),
`docs/model_facts.md`, `docs/investment_mechanics.md`.
