# Hydro reservoir modelling — Phase 1 findings (investigation only)

**Status: READ-ONLY investigation complete. No pipeline file, data file or configuration was
modified. STOP for human review before Phase 2.**

Date: 2026-08-04 · Repo: `github.com/nope82/TYNDP-26-to-Tulipa` · Branch `TYNDP2Tulipa` ·
Commit `f5836d4c6c1ce0d6b45a214d4f3cf3f53a621077`

---

## 0. Phase 0 gate — PASSED

| Check | Result |
|---|---|
| Repo identity (git remote, not folder name) | `https://github.com/nope82/TYNDP-26-to-Tulipa.git` ✔ |
| Branch / commit | `TYNDP2Tulipa` / `f5836d4` — the merge of `origin/fix/electrolyser-capacity-units` |
| Working tree | clean (only untracked `.DS_Store`) |
| Electrolyser efficiency fix present? | **YES — present and clearly intentional** |

Evidence, `capacity_pipeline.py:378-419` (`extract_electrolyser`), commit `550d0f0` "Fix
electrolyser capacity conversion from MW_e to MW_h2" (Sander Blom, 2026-07-20):

```python
    PEMMDB electrolyser capacity is provided as electrical input power (MW_e).
    Tulipa conversion asset capacity is interpreted on the produced carrier side, so
    we store MW_h2 = MW_e * efficiency and keep efficiency separately for dispatch.
...
        cap_mw_h2 = cap_mw_e * eff_for_cap
```

Invalid/missing efficiencies fall back to 1.0 **with** a logged `note_approximation`
(`:400-405`), and the conversion is recorded in the build audit trail via
`note_assumption` (`:417-420`). A companion commit `c6ddb5d` adds offshore electrolysers
from PEMMDB `*_OFF` files. The efficiency itself lands on
`asset-commission.conversion_efficiency`, which is what Tulipa's conversion balance uses
(`eff × incoming == outgoing`). This is not pre-fix/default behaviour. **Gate cleared.**

---

## 1. ⚠️ The task brief describes a different dataset

Every structural premise in the brief was checked against all three built sets
(`tulipa_input_north_sea_2026` = 2040, `_2035`, `_2050`) and against the pipeline source.
Most are false **for this repo**. This does not invalidate the two proposed improvements —
both are real and worth doing — but it means the starting picture must be re-based.

| # | Premise in brief | Verdict | Evidence |
|---|---|---|---|
| a | "6 reservoirs carry `min_storage_level`/`max_storage_level` profiles (FR, CH open-pump, SE, NO, SK, FI)" | **FALSE** | **Zero** level-bound profiles exist in any built set. `profile_type` counts (2040): `{availability: 281, demand: 130, inflows: 68}`. Also SK00 has *no* reservoir-level data at all and FI00 has *no constraints file whatsoever* — so even the named list is wrong. |
| b | "~16 other `*_Hydro_Reservoir` assets have inflows but no level bounds" | **FALSE (undercount)** | 37 reservoirs exist, all 37 carry an `inflows` profile; 14 have level data ⇒ **23** without. Including open-pumps and pondage: **50 of 68** inflow-fed storages have no level data. |
| c | "every hydro storage asset has `use_inter_period_constraints=false`" | **TRUE** | All 89 hydro storage assets are `false` (hardcoded `capacity_pipeline.py:521,534,545,556`, rationale at `:489-496`). One *non-hydro* asset is `true`: `NLh2_H2_Storage_Monthly`. |
| d | "single 8760h timeframe" | **TRUE** | `timeframe-data.csv` = `<year>,8760,1`; `rep-periods-mapping.csv` weight 1.0. |
| e | "`rep-periods-data.csv` is empty" | **FALSE** | 67 bytes, header + one row: `2040,8760,1,1.0`. Written at `orchestrator.py:391`. |
| f | "`NO_Hydro_Reservoir` maps its inflow to `NO_Pump_Hydro_Open_Inflow`" | **FALSE** | No such asset names exist (Norway = NOM1/NON1/NOS1/NOS2/NOS3). Every inflow profile is generated from the asset's *own* name, `pname = f"{asset}_inflow"` (`hydro_pipeline.py:184`), and the file is opened with the asset's own `inflow_code`; a missing file `continue`s rather than falling back (`:110`). Cross-mapping is structurally impossible. **No copy-paste error to fix.** |
| g | "dataset is 2050-only, every asset `commission_year=2050`" | **FALSE** | Three sets exist side by side; 2040 set has `commission_year` unique = `[2040]`. |
| h | "model initialises reservoirs at the maximum level (MAX_RES)" | **PARTIAL / misleading** | True only for 18 of 68 inflow-fed storages, **and `MAX_RES` is not "full"** — it is the ENTSO-E *weekly upper-bound fraction*. Week-1 values range 0.500–0.945 (mean ≈ 0.78). See §2. |

**Consequence for Phase 3:** the pipeline's *default* build target is 2040 National Trends
(`config.py:43-47`, `SELECTED_YEAR`, env-overridable `TYNDP_YEAR`; `TYNDP_SCENARIO` selects
NT/HEV/LEV). A 2040 NT dataset already exists and has been solved. **Phase 3 as written is
already satisfied** — no 2050→2040 extrapolation is or was needed.

---

## 2. Change #1 — Initial storage level

### Where the behaviour is set

**Both locations are in `hydro_pipeline.py`; nothing downstream overwrites them.**

`hydro_pipeline.py:60-80` — reads the fraction from real TYNDP data:

```python
def _constraints_path(node, code, year):
    return (config.DATA_2026 / "Hydro-Inflow" / "Hydro-Inflow" / "Hydro Constraints" /
            str(year) / f"{node}_Hydro_Constraints_{code}_{year}.csv")

def _initial_level_frac(node, code, year):
    """Week-1 MAX_RES fraction from the TYNDP Hydro Constraints file (None if no file).

    Used to seed initial_storage_level (data-sourced, no invented number). The weekly MIN/MAX
    level + turbining constraints themselves are NOT yet enforced (deferred; run-log note)."""
    ...
        row = df[pd.to_numeric(df["WEEK"], errors="coerce") == 1]
        v = pd.to_numeric(row["MAX_RES"].iloc[0], errors="coerce") if len(row) else None
        return float(v) if v is not None and pd.notna(v) and 0 < v <= 1 else None
```

`hydro_pipeline.py` — exports the source fraction in p.u.:

```python
            # initial storage level: week-1 MAX_RES from the constraints file, as p.u.
            sto_mwh = float(r.get("capacity_storage_mwh") or 0.0)
            frac = _initial_level_frac(node, code, year)
            if frac is not None and sto_mwh > 0:
                milestone[asset]["initial_storage_level"] = round(frac, 6)
```

Single write into the output frame: `orchestrator.py:231-238`. **Source of truth = the
pipeline script** (possibility 1 of the three in the brief), so the fix belongs there.

### What it actually does today

Not "starts full". It starts each seeded reservoir at **week-1 `MAX_RES`**, the regulatory
*upper bound* for week 1. For all 18 seeded assets, the p.u. `initial_storage_level` directly
stores the file's week-1 `MAX_RES` (rounded to 6 dp). Range 0.500 (CH00 open-pump) – 0.945
(SE03), mean ≈ 0.78. The pre-spill simulator still converts this fraction to MWh internally.

**The more consequential fact the brief did not mention:** the other 50 inflow-fed storages
are **cyclic**, not "full". Tulipa (`src/constraints/storage.jl:66-83`) treats a missing
`initial_storage_level` by closing the loop — start level = end level. And seeded assets
additionally acquire a **hard end-of-year floor** (final ≥ initial,
`src/variables/storage.jl:64`). So today the fleet runs under **two different regimes**:

| Regime | Assets | Behaviour |
|---|---|---|
| Anchored | 18 | Start fixed at week-1 `MAX_RES` × capacity; must end ≥ that level |
| Cyclic | 50 | Start free, but must end where it started |

### Data availability for the proposed rule

**`MIN_RES` exists — always paired with `MAX_RES`, never one without the other.** Across all
148 constraints files, both columns appear in exactly the same 19 files per year. So
`0.5 × (MAX_RES + MIN_RES)` is computable **with zero fabrication for all 18 seeded assets**.

Illustrative effect (week-1 values, 2040):

| Asset | MAX_RES | MIN_RES | current init | proposed 0.5(MAX+MIN) | Δ stored energy |
|---|---|---|---|---|---|
| NOS1_Hydro_Reservoir | 0.861 | 0.494 | 0.861 | 0.678 | −3.74 TWh |
| NON1_Hydro_Reservoir | 0.862 | ~0.49 | 0.862 | ~0.68 | −3.9 TWh |
| FR00_Hydro_Reservoir | 0.790 | 0.320 | 0.790 | 0.555 | −2.35 TWh |
| AT00_Hydro_Reservoir | 0.644 | 0.244 | 0.644 | 0.444 | −0.16 TWh |
| CH00_Hydro_Pump_Storage_Open | 0.500 | 0.500 | 0.500 | 0.500 | 0 (degenerate file) |

**Verdict: code edit only** (no data edit). Low technical risk, real behavioural impact —
several TWh of "free" starting energy removed per large Nordic reservoir, and (because of
the end-of-year floor) a correspondingly lower required end level.

---

## 3. Change #2 — Weekly min/max reservoir level bounds

### The data exists in the repo, unwired

`TYNDP 2026/Hydro-Inflow/Hydro-Inflow/Hydro Constraints/{2030,2035,2040,2050}/` — 37 CSVs
per year, file list byte-identical across years. `MIN_RES`/`MAX_RES` are **year-invariant**
(only the Norwegian turbining columns differ between years).

- **Units: dimensionless 0–1 fraction of reservoir energy capacity.** Matches Tulipa's
  `profiles_rep_periods.value` (`unit_of_measure: "p.u."`) exactly — no conversion needed.
- **Resolution: 53 weekly rows** (52 + stub). The matching `HRI`/`HOL` *inflow* files are
  also 53 weekly rows, and the pipeline already expands 53 × 168 h → truncate 8760
  (`hydro_pipeline.py:47-56`). Same path reusable.
- Observed ranges (2040): `MIN_RES` ∈ [0.001, 0.810]; `MAX_RES` ∈ [0.231, 1.000].
- Other columns present: `MAX_TURB`, `MIN_TURB`, `MAX_TURB_EN`, `MIN_TURB_EN`, `MAX_PUMP`.
  **Units undocumented and internally inconsistent with PEMMDB capacities in places — do
  NOT bundle turbining bounds with this change.**

### Coverage — 18 assets have real data, 50 do not

| Class | Total | Constraints file | **MIN+MAX_RES** | No level data |
|---|---|---|---|---|
| `*_Hydro_Reservoir` | 37 | 22 | **14** | 23 |
| `*_Hydro_Pump_Storage_Open` | 23 | 7 | **4** | 19 |
| `*_Hydro_Pump_Storage_Closed` | 21 | 1 (unreachable) | 0 | 21 |
| `*_Hydro_Pondage` | 8 | 1 (`DAY,MAX_TURB` only) | 0 | 8 |

**The 14 reservoirs with data:** AT00, CH00, ES00, FR00, NOM1, NON1, NOS1, NOS2, NOS3, PT00,
SE01, SE02, SE03, SE04.
**The 4 open-pumps:** AT00, CH00, ES00, PT00.

Notable absences (contradicting the brief): **FI00 has no constraints file at all**; **SK00
has only a run-of-river file with no RES columns**; **all four Italian files lack RES
columns**; **all three Norwegian open-pumps** lack an `HOL` file. `CH00_Hydro_Pump_Storage_Closed`
has an `HCL` file (flat 0.5/0.5) but is unreachable — closed pumps get `inflow_code=None`
(`capacity_pipeline.py:556`) and `hydro_pipeline.py:107` gates on `HRI`/`HOL`/`HPI`.

Of the 18, **16 have genuinely time-varying bounds**; three files are degenerate constants
(`CH00 HOL` 0.5/0.5, `ES00 HOL` 0.9/0.2, `CH00 HCL` 0.5/0.5).

**Verdict: code edit + generated data** (new profile rows written by the pipeline, not
hand-authored). Schema already supports it: `assets_profiles.profile_type` accepts
`min_storage_level`/`max_storage_level` (`input-schemas2.json:379-386`).

---

## 4. Would either fix actually bind? — YES

This was the biggest open risk in the brief, and the answer is favourable.

- **`use_inter_period_constraints=false` is the correct setting, not a blocker.** Tulipa creates the hourly
  `var_storage_level_rep_period` precisely for non-seasonal storage
   (`src/sql/create-variables.sql:259-293`: `where asset.type = 'storage' and asset.use_inter_period_constraints = false`).
  Level-bound profiles attach to that variable. Confirmed in a real solve of this dataset:
  `var_storage_level_rep_period.csv` has 141 non-seasonal storage assets × 8760 h = 1,235,160 rows.
- **Absent profiles default harmlessly** — `_profile_aggregate` (`src/utils.jl:37-39`) returns
  the default (0 for min, 1 for max) when a profile is absent, so wiring only some assets
  does not break the rest.
- **The intra-rep-period route is the right one.** `assets-profiles.csv` +
  `profiles-rep-periods.csv` (8760 hourly p.u. values). The `assets-timeframe-profiles`
  route would collapse to one value per year here and is useless.
- Counter-example worth noting: the single `use_inter_period_constraints=true` asset
  (`NLh2_H2_Storage_Monthly`) has **no** rep-period level variable and its inter-period
  level is effectively unbounded — in the solved 2040 results it swings −24.6 TWh to
  +21.4 TWh against a 7.5 TWh nameplate. Out of scope here; flagged in §6.

---

## 5. Blockers and risks

1. **Asymmetry (modelling decision, not a data problem).** Bounding 18 assets while 50 keep
   unrestricted levels tightens exactly the largest Nordic/Alpine reservoirs and leaves
   others free. This changes relative competitiveness between zones. Needs a human call.
2. **Feasibility interaction — the real technical risk.** A `min_storage_level` floor
   (NOS1's `MIN_RES` peaks at 0.810) narrows the feasible band sharply under an
   anchored/cyclic balance. The pipeline already fights structural overflow: the pre-spill
   simulation (`hydro_pipeline.py:159-172`) clamps to `[0, cap]` with no weekly floor, and
   guardrail **G9** plus `check_hydro_cyclic.py` exist for exactly this class of problem.
   Expect these to start reporting violations unless the floor is folded into the spill
   logic. **This is why change #2 should not be merged blind.**
3. **Coupling between the two changes.** If bounds are wired, the initial level must satisfy
   week-1 `MIN_RES ≤ init ≤ MAX_RES`. The current value (= week-1 `MAX_RES`) sits exactly on
   the ceiling; the proposed `0.5(MAX+MIN)` sits safely inside. So **change #1 makes change #2
   safer, and should land first.**
4. **Stale docstrings** (documentation only, no behaviour): `hydro_pipeline.py:16-17` claims
   "none in the North Sea scope here" — contradicted by the 5 NO + 4 SE files in use;
   `hydro_pipeline.py:213-217` says "22 reservoir zones" — that is the count with *any*
   constraints file; only 14 have RES columns.
5. **Patch version not closable from this Mac.** Schema pins Tulipa to the 0.22 line but
   0.22.0/0.22.1/0.22.2 ship byte-identical `input-schemas.json`. All storage constraints
   cited are unchanged across those patches, so conclusions hold regardless. The Julia
   install lives on the Windows machine.

---

## 6. Recommendation

**Both changes are implementable with zero fabricated data — but they are not equally safe,
and I recommend splitting them.**

**Change #1 (initial storage level) — recommend proceeding, low risk.**
`MIN_RES` is available for exactly the assets that are seeded today, so
`INITIAL_LEVEL_RULE = 0.5 × (MAX_RES + MIN_RES)` is a pure code change in one function, with
the rule expressed as a named, documented constant. It removes several TWh of unearned
starting energy from the largest reservoirs and lowers the coupled end-of-year floor.

**Change #2 (weekly level bounds) — recommend proceeding only with eyes open on risk 2.**
Data, units, resolution and schema all line up cleanly for 18 assets. But adding floors to
a cyclic/anchored seasonal balance is exactly the configuration that has previously produced
infeasibility in this model, and the existing spill pre-simulation does not know about a
weekly floor. Sequence: land #1, then wire #2 for the 14 reservoirs first (leaving the 4
open-pumps, 3 of which are degenerate constants, for a follow-up), and re-run
`check_hydro_cyclic.py` + guardrail G9 before accepting.

### Decisions needed from the human before Phase 2

1. **Is this repo/dataset the intended target at all?** The brief's premises match none of
   the three built sets (§1). Confirm before I change anything.
2. **Initial-level rule:** accept `0.5 × (MAX_RES + MIN_RES)`? Note the current value is
   *not* "full" but week-1 `MAX_RES` (mean ≈ 0.78), so the change is smaller than the brief
   implies — but still −2 to −4 TWh on each large Nordic reservoir.
3. **Asymmetry:** acceptable to bound only the 18 assets with real data, leaving 50 free?
   (The alternative — bounding none, or inventing series for the rest — the latter is
   excluded by the golden rule.)
4. **Scope of #2:** all 18, or reservoirs-only (14) in the first pass?
5. **Out of scope, flagged for a separate decision:** `NLh2_H2_Storage_Monthly`'s unbounded
   seasonal level (§4); the undocumented turbining/pumping columns; the 18-vs-50
   anchored/cyclic regime split (§2), which arguably biases seasonal hydro dispatch more
   than either proposed change.

**Phase 3 (2040 NT build) requires no work** — it is the pipeline's default target and the
dataset already exists (§1). If a *fresh* 2040 NT build is wanted after the hydro changes
land, that is one command per year and is covered by the existing rebuild procedure.

---

# Phase 2 — Implementation (2026-08-04)

Approved in review: initial-level rule `0.5×(MAX_RES+MIN_RES)`; asymmetry accepted; bounds
for "whichever has data"; H2 seasonal asset "changed so it resembles the others"; turbining
columns deferred to a separate task.

## What changed — three self-contained commits

| Commit | Change |
|---|---|
| `f93371c` | Initial reservoir level = mid of the week-1 MIN/MAX band |
| `2f7d9a0` | Weekly MIN_RES/MAX_RES wired as `min_/max_storage_level` profiles |
| `261fac1` | Seasonal H2 cavern routed through the hourly level machinery |

**Rule is centralised, not a magic number:** `config.HYDRO_INITIAL_LEVEL_RULE`
(`"week1_mid"` default, `"week1_max"` reproduces the previous behaviour for A/B),
`config.ENABLE_HYDRO_LEVEL_BOUNDS`, `config.H2_STORAGE_SEASONAL_AS_HOURLY`.

**No data was fabricated.** Files lacking `MIN_RES`/`MAX_RES` are skipped; files failing the
convention (NaN, outside [0,1], MIN>MAX) are refused outright rather than clamped; a file
supplying `MAX_RES` without a usable `MIN_RES` flags and falls back to `week1_max` — MIN_RES
is never assumed 0 (that branch does not trigger on the 2026 data: the columns are always
paired).

## Checklist — reservoir → data found → wired

18 of 68 inflow-fed storages have real weekly level data; all 18 are wired. Identical set in
2035/2040/2050 (the constraints files are year-invariant).

| Asset | Data | Wired | Initial level (frac) | Band at h1 |
|---|---|---|---|---|
| AT00_Hydro_Reservoir | Y | Y | 0.444 | 0.244–0.644 |
| CH00_Hydro_Reservoir | Y | Y | 0.604 | 0.458–0.749 |
| ES00_Hydro_Reservoir | Y | Y | 0.495 | 0.278–0.711 |
| FR00_Hydro_Reservoir | Y | Y | 0.555 | 0.320–0.790 |
| NOM1_Hydro_Reservoir | Y | Y | 0.641 | 0.421–0.861 |
| NON1_Hydro_Reservoir | Y | Y | 0.674 | 0.486–0.862 |
| **NOS1_Hydro_Reservoir** | Y | Y | 0.678 | 0.494–0.861 | ⚠ see §Validation |
| NOS2_Hydro_Reservoir | Y | Y | 0.672 | 0.429–0.914 |
| NOS3_Hydro_Reservoir | Y | Y | 0.634 | 0.459–0.808 |
| PT00_Hydro_Reservoir | Y | Y | 0.496 | 0.272–0.719 |
| SE01–SE04_Hydro_Reservoir | Y | Y | 0.628 / 0.552 / 0.552 / 0.572 | see build |
| AT00 / ES00 / PT00_Hydro_Pump_Storage_Open | Y | Y | 0.444 / 0.550 / 0.404 | — |
| **CH00_Hydro_Pump_Storage_Open** | Y | Y | 0.500 | **0.500–0.500 (PINNED)** |
| 23 other reservoirs (FI00, DE00, TR00, RO00, IT*, BG00, CZ00, GR00, RS00, SK00, …) | **N** | N | — | unbounded (Tulipa default 0/1) |
| 19 other open-loop pumps (incl. all Norwegian) | **N** | N | — | unbounded |
| 21 closed-loop pumps · 8 pondage | **N** | N | — | unbounded |

`CH00_Hydro_Pump_Storage_Closed` has an `HCL` file (flat 0.5/0.5) but closed pumps get
`inflow_code=None` (`capacity_pipeline.py:556`) and are not reachable by this path. Wiring it
would require changing that gating — an unrelated change, deliberately not made.

## Validation results

Build: `TYNDP_YEAR=2040 python run.py`, then frames re-assembled in-process for inspection.

**PASSED**
- Profile census now `{availability: 281, demand: 130, inflows: 68, min_storage_level: 18,
  max_storage_level: 18}` — 36 new rows, 18 assets, exactly the expected set.
- **Referential integrity clean in both directions**: zero dangling `assets-profiles` →
  `profiles-rep-periods` and zero orphan series.
- Every level profile is exactly 8760 timesteps; hour 1 equals the file's week-1 value.
- **All 18 initial levels lie inside their own hour-1 band** (the two changes are mutually
  consistent by construction).
- `initial_storage_level` seeded for 18 assets, as before (count unchanged; values lowered).
- Guardrails **G1, G2, G6, G7, G8 PASS**; **G9 (structural storage feasibility) PASSES** —
  the lower start gives the spill pre-simulation more headroom, so spill can only fall.
- H2: `use_inter_period_constraints` now false for all 11 H2 storages; **zero seasonal assets in the build**.

**FAILED — reported, not worked around**

1. **`NOS1_Hydro_Reservoir` is infeasible against its own ceiling.** A static screen
   (discharge flat out at 5,224 MW every hour, the physical maximum) still drives the level
   **0.41 TWh above the weekly `MAX_RES` ceiling**. `MAX_RES` falls to 0.240 during the year
   while spring inflow arrives faster than the turbine can release it. Tulipa has **no spill
   path**, so this would make the 2040 solve INFEASIBLE. All other 17 assets pass both the
   upper (ceiling) and lower (floor) screens.
   *Root cause:* the existing spill pre-simulation (`hydro_pipeline.py:111-181`) clamps at
   0.99 × **physical capacity**; the enforced ceiling is now `MAX_RES(t) × capacity`, which
   for several assets is far lower (FR00 down to 0.483, SE02 to 0.231). The two are no longer
   consistent. **G9 does not catch this** — it tests the old physical ceiling.
   *Options (a decision, not something I should pick):*
   (i) extend the spill pre-simulation to spill down to the weekly ceiling — principled and
   consistent with the existing design intent ("physically a hydro plant always CAN spill"),
   costs NOS1 ~0.41 TWh of inflow, loudly flagged;
   (ii) exclude NOS1 from level bounds and document it as a data/capacity inconsistency;
   (iii) leave as-is and let the solve fail, treating it as a TYNDP data issue to raise.
   **Recommend (i).** Not implemented — it changes energy accounting and needs sign-off.
2. **`CH00_Hydro_Pump_Storage_Open` is pinned** (`MIN_RES == MAX_RES == 0.5` all 53 weeks),
   so its level cannot move and it becomes inert storage. This is the published data,
   unaltered. Keep or exclude — needs a decision.
3. **Build cannot export end-to-end: guardrail G10 FAILS — pre-existing, unrelated.**
   `ENABLE_INVESTMENT=True` with `INVESTABLE_TECHS = []` is a contradiction the gate correctly
   refuses, so **HEAD could not complete a build before these changes either**. Needs a config
   decision (set the investable list, or `ENABLE_INVESTMENT=False`). All hydro validation above
   was therefore done on in-process frames rather than exported CSVs.

**NOT validated here (cannot be, on this machine)**
- No solve. TulipaEnergyModel/Julia lives on the Windows machine; there are 0 `.jl` files in
  this checkout. Storage-level trajectories and the "levels respect the envelope" check
  require a solved run — the static screen above is a proxy, not a substitute.

## Round 2 (2026-08-04) — the three failures resolved, build now completes

Decisions taken in review: use the existing spill logic for NOS1; run pure dispatch (no
investment) for this build; raise CH00's ceiling to 1.0.

**Commit `b025d2b`** — all three, verified on the exported CSVs:

1. **NOS1 infeasibility — FIXED by extending the existing spill logic.** The pre-spill
   simulation clamped at 0.99 × *physical* capacity; it now uses the same time-varying
   ceiling Tulipa enforces (`MAX_RES(t) × reservoir MWh`), in both the greedy walk and the
   cyclic fixed-point iteration. NOS1 spills **1.55 TWh (4% of its inflow)** at source, loudly
   flagged. (Higher than the 0.41 TWh my static screen predicted — the screen clamped at the
   ceiling after each violation and so understated the cumulative excess; the pipeline's
   accounting is the correct one.) Only NOS2's open-loop pump also spills, 0.02 TWh, against
   its physical capacity as before. No-op everywhere else.
2. **CH00 pinned pump — resolved by documented override.** `config.HYDRO_LEVEL_OVERRIDES =
   {("CH00","HOL"): {"MAX_RES": 1.0}}` raises the ceiling to 1.0 and keeps the published 0.5
   floor, so the band is now 0.500–1.000 and the pump can operate. The TYNDP data file is
   untouched; the override is keyed, commented at the config entry, and printed in the build
   log whenever applied.
3. **G10 — resolved by `ENABLE_INVESTMENT = False`.** This build is a pure dispatch run. The
   investment machinery stays wired; flipping the flag back and populating `INVESTABLE_TECHS`
   restores it.

**Build result: `TYNDP_YEAR=2040 python run.py` completes.** G1, G2, G6, G7, G8, G9, G10 all
PASS; CSVs exported to `tulipa_input_north_sea_2026/`.

**Verified on the exported files (not in-memory frames):**

| Check | Result |
|---|---|
| Profile census | `{availability: 281, demand: 130, inflows: 68, min_storage_level: 18, max_storage_level: 18}` |
| Referential integrity | zero dangling `assets-profiles`→`profiles-rep-periods`, zero orphans |
| Series length | every level profile exactly 8760 steps |
| Initial level inside hour-1 band | 18/18 |
| Feasibility screen (max-discharge vs ceiling; no-discharge vs floor) | **18/18 PASS** (was 17/18) |
| `initial_storage_level` seeded | 18 |
| `use_inter_period_constraints=true` assets | 0 |

Still **not** validated: the actual solve. Julia/Tulipa runs on the Windows machine; the screen
above is a proxy for "levels respect the envelope", not a substitute for a solved run.

## Follow-ups for the human

1. ~~Decide on **NOS1**~~ — RESOLVED (spill against the enforced ceiling, 1.55 TWh, flagged).
2. ~~Decide on **CH00 pinned pump**~~ — RESOLVED (ceiling override to 1.0, floor kept at 0.5).
3. ~~Resolve **G10**~~ — RESOLVED (`ENABLE_INVESTMENT = False`, pure dispatch build).
4. **Solve the 2040 set on the Windows machine** — the only remaining validation. Expect NOS1
   and the other 17 bounded reservoirs to track inside their envelopes; if anything comes back
   infeasible, the IIS will point at a storage-balance row and the ceiling logic is the first
   place to look.
5. Optional A/B now cheap: `HYDRO_INITIAL_LEVEL_RULE = "week1_max"` vs `"week1_mid"`, and
   dropping `initial_storage_level` entirely (all-cyclic) to quantify the 18-vs-50 regime
   split from §2. Note the direction: **cyclic is *more* permissive** — the solver picks its
   own start level, bounded (once these profiles exist) by the hour-1 band.
5. Turbining columns (`MAX_TURB`, `MIN_TURB`, `MAX_TURB_EN`, `MIN_TURB_EN`, `MAX_PUMP`) remain
   unenforced pending unit reconciliation — parked as a separate task by request.
6. Re-run 2035 and 2050 once the above are settled (data is year-invariant, so the same 18
   assets are affected identically).
