# TYNDP 2026 → Tulipa pipeline — hydro + H2 fixes

Code only (no built input folders). Snapshot of `github.com/nope82/TYNDP-26-to-Tulipa`,
branch `TYNDP2Tulipa`, at commit `cb5a58b`, taken 2026-08-04.

Builds TulipaEnergyModel **v0.22.x** input CSVs from the TYNDP 2026 data bundle.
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
`NLh2_H2_Storage_Monthly` was the only `is_seasonal=true` asset, which routed it to the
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

Output folder names carry year + scenario (2040 NT has no suffix, for historical reasons).
Guardrails G1–G10 run before export and stop the build on a CRITICAL failure.

**Always run the feasibility check before solving** — the guardrails do *not* catch the
floor/ceiling coupling that broke 2050:

```bash
python check_storage_level_feasibility.py tulipa_input_north_sea_2026 ...
```

### RES sweep (optional)

Needs `ENABLE_INVESTMENT=True` and `INVESTABLE_TECHS` set (e.g. gas only) — the base must
carry the same investability as the arms, or level 1.00 isn't comparable.

```bash
python make_res_sweep_scenarios.py <year> <level>   # 15 combinations
python make_nlonly_scenarios.py [year]              # NL-only investable, drops Turkey
```

## Key config switches

| Setting | Default here | Meaning |
|---|---|---|
| `HYDRO_INITIAL_LEVEL_RULE` | `"week1_mid"` | `"week1_max"` = pre-fix behaviour |
| `ENABLE_HYDRO_LEVEL_BOUNDS` | `True` | emit min/max storage-level profiles |
| `HYDRO_LEVEL_OVERRIDES` | `{("CH00","HOL"): {"MAX_RES": 1.0}}` | documented deviation: the file pins MIN=MAX=0.5, freezing the pump |
| `H2_STORAGE_SEASONAL_AS_HOURLY` | `True` | route seasonal storage to hourly level accounting |
| `ENABLE_INVESTMENT` / `INVESTABLE_TECHS` | `True` / gas only | G10 refuses `True` with an empty list |
| `ENS_PRICE_EUR_PER_MWH` | `5000` | was 1000, which sat *below* real DSR bids (HR 2999) |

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
