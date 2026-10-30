# Price-formation review corrections in the pipeline

The 2026-10 price-formation review (`review/PHASE4_REPORT.md`) found bugs and missing mechanisms and
tested each fix as an edit of finished input folders. This branch moves those fixes into the pipeline as
switches in `config.py`, so every year and every scenario variant is built the same way.

**Defaults (decided 2026-10-14): correction set `C3`, TulipaEnergyModel 0.23.2 input schema.** The individual
switches keep the shipped values; the set named in `CORRECTIONS` is applied on top. The pipeline
writes the v0.23.2 contract directly; there is no 0.22 export mode or conversion step.

## Switches

| Switch | Review code | What it does | Shipped value (in set C3) |
|---|---|---|---|
| `ENABLE_VIRTUAL_MARKET_NODES` | X1, bug | Poland's NTCs sit on two virtual buses in `ReferenceGrid_Electricity` (PL00E export side, PL00I import side, each with a 3,000 MW leg to PL00). Off, Poland has no link to DE, CZ, SK | False (True) |
| `ENABLE_H2_TRANSIT_NODES` | X2, bug | Hydrogen nodes that exist only in `ReferenceGrid_Hydrogen` and connect at least two modelled nodes (FIh2Al, PLh2nbc in every year) become zero-demand nodes, so the Nordic-Baltic corridor exists | False (True) |
| `OFFSHORE_HUB_MODE` + `ENABLE_HUB_REFINEMENT` | M2, simplification | Offshore hubs on their own buses with their real cables; hub electrolysers draw from the hub bus; a hub without a cable is a bus of its own | "radial", False ("hub", True) |
| `MUSTRUN_VERDICTS` | M4, M3c | Which rows of `mustrun_validated_cells.csv` are adopted. `NUCLEAR`: nuclear cells that pass the reconciliation test. `CAPPED`: cells whose hard reading exceeds TYNDP's generation, adopted with every floor of the cell scaled by min(1, TYNDP generation / floor energy) | ("OK", "TIGHT") (+ "NUCLEAR") |
| `OUTAGE_DERATING`, `OUTAGE_WINTER_MONTHS` | M1, M1s | Availability profile on every PEMMDB Thermal asset from its forced-outage rate and planned-outage days: "flat", or "seasonal" with the PEMMDB winter share of planned days. Winter is October to March by assumption | "none" ("seasonal") |
| `STORAGE_CHARGE_COST_EUR_MWH` | D1, diagnostic | Cost on every storage charging flow; 0.01 removes same-hour charging and discharging without moving prices | 0.0 (0.01) |
| `H2_ENS_PRICE_EUR_PER_MWH` | M6, unclear | Hydrogen-only ENS flow price. `None` uses the shared `ENS_PRICE_EUR_PER_MWH` (5,000 EUR/MWh); `C2M6` sets hydrogen ENS to 3,000 EUR/MWh, inferred from the dashboard rather than published. Electricity ENS and heat shed continue to use the shared price | None |
| `TEMPLATE_JSON` | (input contract) | Selects `input-schemas-0.23.2.json`; producers populate the v0.23.2 field names and storage-level units directly | fixed to 0.23.2 |

## Named sets

`CORRECTIONS` (or the environment variable `TYNDP_CORRECTIONS`) switches a whole set at once. These are
the sets solved in the review:

| Set | Content |
|---|---|
| `baseline` | Nothing changed |
| `C1` | X1 + X2 (the two bugs) |
| `C2` | C1 + hubs (refined) + nuclear must-run + flat outages + D1 |
| `C2M6` | C2 + unserved hydrogen at 3,000 |
| `C3` | C2 with seasonal instead of flat outages. **Default** |
| `C4` | C3 + capped must-run for gas, coal, oil and hydrogen turbines. Must-run sensitivity (upper bound) |

A named set adds `_obz` (hub mode) and `_<set>` to the output folder name, so it never overwrites a
baseline build.

## Building

```bash
TYNDP_YEAR=2040 TYNDP_SCENARIO=NT ~/.tulipa_pipeline_venv/bin/python run.py                        # set C3, schema 0.23.2
TYNDP_YEAR=2040 TYNDP_SCENARIO=NT TYNDP_CORRECTIONS=C4 ~/.tulipa_pipeline_venv/bin/python run.py  # must-run sensitivity
```

Base runs are pure dispatch: set `ENABLE_INVESTMENT = False` in `config.py` (HEAD carries True, the
sweep profile).

## Evidence that the pipeline reproduces the solved folders

`review/scripts/p4j_build_repo.py` builds with the repository pipeline; `review/scripts/p4j_compare.py`
compares every table row by row and every profile hour by hour (order-independent, relative tolerance
1e-9). Results are in `review/experiments/_regress/<case>/compare.txt`.

| Build | Compared with | Result |
|---|---|---|
| 2040, defaults | `Examples/Inputs/2040` (shipped baseline) | identical |
| 2035, defaults | `Examples/Inputs/2035` | identical |
| 2040, C2 | `review/experiments/C2_2040/inputs` (solved) | identical |
| 2040, C2M6 | `review/experiments/C2M6_2040/inputs` (solved) | identical |
| 2040, C3 | `review/experiments/C3_2040/inputs` | identical |
| 2035, C3 | `review/experiments/C3_2035/inputs` | identical |
| 2035, C4 | `review/experiments/C4_2035/inputs` | identical |
| 2040, C4, schema 0.23.2 | `review/experiments/C4_2040/inputs_tulipa023` (the folder handed over for CPLEX) | identical |

One fix was needed on the way: the seasonal availability of four Polish thermal units is exactly 0.9108575, a
rounding tie, and the solved folders used numpy's rounding there; the pipeline now does the same.

## New years: 2030 and 2050 with set C4

Built, not yet solved. Both pass the full-year must-run screen (no hour in which floors exceed everything that
can absorb them) and load and build in stock TulipaEnergyModel 0.23.2. Short local test windows are not
possible for these years: without storage starting levels from a full-year solve a 48-hour window is
infeasible even for the shipped baselines.

The must-run rows for 2030 and 2050 were added to `mustrun_validated_cells.csv` by the same rule as for
2035/2040 (`review/experiments/_pipeline/mustrun_scan_<year>_cells.csv`): nuclear cells that pass the
reconciliation test -> `NUCLEAR`; other cells left out of the shipped list with a floor and TYNDP
generation above zero -> `CAPPED`.

One rule was added on the way: **a must-run floor never exceeds the unit's lowest availability.** Tulipa's
floor has no availability term, so a floor above the available capacity in some hour is infeasible. PEMMDB
asks for both in one case: FI00_Gas_CCGT_old_2 in 2030 is obligated at 49% all year and has 97.5 planned
outage days almost all in summer (47% available). Its floor is lowered to 46.8%. No asset in 2035 or 2040
reaches the limit (highest 95%), so the solved folders are unchanged.

## Known limits, carried over from the review

- Winter = October to March is an assumption; no TYNDP document defines it.
- Capped must-run is an upper bound where the cap binds: the floor is TYNDP's whole annual output of
  that country and fuel as a flat band.
- The cap uses the NT+ dashboard generation also for the HEV/LEV variants (no variant dashboard).
- The hydrogen store `PLh2nbc_H2_Storage` stays on PLh2, as in the solved runs.
- The Danish hub DKB2 stays folded on DKE1 (TYNDP connects it through a hub the pipeline has no node for).

## Changes after the first commit (2026-10-15 to 2026-10-19)

- **Dedicated- and shared-RES hub electrolysers sit on their hub bus too.** Before, only the grid-type hub
  electrolyser was moved. In 2050 this stranded NL0R: 4 GW of wind on a cable-less hub with its 4 GW dedicated-RES
  electrolyser still on NL00 (18.9 TWh curtailed, 23.4 TWh drawn from the grid). TYNDP runs that electrolyser on NL0R's
  wind (14 TWh of hydrogen). Only 2050 is affected.
- **Greenfield gas is derated like the fleet.** When `ENABLE_INVESTMENT` creates a new gas asset with no PEMMDB row
  (e.g. `NL00_Gas_CCGT_new` in 2040/2050), it gets the PEMMDB_CommonData class default outages (gas CCGT/OCGT new).
- **Sweep scripts.** `make_res_sweep_scenarios.py` also scales the Dutch hub wind farms (`NL0x_Wind_Offshore`), which
  sit on their own buses in hub mode; both sweep scripts can read and write other folders through `SWEEP_BASE_ROOT`,
  `SWEEP_SCEN_DIR` and `SWEEP_NLONLY_DIR` (defaults unchanged). `make_nlonly_scenarios.py` also clears the 0.23 column
  `investment_max_limit`. The rebuilt NL-only sweep has the same Dutch VRE capacities as before at every level.
