# Investment mechanics — Phase A findings (Gate A)

**Status: AWAITING SIGN-OFF.** Read-only discovery per `investment_readiness_spec` Phase A.
Everything below is verified against (a) the pipeline code in this repo, (b) the built
2040 input set `Inputs must run/tulipa_input_north_sea_2026_2040/`, and (c) the
TulipaEnergyModel.jl **v0.22.2** source (tag download, byte-verified — see §0).
Tulipa citations are `<file>:<line>` inside the v0.22.2 source tree
(`src/…` = `TulipaEnergyModel.jl-0.22.2/src/…`).

---

## 0. Current input contract — Tulipa v0.23.2

- The pipeline writes `input-schemas-0.23.2.json` directly through `config.TEMPLATE_JSON`.
- The previous mechanics audit below verified TulipaEnergyModel v0.22.2 source. The v0.23.2
  field migration is now direct, but investment equation semantics should be rechecked against
  v0.23.2 before extending investment options beyond the validated pipeline cases.
- `input-schemas2.json` was **byte-identical** to `src/input-schemas.json` at tags
  **v0.22.0, v0.22.1 and v0.22.2** (dict-equality check against raw GitHub files;
  v0.19.1 / v0.20.1 / v0.21.0 do NOT match; 0.22 releases span 2026-06-10 → 06-30).
  Within the 0.22 line the mechanics cited below are stable: the annuity/salvage
  SQL is unchanged across 0.22.0→0.22.2 and `solve-model.jl` (fixed-LP dual
  recovery) is byte-identical; the only 0.22.1→0.22.2 change in
  `objectives/create.jl` is how the risk-aversion weight `lambda` multiplies cost
  terms — irrelevant at the default `lambda = 0`.
- The older `input-schemas.json` in this repo matches the **v0.19–v0.21 line**
  (has `year_data`, `group_asset`, boolean `unit_commitment` + separate
  `unit_commitment_method`, `investment_method`). It is superseded; the built 2040
  CSVs carry the v0.22 columns (`vintage_method` present, no `investment_method`).
- ⚠️ The actual Julia install lives on the Windows machine (`D:\Users\Ricardo\Tulipa`)
  and could not be inspected from this Mac. **Sign-off item A-1: confirm
  `] st TulipaEnergyModel` on Windows reports 0.22.x** (any patch of 0.22 is fine —
  §2/§3 mechanics verified identical across 0.22.0–0.22.2). If it reports 0.19–0.21
  the annuity/salvage mechanics in §2 must be re-verified against that tag — though
  a 0.19–0.21 install could not have read these CSVs (`vintage_method` column would
  be rejected/ignored), so schema fit already argues strongly for 0.22.x.

## 1. A1 — Where investment data lives

Investment is split across four asset files and four flow files (all already emitted
by the pipeline):

| File | Investment-relevant columns | Keyed by |
|---|---|---|
| `asset.csv` | `capacity` (MW **per unit**), `capacity_storage_energy` (MWh/unit), `discount_rate` (ratio), `economic_lifetime` (y), `technical_lifetime` (y), `investment_integer`, `investment_integer_storage_energy`, `vintage_method` | asset |
| `asset-commission.csv` | `investment_cost` (CUR/MW), `investment_cost_storage_energy` (CUR/MWh), `fixed_cost` (CUR/MW/y), `fixed_cost_storage_energy`, `investment_max_limit` (MW), `investment_max_limit_storage_energy` (MWh) | asset × commission_year |
| `asset-milestone.csv` | `investable` (bool) | asset × milestone_year |
| `asset-both.csv` | `initial_units`, `initial_storage_units`, `decommissionable` | asset × milestone_year × commission_year |
| `flow.csv` | `capacity` (MW/unit), `discount_rate`, `economic_lifetime`, `technical_lifetime`, `investment_integer`, `is_transport` | from×to |
| `flow-commission.csv` | `investment_cost` (CUR/MW), `fixed_cost`, `investment_max_limit` | from×to × commission_year |
| `flow-milestone.csv` | `investable` | from×to × milestone_year |
| `flow-both.csv` | `initial_import_units`, `initial_export_units`, `decommissionable` | from×to × my × cy |

Plus an optional `model-parameters.csv` (schema table `model_parameters`): system-level
`discount_rate` ("social rate", default **0.0**), `discount_year` (default = min
milestone year), read at `src/model-preparation.jl:873-886`; `end_of_horizon` is
**computed** as `MAX(milestone_year) FROM rep_periods_data`
(`src/model-preparation.jl:879`). **Our built input sets do not ship this file**, so
social rate = 0 and discount_year = 2040 — harmless in a single-year run (factor 1).

**Capacity is unit-based everywhere.** `asset.capacity` is the size of ONE unit;
effective MW = `capacity × (initial_units + invested_units)` (schema description;
`src/expressions/multi-year.jl:79-91`). In the built 2040 set, thermal fleets are
unitized (e.g. 380 CCGT units, 99 OCGT units, 155 nuclear units across nodes via
`asset-both.initial_units`), VRE/storage are single fleet-sized units.

### Who owns the annuity? — **Tulipa does.**
Inputs are **total investment cost per MW** (`asset-commission.investment_cost`,
`CUR/MW`) + per-asset `discount_rate` + `economic_lifetime`. Tulipa converts
internally (§2). The pipeline must NOT pre-annualise. Nothing to annuitise today:
every `investment_cost` in the built set is 0.0 (checked: 0 non-zero of 1004 assets,
0 of 1356 flows).

### Which lifetime feeds what — they are cleanly separated in v0.22
- `economic_lifetime` → annuity + salvage value only (`src/objectives/create.jl:167-187`).
- `technical_lifetime` → how long an invested vintage keeps counting toward capacity:
  a unit invested in commission year `cy` exists in milestone year `my` iff
  `cy + technical_lifetime − 1 ≥ my` (`src/expressions/multi-year.jl:307,339,373`).
- Defaults are **1 year** for both (schema). ⚠️ An investable asset left with default
  lifetimes gets `investment_cost / 1` as its annual charge and dies after one year —
  the Phase B/C work must set BOTH fields explicitly for every investable asset.

## 2. The annuity formula — **NOT the textbook CRF** (spec §A1 asked; answer: "something else")

`src/objectives/create.jl:166-174` (assets; identical for flows at :225-233):

```
annualized_cost = investment_cost × r / ((1+r) · (1 − (1+r)^(−n)))     r > 0
annualized_cost = investment_cost / n                                   r = 0
```

That is the standard `CRF = r/(1−(1+r)^(−n))` **divided by (1+r)** — an
annuity-due (payments at start of year), not the ordinary annuity in the spec.
At r=7%, n=25: factor **0.080197** vs textbook **0.085811** → Tulipa charges
**6.5% less** per year. Consequences:

1. Toy tests D2/D3 (screening curve, zero-profit) must be computed with **Tulipa's
   formula**, otherwise a systematic ~5–7% "failure" appears that is not a bug.
2. This factor slightly favours capital-intensive tech across the board (uniform,
   so it does not bias RES-vs-gas *relatively*, but it must be documented in
   `cost_conversion.md`).

**What actually enters the objective** (`src/objectives/create.jl:175-195`,
`assets_investment_cost.jl:1-31`): not the annuity directly, but

```
charge/MW = investment_year_discount × (investment_cost − salvage_value)
salvage_value = annualized_cost × Σ discounted years beyond end_of_horizon
investment_year_discount = 1/(1+social_rate)^(milestone_year − discount_year)
```

**Verified numerically:** for a single-milestone-year model (my = end_of_horizon =
2040), this collapses to **exactly one year's annuity** — computed check:
IC=1e6, r=7%, n=25 → salvage 919,803, net charge 80,196.75 = annualized_cost to
1e-6; also exact for r=0. So our single-year runs charge one annuity-due year of
capex against one year of operating cost. Dimensionally consistent with the
zero-profit identity in sweep spec D3. ✅

`fixed_cost` (CUR/MW/y) is charged on ALL existing+invested units, undiscounted
within-year (objectives `assets_fixed_cost_*.jl`) — FOM belongs there, not in
`investment_cost`.

## 3. A2 — Continuous vs integer, and duals (the sweep's load-bearing question)

- Per-asset flag `investment_integer` (and `investment_integer_storage_energy`,
  flow `investment_integer`), schema default **false → continuous**.
  Variable construction: `src/variables/investments.jl:7-63` — lower bound 0,
  upper bound `investment_max_limit / capacity` (floored if integer; **Inf if
  `investment_max_limit` is null**), integrality straight from the flag.
- **Built 2040 set: all `investment_integer` empty → continuous.** The only integer
  risk would be self-inflicted.
- **Unit size**: because the variable counts **units of `capacity` MW**, a continuous
  variable still invests in fractional "units" — no lumpiness. If anyone later sets
  `investment_integer=true`, the block size = `asset.capacity` (thermal units are
  ~10–500 MW in the built set) and the model becomes a MIP.
- **Dual recovery exists in Tulipa**: `save_solution!(…; compute_duals=true)` calls
  `compute_dual_variables!` (`src/solve-model.jl:123-140,185-196`), which — if the
  model has no duals (MIP) — runs `JuMP.fix_discrete_variables(model)` and
  re-optimizes, i.e. **the fixed-LP re-solve the spec asked about is built in**.
  ⚠️ Caveat: the whole thing is wrapped in `try … catch → return nothing`
  (`solve-model.jl:186-195`) — a failed dual computation is **silent**; the sweep
  harness must assert duals are actually present, not assume.
- Current UC setting keeps the model LP anyway: 188 assets have
  `unit_commitment='basic'` with `unit_commitment_integer=false` (relaxed UC),
  the rest none. Duals are native as long as investment stays continuous.

## 4. A3 — Multi-year mechanics

- **Commission year ≠ milestone year** by design: `asset-commission` is keyed on
  `commission_year`, `asset-milestone` on `milestone_year`, `asset-both` on the pair.
  Investment variables are indexed by milestone year and persist into later milestone
  years while `cy + technical_lifetime − 1 ≥ my` (§1). Persistence is automatic **for
  invested units**; for the **existing fleet** it is data: the pipeline must write an
  `asset-both` row per (my, cy) pair it wants to exist. Our runs are single-year
  (all my = cy = 2040, `provenance.txt`), so none of this is exercised yet.
- `vintage_method` (v0.22, default `'aggregated'`): with `'aggregated'`, validation
  requires `milestone_year == commission_year` in `asset_both`
  (`src/data-validation.jl:372-396`). Our CSVs satisfy this. The `compact_*` methods
  track per-vintage efficiencies/profiles — not needed for the sweep.
- **Max build rate: exists.** `asset-commission.investment_max_limit` is a per-asset,
  per-commission-year MW cap that becomes the investment variable's upper bound
  (`src/variables/investments.jl:22-26,55-63`) and appears in capacity constraints
  (`src/constraints/capacity.jl:133-146`). Null = unlimited. Note the schema's
  `unit_of_measure` says "MWh" for the older `investment_limit` field — the v0.23.2
  `investment_max_limit` value is still a power cap, and the code divides it by
  `capacity` (MW/unit) to bound a unit count, so it is **MW**; the schema label is
  a doc bug upstream. (Sweep spec §7's nuclear build cap has a native home.)
- **Retirement**: invested units retire automatically at `technical_lifetime`.
  Existing units have no automatic retirement — they exist wherever `asset-both`
  rows say so. *Economic* (endogenous) retirement exists via
  `decommissionable=true`, which creates `var_assets_decommission`
  (`src/sql/create-variables.sql:431-448`); currently false for all 1004 assets.

## 5. A4 — Investable set as of the built 2040 input set

**Nothing is investable. This is a pure dispatch model.**

- `config.py:190` — `ENABLE_INVESTMENT = False  # Register: pure dispatch run`.
  ⚠️ This flag is **dead**: it is referenced nowhere else in the codebase (grep:
  single hit). The dispatch-only outcome is instead hardcoded at every asset writer:
  `orchestrator.py:228,232` (`investment_cost=0.0`, `investable=False`), similarly
  `orchestrator.py:264-322`, `heat_pipeline.py:252-268`, `synfuel_pipeline.py:114-131`.
  Flipping the config flag today would change nothing — wiring it is Phase E work.
- Built 2040 CSVs (1004 assets, 1356 flows):

| Class (count) | type | investable | investment_cost | discount_rate / lifetimes | investment_integer | unit size (MW, sample) | initial units |
|---|---|---|---|---|---|---|---|
| Gas_CCGT (69) | producer | false | 0.0 | empty | empty (→false) | 24–415/unit | 380 |
| Gas_OCGT (34) | producer | false | 0.0 | empty | empty | 8–50/unit | 99 |
| Nuclear (17) | producer | false | 0.0 | empty | empty | 428–1650/unit | 155 |
| Battery (42) | storage | false | 0.0 | empty | empty | fleet-sized | 42 |
| H2 storage (11) | storage | false | 0.0 | empty | empty | 330–1618 | 11 |
| Wind on/offshore (115), PV, hydro, etc. | producer | false | 0.0 | empty | empty | fleet-sized | 1/asset |
| **Interconnectors** = 247 transport flows | flow | false (`flow-milestone.investable`) | 0.0 | empty | empty | `flow.capacity` 120–1e6 | in `flow-both` |

  All 130 consumers, ENS (cap 1e6 MW, priced 1000 €/MWh on 93 ens flows) also
  non-investable. `decommissionable` false everywhere; all discount_rate /
  economic_lifetime / technical_lifetime fields empty (schema defaults 0 / 1 / 1
  would apply **if** an asset were made investable — see §1 warning).
- Interconnector expansion is natively supported (flow-side mirror of everything
  above: `src/objectives/create.jl:210-266`, `flows_investment_cost.jl`), keyed on
  `flow-milestone.investable` + `flow-commission.investment_cost` — but transport
  flows currently have no discount/lifetime data either.

## 6. Answers to the spec's blocking questions

| Spec question | Answer |
|---|---|
| Total cost + lifetime + rate, or pre-annualised? | Total `investment_cost` (CUR/MW) + per-asset `discount_rate` + `economic_lifetime`; **Tulipa annuitises** |
| Is the formula `r/(1−(1+r)^−n)`? | **No — that ÷(1+r)** (annuity-due), `objectives/create.jl:166-174`; plus salvage-value truncation at horizon (exactly 1 annuity for single-year runs, verified numerically) |
| Economic or technical lifetime in the annuity? | Economic. Technical governs vintage persistence only. Both default to **1 year** — must be set explicitly |
| Continuous or integer? | Flag per asset/flow; default & current state: **continuous** (all flags empty) |
| Fixed-LP dual recovery if MIP? | **Yes, built-in** (`solve-model.jl:185-196` fixes discrete vars & re-solves) but failures are silently swallowed — harness must verify duals exist |
| Unit-size field? | `asset.capacity` (MW per unit) doubles as the investment block; only lumpy if `investment_integer=true` |
| Commission vs milestone year? | Distinct keys throughout; single-year runs collapse them (2040=2040) |
| Auto-persistence of a 2035 build into 2040/2050? | Yes, while within `technical_lifetime` (`expressions/multi-year.jl:307`) — existing fleet persistence is data (`asset-both` rows), not automatic |
| Max build rate? | `asset-commission.investment_max_limit` (MW per commission year); null everywhere today |
| Retirement? | Invested: automatic at technical lifetime. Existing: data-driven. Optional economic retirement via `decommissionable` (all false) |
| Investable today: CCGT/OCGT/nuclear/battery/interconnectors? | **None. Zero investable assets or flows; all costs 0.0. Model is dispatch-only.** |

## 7. Findings / risks carried into Phase B–E

1. **F-1 (structural):** the investment layer is entirely unbuilt — Phase B/C is not
   "harmonise the existing costs", it is *populate from nothing*: `investable`,
   `investment_cost`, `fixed_cost`, `discount_rate`, `economic_lifetime`,
   `technical_lifetime`, and (for storage) the `*_storage_energy` twins, per asset.
2. **F-2 (trap):** default lifetimes = 1 year. Any asset flipped investable without
   explicit lifetimes is charged full capex annually and evaporates.
3. **F-3 (formula):** annuity-due, not ordinary CRF — hand calculations in Phase D
   must use Tulipa's form (−6.5% at 7%/25y vs textbook).
4. **F-4 (storage):** `investment_cost` (€/MW) vs `investment_cost_storage_energy`
   (€/MWh) both exist — the spec's 4× battery hazard maps to two distinct columns;
   `energy_to_power_ratio`/`storage_method_energy` interplay to be pinned in Phase B.
5. **F-5 (duals):** dual computation failure is silent in Tulipa; sweep harness must
   assert non-null duals.
6. **F-6 (dead flag):** `ENABLE_INVESTMENT` reads as a real switch but is wired to
   nothing — either wire it in Phase E or rename it to avoid false confidence.
7. **F-7 (version):** all of the above is v0.22.2 source; the Windows install
   version must be confirmed (sign-off item A-1). The two schema JSONs in the repo
   are from different Tulipa generations — `input-schemas.json` (v0.19–0.21) should
   be treated as dead.
8. **F-8 (ENS/VoLL):** ENS is priced at 1000 €/MWh (not a 1e6 big-M) — relevant to
   toy test D4's scarcity-hour count when the counterfactual leans on ENS.

---
### 🚦 GATE A sign-off checklist
- [ ] A-1: Windows `TulipaEnergyModel` version confirmed = 0.22.x
- [ ] Findings F-1 … F-8 acknowledged
- [ ] Agreement that Phase B populates costs from external sources (nothing to inherit)
- [ ] Approve proceeding to Phase B (cost provenance table)
