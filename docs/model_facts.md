# model_facts.md — RES value sweep, Phase 0 (model archaeology)

**Date:** 2026-07-16 · **Status: DRAFT — awaiting Gate A sign-off**
Produced read-only: no model input was modified, no solve was run.
Evidence style: `file:line` = pipeline/Tulipa source; numbers = computed from the built
input folders `Inputs must run/tulipa_input_north_sea_2026_{2030,2035,2040,2050}/` or from
local base-run outputs. Tulipa source = TulipaEnergyModel.jl **v0.22.x** (schema byte-matched;
see `investment_mechanics.md`).

Historical note: this archaeology report describes the pre-migration v0.22 dispatch inputs.
Its conclusions and legacy column names are not evidence about the current v0.23.2 investment
snapshot pipeline.

---

## Verdict summary

| Cluster | Verdict |
|---|---|
| A — structure | **Independent single-year snapshots.** No cross-year leak possible. |
| B — curtailment | **HARD GATE PASSED.** Inequality-bounded, not pinned, empirically active. |
| C — investment set | **Nothing investable, anywhere.** §7 scope change (gas investable) mandatory. |
| D — CO₂ | **Price only (no cap).** level=0.00 cannot be CO₂-infeasible. |
| E — ENS/VOLL | **VOLL=1000 is a placeholder and is INVERTED below DSR prices. Needs a decision.** |
| F — levers | **One-column lever**: `asset.csv:capacity` (VRE has `initial_units=1`, p.u. profiles). |

Hard stops triggered: **none.** Gate-A decisions required: **5** (§8).

---

## 1. Cluster A — Structure & horizon

- **A1 — Independent per-year snapshots.** Each built folder carries exactly one
  `milestone_year` in every year-bearing CSV; `commission_year == milestone_year`
  everywhere. One year per build: `config.py:43` (`SELECTED_YEAR`), overridable via
  `TYNDP_YEAR` env var validated to {2030,2035,2040,2050} (`config.py:45-48`); each year
  writes a disjoint output folder (`config.py:96-101`). Tulipa sets
  `end_of_horizon = MAX(milestone_year)` = the folder's single year
  (`model-preparation.jl:876-886`). **No discounting across milestone years exists in
  these solves.** ⇒ The sweep's per-year value curves are cleanly separable; the spec's
  non-goal "discount rate over milestone years" is confirmed meaningless here.
- **A2 — Cross-year capacity leak: structurally impossible.** Folders share no state, and
  no investment variable exists in any solve (see Cluster C). A `level=0.00 @ 2035` run
  cannot contaminate 2040.
- **A3 — Horizon & lifetimes.** Last milestone year 2050. `technical_lifetime`,
  `economic_lifetime`, `discount_rate` are **empty for all assets in all four folders**;
  Tulipa coalesces empties to schema defaults **lifetime=1 yr, discount_rate=0**
  (`data-preparation.jl:60-70,121`; `input-schemas.json`). Salvage/terminal-value logic
  exists (`objectives/create.jl:175-187`) but evaluates to exactly 0 here (guard true at
  lifetime=1; weight forced 0 when `investment_cost=0`; no investment variable exists).
  **Trap (already guardrailed in the investment work): an investable asset with empty
  lifetime is charged full capex per year.**

## 2. Cluster B — Curtailment (HARD GATE) — PASSED

- **B1 — Constraint sense: INEQUALITY.** Producer dispatch:
  `outgoing_flow ≤ profile × capacity × available_units` (`capacity.jl:281,306,444`).
  The only possible floor is `min-output-flow.jl:47-54`, created **only** when
  `unit_commitment='none' AND min_operating_point > 0` (`create-constraints.sql:452-479`).
- **B2 — This model's data does not pin VRE.** Of 281 profiled VRE producers (2040
  folder): `min_operating_point` NULL on all; `unit_commitment` NULL on all;
  `min/max_energy_timeframe_partition` NULL on all; `is_seasonal` False; `vre_pipeline.py`
  never writes a pinning attribute. The 9 `_MR` must-run assets are all **thermal**, zero
  VRE. Demand consumers are `==`-balanced (correct; doesn't pin supply).
  **The prior-run evidence of equality-pinned RES is refuted for the current build.**
- **B3 — Empirically confirmed.** Local full-2040 outputs exist
  (`Results/tulipa_output_varcost/var_flow.csv`, ~11.1 M rows; also
  `tulipa_output_synfuels`). Ratio dispatch/(profile×capacity) drops below ceiling for
  every VRE asset tested — e.g. DKW1_Wind_Offshore curtailed in **12.8%** of hours,
  ES00_Wind_Onshore 8.4%, DE00_Wind_Onshore 5.3%. Curtailment slack is exercised.
  *Caveat:* these are the `varcost` and `synfuels` exports; if the canonical base is a
  third configuration, re-run the ratio check on that export (structural conclusion
  unaffected).
- ENS in those outputs is nonzero (elec 1.59 M MWh varcost run; 24.3 M MWh synfuels run)
  — see Cluster E.

## 3. Cluster C — Investment set & build limits

- **C1 — Zero investability, all four years.** `investable=False` for 100% of assets
  (1004/1011/1004/986) and 100% of flows (1302/1338/1356/1344); `investment_cost=0`
  everywhere; `investment_limit` all empty; no group-investment files.
  ⇒ **The sweep's §7 "one legitimate scope change" is mandatory**: gas must be made
  investable, symmetrically, and the base re-run (this is also investment-spec Phase E).
- **C2 — Fleet inventory (MW = capacity × initial_units):**
  - **Gas** shrinks monotonically: 252.4 GW (197 assets, 2030) → 209.8 → 154.0 → 111.8 GW
    (97, 2050). Naming `{node}_Gas_{CCGT|OCGT|Conventional}_{vintage}` (+`_CCS`, +`_MR`).
    Only CCGT_CCS grows (0.9 → 23.0 GW).
  - **Nuclear**: 116.9 → 121.1 → 149.8 → 150.3 GW at 16→17→19 nodes, pattern
    `{node}_Nuclear`, no vintage split. FR ≈ half. BE00/CH00 exit by 2050; IT zones & SE01
    appear 2050 only. Unit sizes: median ~0.8–1.0 GW (max 5 GW block in 2050).
  - **Battery** `{node}_Battery_Storage`: 115.1 → 181.9 → 252.0 → 364.2 GW power.
  - **Interconnectors** (real, excl. slack): electricity 105–109 flows, 161.5 → 232.7 GW;
    H2 29–48 flows (~157 GW realistic in 2040).
  - **Data traps**: 93 `ens_*` transport slack flows at 1,000,000 MW each; ~5 H2 pipeline
    placeholder caps (0.35–0.42 M MW). Filter both from any aggregate statistics.
- **C3 — Build-rate field**: `asset-commission.investment_limit` (MW per commission year)
  exists and is empty today. This is where the nuclear build cap will live.

## 4. Cluster D — CO₂ & other binding constraints

- **D1 — CO₂ = price only.** Tulipa v0.22 has **no emissions-cap constraint type**
  (full sweep of `src/constraints/*.jl`; no emission/co2/quota schema field). The pipeline
  folds CO₂ into SRMC: `SRMC = varO&M + fuel/eff + (EF/1000)/eff × CO2_price`
  (`techno_pipeline.py:181-184`), a deliberate design (`techno_pipeline.py:11-16`).
  NT CO₂ prices (EUR/t): **2030: 97.47 · 2035: 197.51 · 2040: 297.54 · 2050: 502.74**
  (from `TYNDP2026Scenarios_Fuel_CO2_Prices.xlsx`, sheet NT).
- **D2 — Consequence:** no CO₂ dual exists; `level=0.00` **cannot** be CO₂-infeasible.
  Emissions must be reported as physical tonnes computed from fuel burn (metrics phase);
  `co2_dual` in the metrics list is N/A for this model.
- **D3 — Binding-constraint danger ranking for the sweep:**
  1. **Must-run floors** — 15 assets (5.48 GW) carry BOTH an hourly floor
     (`min_operating_point` × capacity, `unit_commitment='none'`) AND an annual energy
     floor (`min_energy_timeframe_partition`; e.g. NL00_Hydrogen_CCGT_MR ≥ 4.59 TWh/yr).
     They force non-RES generation regardless of RES level → top oversupply/infeasibility
     candidate at level=1.25.
  2. **Universal `==` consumer balance** — all 130 consumers (default sense `==`).
     Oversupply must be exported, stored, curtailed (VRE can), or the model is infeasible.
  3. **Priced cushions** — 23 DSR assets (114.1 GW, 1–2999 €/MWh) + 35 heat `_shed`
     producers (1000) + uncapped synfuel imports (SNG/ELiq, cap 99999) + uncapped H2
     import bands (LOW 0 / HIGH 73–196 €/MWh). These absorb stress as cost, not
     infeasibility.
  4. **Hydro seasonal caps + cyclic storage balance** — 68 assets with `storage_inflows`
     + `max_energy_timeframe_partition`; known prior infeasibility area
     (`check_hydro_cyclic.py`).
  5. **Unit commitment 'basic'** — 188 thermal assets, but `unit_commitment_integer=False`
     on all ⇒ **LP relaxation, duals remain well-defined** (no MIP dual problem).
     Ramping on ~140 assets.
  6. **Transport NTCs** — ~154 real limits (median 4.4 GW); they decide whether a zone can
     export must-run+RES surplus.
  7. **RES quota/target: none** (no such Tulipa constraint type).

## 5. Cluster E — ENS / VOLL

- **E1 — VOLL = 1000 €/MWh** (`config.py:294`, `ENS_PRICE_EUR_PER_MWH`, self-labelled
  "2024 value"), applied identically to electricity ENS, H2 ENS (via
  `orchestrator.py:349-366`, 93 `ens` flows) and heat shed (`heat_pipeline.py:235`).
  The flat 71.9 €/MWh H2 backstop is disabled (import bands active instead).
  - **Below the spec's defensible band (3000–10000).**
  - **Inverted below real DSR activation prices**: EE00 DSR = 2000, HR00 DSR = 2999,
    NL00 DSR = 1245.6 (2030) — the model sheds load involuntarily *before* dispatching
    declared demand response in those zones. No other cost exceeds 1000 (next-highest
    real generator ~960–996).
- **E2 — ENS in the existing base (from `comparison_tyndp_<year>.csv`, Tulipa column):**
  - Electricity: 2030: 0.074 TWh · 2040: 2.60 TWh (DE 1.46) · 2050: 1.36 TWh (13 nodes).
  - Hydrogen: 2030: 21.9 TWh · 2040: 20.6 TWh · 2050: 16.0 TWh — **structural** (RO/HU/SK
    dominate), consistent with the H2-import-band design routing 22–35 TWh/yr to ENS.
  - The spec's V2 gate (ENS < 0.1% of demand) is *near* the boundary on electricity in
    2040 and clearly violated on the H2 side if H2 ENS is counted.

## 6. Cluster F — RES capacity levers

- **F1 — Mechanism.** VRE assets carry `initial_units = 1.0` and full MW in
  `asset.csv:capacity` (`orchestrator.py:174,213,220-221`; UC unit-splitting applies only
  to PEMMDB Thermal, `orchestrator.py:177`). Profiles are per-unit capacity factors named
  after the asset (`vre_pipeline.py:117`). ⇒ **Scaling `asset.csv:capacity` alone scales
  the asset; profiles, peak_demand, initial_units untouched.**
  - **Chosen lever (recommended): post-build edit of `asset.csv:capacity`** in the year
    folder — the scenario diff touches exactly the RES capacity rows, satisfying the
    spec's Gate C diff test. Pre-build (PEMMDB) regenerates the 166 MB profile file and
    the whole folder — unusable for clean diffs.
  - Do **not** rename assets (orphans the profile link); do not touch `initial_units`.
- **F2 — Candidate RES menu, 2040 (GW):** Wind Onshore 679.2 (53 assets) · Wind Offshore
  389.7 (62 assets, **incl. hub-folded `{host}_Wind_Offshore_{hub}` names — match both
  patterns**) · Solar PV utility 848.1 (43) · Solar Rooftop 514.2 (34) · Other_RES 42.8
  (41; dispatchable-with-ceiling, biomass/geo/marine/waste bundle) · Hydro RoR 85.0 ·
  Hydro Reservoir/Pondage/PHS = storage · Biofuel 5.5 (thermal co-firing).
- **F3 — Sweep formula baseline (total GW, cap_2030 → 2035/2040/2050):**

  | Category | 2030 | 2035 | 2040 | 2050 |
  |---|---|---|---|---|
  | Wind Onshore | 422.1 | 586.9 | 679.2 | 816.8 |
  | Wind Offshore | 121.0 | 268.1 | 389.7 | 501.1 |
  | Solar PV utility | 439.0 | 663.2 | 848.1 | 1079.6 |
  | Solar Rooftop | 316.4 | 410.6 | 514.2 | 634.3 |
  | Other RES | 45.2 | 43.4 | 42.8 | 42.3 (**shrinks**) |
  | Biofuel | 10.2 | 7.0 | 5.5 | 4.8 (**shrinks**) |

  Categories that **shrink** over time (Other_RES, Hydro Pondage, Biofuel) would run the
  sweep formula backwards — recommend excluding them (see decision F-a).
  NL00 share (2040): offshore 44.6 of 389.7 GW (18.6 zone + 26.0 hub-folded), onshore
  10.6, PV utility 25.0, rooftop 62.1. NL has zero reservoir/PHS hydro.

---

## 7. Facts that alter the sweep spec's assumptions

1. **No CO₂ cap ⇒** the spec's "expected cause #1" infeasibility and the `co2_dual`
   metric are void. Emissions are unbounded physically and priced linearly.
2. **Snapshots ⇒** no multi-year leak; each year's curve is independent; nuclear build-cap
   reasoning must be per-snapshot ("capacity that could exist by year Y"), not per-period
   flow.
3. **UC is LP-relaxed** (`unit_commitment_integer=False` everywhere) ⇒ the solve stays LP
   with valid duals even before any fixed-LP re-solve; MIP-gap metrics are N/A.
4. **Base ENS ≠ 0** (esp. H2, structural 16–22 TWh) ⇒ the spec's V2 check needs a scope
   decision: electricity-ENS-only vs all-carrier.
5. **The base outputs on hand are `varcost` and `synfuels` runs** — the canonical base for
   level=1.00 must be pinned down (and will be re-run anyway under gas investability).

## 8. 🚦 GATE A — decisions required from the human

- **F-a (spec F2): which categories count as "RES" for the sweep?**
  *Recommendation:* VRE only — Wind Onshore + Wind Offshore (both name patterns) + Solar
  PV utility + Solar Rooftop. Exclude hydro (storage/dispatchable), Other_RES and Biofuel
  (dispatchable; shrinking trajectories run the formula backwards).
- **F-b (spec F3): NL-only or all-countries perturbation?** NL-only measures Dutch RES
  value inside a fixed European system; all-countries measures European RES value and
  changes interconnection dynamics entirely. *No recommendation — genuinely a research
  question.*
- **VOLL:** raise from 1000 to the 3000–10000 band (strictly above HR00 DSR 2999) and
  re-baseline, or keep 1000 and accept distorted scarcity pricing + DSR inversion?
  *Recommendation:* raise to 5000 (or at minimum 3000+), fix the EE/HR/NL inversion, and
  fold the change into the same base re-run that gas investability already forces.
- **Nuclear investability (user-decided deviation from spec §7 default, 2026-07-16):**
  nuclear becomes investable symmetrically (base + all arms). Parameters to sign:
  (i) *where* — proposal: only nodes with existing nuclear in the target year's folder
  (16/17/19 nodes); (ii) *build cap* — proposal: `investment_limit` per node per snapshot
  ≈ one large unit (1.6 GW EPR-class) × plausible parallel builds, e.g. 3.2 GW/node for
  2035, scaling with horizon distance for 2040/2050; FR higher (historic ~3 units/yr).
  Costs: 6.5 M€/MW (2040) per `costs_harmonised.csv`, ±40% sensitivity obligatory.
- **ENS accounting for V2:** electricity-only (recommended — H2 ENS is a structural
  base feature outside this sweep's lever) or all-carrier?

**Do not proceed to Phase 1 (feasibility probes) until these are signed — and note Phase 1
additionally requires the gas/nuclear investability wiring + re-run of the base (invest-
ment-spec Phase E), which does not exist yet.**
