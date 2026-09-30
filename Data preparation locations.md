# Data Preparation Locations

This is a source map for the Tulipa input CSVs produced by `run.py`. The active contract is [`input-schemas-0.23.2.json`](input-schemas-0.23.2.json), selected through `config.TEMPLATE_JSON`. [`orchestrator.py`](orchestrator.py) assembles the frames, applies optional sector/investment additions, materializes schema defaults, aligns each frame to the contract, and writes the CSVs.

## How to Trace a Column

1. Start with the CSV/table section below and locate the output column.
2. Follow its named builder or transform to the relevant pipeline file.
3. Check the schema-default note: a column can exist in the CSV without a pipeline explicitly assigning a value.

For example, `asset.csv.capacity_storage_energy` is assigned in `orchestrator.assemble()` from the internal `capacity_storage_mwh` value. That value is extracted for batteries and hydro in [`capacity_pipeline.py`](capacity_pipeline.py), and for hydrogen storage in [`hydrogen_pipeline.py`](hydrogen_pipeline.py). Non-storage assets are explicitly assigned zero. The internal source field is not the Tulipa output-column name.

## Pipeline Roles

| Module | Responsibility in the preparation path |
|---|---|
| [`capacity_pipeline.py`](capacity_pipeline.py) | Extracts TYNDP/PEMMDB supply assets and their intermediate capacities, storage sizes, and technical attributes. Includes thermal, batteries, wind, solar, hydro topology, Other RES, offshore hubs, and electrolysers. |
| [`hydrogen_pipeline.py`](hydrogen_pipeline.py) | Adds H2 storage and steam-methane-reformer supply rows. |
| [`demand_pipeline.py`](demand_pipeline.py) | Builds electricity/H2 demand assets and demand profiles. |
| [`techno_pipeline.py`](techno_pipeline.py) | Builds per-asset operating-cost, producer-efficiency, emissions-factor, and commodity-price data; `orchestrator.py` uses these to populate flow/asset commission and milestone rows. |
| [`connectivity_pipeline.py`](connectivity_pipeline.py) | Decides which non-transport flows connect supply, storage, conversions, and demand assets. |
| [`crossborder_pipeline.py`](crossborder_pipeline.py) | Builds electricity/H2 transport flows and boundary imports from reference grids. |
| [`vre_pipeline.py`](vre_pipeline.py) | Produces availability profiles for wind and solar from PECD data. |
| [`hydro_pipeline.py`](hydro_pipeline.py) | Produces hydro availability/inflow and storage-level profiles, plus hydro milestone values. |
| [`h2_import_pipeline.py`](h2_import_pipeline.py) | Optional two-band H2 import supply and availability profiles. |
| [`heat_pipeline.py`](heat_pipeline.py) | Optional HHP asset, flow, and demand-profile rows; appends directly to the Tulipa frames. |
| [`synfuel_pipeline.py`](synfuel_pipeline.py) | Optional synthetic-fuel asset, flow, and demand-profile rows; appends directly to the Tulipa frames. |
| [`investment_pipeline.py`](investment_pipeline.py) | Optional investment candidates, costs, limits, and flow/asset investment wiring; modifies assembled frames. |
| [`schema.py`](schema.py) | Creates table templates and applies non-null schema defaults before export. |

## Exported CSVs

The output filenames are registered in `orchestrator.FILENAME`. Columns listed below are the active schema columns. “Default” means `schema.materialize_defaults()` supplies the value (when configured) or the column remains blank; it is not necessarily populated by a source-data pipeline.

### `asset.csv` (`asset`)

| Column(s) | Creation / source |
|---|---|
| `asset`, `type` | Main supply rows are named/classified in [`capacity_pipeline.py`](capacity_pipeline.py), [`hydrogen_pipeline.py`](hydrogen_pipeline.py), and [`crossborder_pipeline.py`](crossborder_pipeline.py); demand rows in [`demand_pipeline.py`](demand_pipeline.py). [`orchestrator.py`](orchestrator.py) creates the main asset rows. Optional [`heat_pipeline.py`](heat_pipeline.py), [`synfuel_pipeline.py`](synfuel_pipeline.py), and [`investment_pipeline.py`](investment_pipeline.py) also create assets. |
| `capacity` | Final power/output capacity from internal `capacity_mw`; assigned by `orchestrator.py`. Supply values originate primarily in `capacity_pipeline.py` and `hydrogen_pipeline.py`; heat/synfuel/investment assets set it in their own builders. Thermal unit-commitment mode changes this to per-unit capacity; SMR uses 1 MW-H2 units. |
| `capacity_storage_energy` | `capacity_storage_mwh` mapped by `orchestrator.py`. Source: [`capacity_pipeline.py`](capacity_pipeline.py) (battery and hydro) and [`hydrogen_pipeline.py`](hydrogen_pipeline.py) (H2 storage). Non-storage asset builders assign zero. |
| `energy_to_power_ratio` | Internal `energy_to_power_ratio` mapped by `orchestrator.py`; calculated in `capacity_pipeline.py` and `hydrogen_pipeline.py`. Non-storage asset builders assign zero. |
| `use_inter_period_constraints` | Assigned by `orchestrator.py` from the internal storage flag `is_seasonal`; H2 storage seasonality is decided in `hydrogen_pipeline.py`. Heat/synfuel assets set false. |
| `min_operating_point`, `max_ramp_up`, `max_ramp_down`, `ramping`, `unit_commitment`, `unit_commitment_integer` | Optional thermal UC mapping in `orchestrator.py`, sourced from thermal rows in `capacity_pipeline.py` and gated by `config.ENABLE_UNIT_COMMITMENT`. Must-run assets also set `min_operating_point` in `orchestrator.py` from the must-run split in `capacity_pipeline.py`. Otherwise schema defaults apply. |
| `consumer_balance_sense` | Explicitly set for heat and synthetic-fuel consumers in [`heat_pipeline.py`](heat_pipeline.py) and [`synfuel_pipeline.py`](synfuel_pipeline.py); ordinary demand consumers leave it to the schema default (`==`). |
| `storage_method_energy`, `discount_rate`, `economic_lifetime`, `investment_integer`, `investment_integer_storage_energy`, `technical_lifetime`, `use_binary_storage_method`, `vintage_method` | Not sourced from TYNDP by the base asset builder; values come from schema defaults unless modified by investment logic/configuration. `storage_method_energy` is blanked by the base builder and normalized to its schema default. |

### `asset-both.csv` (`asset_both`)

| Column(s) | Creation / source |
|---|---|
| `asset`, `commission_year`, `milestone_year`, `initial_units`, `initial_storage_units`, `decommissionable` | Base values created alongside assets in `orchestrator.py`; demand, hub-bus, and ENS rows have dedicated blocks there. Heat/synfuel builders create their own rows. `investment_pipeline.py` adds commission-year rows and sets candidate initial units; baseline/year policy is also applied in `orchestrator.py`. |

### `asset-commission.csv` (`asset_commission`)

| Column(s) | Creation / source |
|---|---|
| `asset`, `commission_year`, `conversion_efficiency`, `investment_cost`, `fixed_cost`, `storage_charging_efficiency`, `storage_discharging_efficiency` | Base rows in `orchestrator.py`, using cost data from `techno_pipeline.py` for conversion efficiency and `_stor_eff()` for storage efficiencies. Heat/synfuel builders create sector rows. `investment_pipeline.py` sets investment/fixed costs for candidates. |
| `fixed_cost_storage_energy`, `investment_cost_storage_energy`, `investment_max_limit`, `investment_max_limit_storage_energy` | Investment candidates and limits in `investment_pipeline.py`; otherwise schema defaults (zero/null). |
| `investment_min_limit`, `investment_min_limit_storage_energy` | No source values currently assigned; active schema defaults both to `0.0`. |
| `storage_loss_from_stored_energy` | No active source assignment found; schema default. |

### `asset-milestone.csv` (`asset_milestone`)

| Column(s) | Creation / source |
|---|---|
| `asset`, `milestone_year`, `investable`, `peak_demand` | Base values in `orchestrator.py`; demand peaks come from [`demand_pipeline.py`](demand_pipeline.py). Heat/synfuel builders provide their own rows. `investment_pipeline.py` marks candidates investable and can alter milestone rows. |
| `storage_inflows`, `max_energy_timeframe_partition`, `initial_storage_level` | Hydro milestone updates from [`hydro_pipeline.py`](hydro_pipeline.py), applied by `orchestrator.py`. Hydro values are calculated/read from inflow and Hydro Constraints inputs. `orchestrator.py` sets missing/default values for other assets. |
| `min_energy_timeframe_partition` | Must-run minimum energy is calculated in `capacity_pipeline.py` and transferred by `orchestrator.py`; other rows leave it blank/default. |
| `units_on_cost` | No active source assignment found; schema default (null). |

### `assets-profiles.csv` (`assets_profiles`)

| Column(s) | Creation / source |
|---|---|
| `asset`, `profile_type`, `profile_name` | Profile links are built by [`demand_pipeline.py`](demand_pipeline.py) (demand), [`vre_pipeline.py`](vre_pipeline.py) (availability), [`hydro_pipeline.py`](hydro_pipeline.py) (availability, inflows, level bounds), `capacity_pipeline.py` (optional Other RES availability), [`h2_import_pipeline.py`](h2_import_pipeline.py) (optional import availability), and the heat/synfuel builders. |
| `commission_year` | Added centrally by `orchestrator.py` to the demand, VRE, hydro, Other RES, H2-import, and sector profile-link frames before concatenation. |

### `profiles-rep-periods.csv` (`profiles_rep_periods`)

| Column(s) | Creation / source |
|---|---|
| `profile_name`, `rep_period`, `timestep`, `milestone_year`, `value` | Hourly profile points are emitted by the same profile builders listed for `assets-profiles.csv`. Demand profiles are peak-normalized in `demand_pipeline.py`; wind/solar availability comes from PECD in `vre_pipeline.py`; hydro inflows/availability/level limits from `hydro_pipeline.py`; optional H2 import and Other RES profiles from their respective builders. `orchestrator.py` concatenates the profile-point frames. |

### `flow.csv` (`flow`)

| Column(s) | Creation / source |
|---|---|
| `from_asset`, `to_asset`, `carrier`, `is_transport`, `capacity` | Transport topology/capacity originates in [`crossborder_pipeline.py`](crossborder_pipeline.py), using electricity/H2 reference-grid directions and optional offshore cables. Non-transport connections are selected by [`connectivity_pipeline.py`](connectivity_pipeline.py). [`orchestrator.py`](orchestrator.py) creates the final rows and maps transport capacity; non-transport capacity is left blank in the base assembler because asset capacity governs it. Heat/synfuel and investment builders append their own flows. |
| `discount_rate`, `economic_lifetime`, `investment_integer`, `technical_lifetime` | No base source assignment found; schema defaults. Investment wiring in `investment_pipeline.py` handles selected candidates/cost limits but does not generally replace these flow-level defaults. |

### `flow-both.csv` (`flow_both`)

| Column(s) | Creation / source |
|---|---|
| `from_asset`, `to_asset`, `commission_year`, `milestone_year`, `initial_export_units`, `initial_import_units`, `decommissionable` | Created in `orchestrator.py` for transport flows using `crossborder_pipeline.py` direction/capacity data; ENS transport flows are added there as well. Non-transport flows do not receive rows. |

### `flow-commission.csv` (`flow_commission`)

| Column(s) | Creation / source |
|---|---|
| `from_asset`, `to_asset`, `commission_year`, `capacity_coefficient`, `conversion_coefficient`, `producer_efficiency`, `investment_cost`, `fixed_cost` | Base flow rows in `orchestrator.py`. Connectivity supplies conversion coefficients; `techno_pipeline.py` supplies producer efficiency for conversion-asset output flows. Heat/synfuel builders create sector rows. `investment_pipeline.py` adds candidate flow rows/costs. |
| `investment_max_limit`, `investment_min_limit` | No flow investment-limit source currently assigned; active schema defaults apply (maximum null, minimum `0.0`). |

### `flow-milestone.csv` (`flow_milestone`)

| Column(s) | Creation / source |
|---|---|
| `from_asset`, `to_asset`, `milestone_year`, `operational_cost`, `commodity_price`, `investable` | Base rows in `orchestrator.py`; operating costs and producer economics originate in `techno_pipeline.py`. The orchestrator places all-in SRMC on `operational_cost` and normally zeroes `commodity_price` to avoid double-counting. ENS uses configured VoLL. Heat/synfuel and investment builders append/modify rows. |
| `dc_opf`, `reactance` | No active source assignment found; schema defaults. |

## Temporal and Model Tables

| CSV / table | Columns and creation |
|---|---|
| `rep-periods-data.csv` (`rep_periods_data`) | `milestone_year`, `rep_period`, `num_timesteps`, `resolution` are created directly in `orchestrator.py` (one annual 8760-step period; schema also has defaults for timestep count/resolution). |
| `rep-periods-mapping.csv` (`rep_periods_mapping`) | `milestone_year`, `period`, `rep_period`, `scenario`, `weight` are created directly in `orchestrator.py` (one period/scenario mapping); scenario and weight also have schema defaults. |
| `timeframe-data.csv` (`timeframe_data`) | `milestone_year`, `period`, `num_timesteps` are created directly in `orchestrator.py` (one 8760-step timeframe; timestep count has a schema default). |
| `model-parameters.csv` (`model_parameters`) | `discount_year`, `discount_rate`, `power_system_base`, `risk_aversion_weight_lambda`, `risk_aversion_confidence_level_alpha` are created directly in `orchestrator.py`; configured row values include discount rate 0, base 100, lambda 0, alpha 0.95. |

## Contract Tables Not Currently Exported

These tables are present in `input-schemas2.json`, and templates are created for them by `schema.py`, but they are absent from `orchestrator.FILENAME`/the assembled `frames` mapping, so this build does not write their CSVs:

| Schema table | Contract columns |
|---|---|
| `assets_rep_periods_partitions` | `asset`, `milestone_year`, `partition`, `rep_period`, `specification` |
| `assets_timeframe_partitions` | `asset`, `milestone_year`, `partition`, `specification` |
| `assets_timeframe_profiles` | `asset`, `milestone_year`, `profile_name`, `profile_type`, `scenario` |
| `flows_profiles` | `from_asset`, `to_asset`, `milestone_year`, `profile_name`, `profile_type` |
| `flows_relationships` | `constant`, `flow_1_from_asset`, `flow_1_to_asset`, `flow_2_from_asset`, `flow_2_to_asset`, `milestone_year`, `ratio`, `sense` |
| `flows_rep_periods_partitions` | `from_asset`, `to_asset`, `milestone_year`, `partition`, `rep_period`, `specification` |
| `investment_group_asset` | `constraint_sense`, `invest_method`, `milestone_year`, `name`, `rhs` |
| `investment_group_asset_membership` | `asset`, `coefficient`, `group_name`, `milestone_year` |
| `profiles_timeframe` | `milestone_year`, `period`, `profile_name`, `value` |
| `stochastic_scenario` | `description`, `probability`, `scenario` |

## Assembly and Export Notes

- `orchestrator.assemble()` is the final column-assembly boundary for the main tables. Follow it when a field is present in an intermediate pipeline but absent or transformed in a Tulipa CSV.
- `schema.materialize_defaults()` adds configured defaults and fills missing/blank values before export. `schema.align_to_template()` then orders columns to the contract and drops non-contract columns with a warning.
- Internal extraction fields such as `capacity_mw`, `capacity_storage_mwh`, `tulipa_type`, `fuel`, and `efficiency` are not Tulipa output columns by themselves; they are mapped or consumed during assembly.
- `investment_method` is written by some asset builders but is not a column in the active `asset` schema, so `align_to_template()` drops it. It is not present in the exported `asset.csv`.
- Feature-controlled contributions are conditional: unit commitment, Other RES, H2 import bands, heat, synthetic fuels, and investment depend on their configuration flags.
