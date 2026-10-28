"""TYNDP 2026 -> Tulipa orchestrator (North Sea, NT, 2040, single central weather year).

Imitates the 2024 orchestrator structure (modules + intermediate caching) and preserves
the output CSV table names as an interface. Proceeds on the Register's binding defaults;
logs every approximation and inherited assumption for the final audit.
"""
from __future__ import annotations
from time import perf_counter
import pandas as pd
import config, schema, common
import capacity_pipeline as capmod
import demand_pipeline as dmd
import crossborder_pipeline as xb
import techno_pipeline as techno
import hydrogen_pipeline as h2
import vre_pipeline as vre
import connectivity_pipeline as conn
import hydro_pipeline as hyd

YEAR = config.SELECTED_YEAR
MILESTONE_YEARS = tuple(sorted(set(getattr(config, "MILESTONE_YEARS", (YEAR,)))))
HOURS = 8760


def _with_previous_baseline(current, previous, baseline_year):
    """Use previous-horizon assets as existing and retain current-only candidate topology."""
    current = current.copy()
    previous = previous.copy()
    previous["_baseline_zero"] = False
    current_only = current[~current["asset"].isin(set(previous["asset"]))].copy()
    current_only["_baseline_zero"] = True
    combined = pd.concat([previous, current_only], ignore_index=True)
    config.note_assumption(
        f"Investment snapshot initial fleet = native TYNDP{baseline_year} capacities; "
        f"{len(current_only)} assets appearing only in TYNDP{YEAR} retained with zero initial "
        "units as selected-year topology/candidates. Demand, weather and costs use the selected year.")
    return combined


def _target_year_category(df):
    """Label rows whose capacity comes from the target year (hydro/nuclear/coal/DSR), else None."""
    fuels = {f.lower() for f in getattr(config, "TARGET_YEAR_CAPACITY_FUELS", ())}
    cat = pd.Series(None, index=df.index, dtype=object)

    def col(name):
        return df[name] if name in df.columns else pd.Series(None, index=df.index, dtype=object)

    fuel = col("fuel").astype(str).str.strip().str.lower()
    host = col("host_fuel").astype(str).str.strip().str.lower()
    cat[fuel.isin(fuels)] = fuel[fuel.isin(fuels)]
    bio = fuel.eq("biofuel") & host.isin(fuels)
    cat[bio] = "biofuel (" + host[bio] + " host)"
    cat[col("is_dsr").eq(True)] = "dsr"
    cat[col("hydro").notna()] = "hydro"
    return cat


def _use_target_year_fixed(combined, target, target_year, baseline_year):
    """Use target-year capacities for hydro, nuclear, coal and DSR; keep the baseline for the rest."""
    target_cat = _target_year_category(target)
    target_fixed = target[target_cat.notna()].copy()
    if target_fixed.empty:
        return combined
    target_fixed["_baseline_zero"] = False
    combined = pd.concat(
        [combined[_target_year_category(combined).isna()], target_fixed], ignore_index=True
    )
    summary = (target_fixed.assign(_cat=target_cat[target_cat.notna()])
               .groupby("_cat")["capacity_mw"].agg(["count", "sum"]))
    detail = "; ".join(f"{c}: {int(r['count'])} assets, {r['sum']:,.0f} MW"
                       for c, r in summary.iterrows())
    config.note_assumption(
        f"Investment snapshot capacity exception: other assets use the {baseline_year} "
        f"brownfield baseline; these use {target_year} capacities and remain fixed/non-investable "
        f"({detail})."
    )
    return combined


def _timed(timings, label, fn, *args, **kwargs):
    """Run one assembly stage and report/store elapsed wall-clock time."""
    start = perf_counter()
    try:
        return fn(*args, **kwargs)
    finally:
        elapsed = perf_counter() - start
        timings[label] = elapsed
        print(f"  [timing] {label}: {elapsed:.2f} s", flush=True)


def _b(v):  # boolean -> tulipa lower-case string
    return "true" if v else "false"


def _stor_eff(r, side):
    """NaN-safe per-flow storage efficiency. Prefers an explicit storage_{side}_efficiency,
    then sqrt(round-trip), then a pumped-storage default, else 1.0. (A pandas missing value is
    NaN, which is *truthy* -- so we must test with pd.notna, never `x or fallback`.)"""
    v = r.get(f"storage_{side}_efficiency")
    if pd.notna(v) and float(v) > 0:
        return float(v)
    rt = r.get("roundtrip_efficiency")
    if pd.notna(rt) and float(rt) > 0:
        return float(rt) ** 0.5
    if "Pump_Storage" in str(r.get("asset", "")):
        return config.PHS_FLOW_EFFICIENCY
    return 1.0


def _validate_snapshot_scope(frames, base_year, milestone_years):
    """Fail rather than relabel one native TYNDP snapshot as several different years."""
    years = tuple(sorted(set(int(y) for y in milestone_years)))
    if years != (int(base_year),):
        raise ValueError(
            f"Snapshot mode requires milestone years [{base_year}], got {list(years)}. "
            "Multi-year mode must assemble native data for every year; relabelling one snapshot "
            "is deliberately unsupported.")
    return frames


def _apply_existing_capacity_policy(frames, retained_dispatch_assets=None):
    """Remove existing infrastructure in greenfield mode, retaining dispatch scaffolding.

    Asset capacities remain as MW-per-unit definitions because Tulipa needs them to size
    investments. Hydro storage, transport, heat production, and synthetic-fuel infrastructure
    remain at their dispatch-snapshot capacities.
    """
    if not getattr(config, "GREENFIELD", False):
        return frames

    assets = frames["asset"]
    both = frames["asset_both"]
    asset_types = assets.set_index("asset")["type"]
    fixed_hydro_storage = set(
        assets.loc[
            assets["type"].eq("storage")
            & assets["asset"].str.contains("_Hydro_", regex=False),
            "asset",
        ]
    )
    retained = (set(asset_types[asset_types == "consumer"].index) | {"ens"}
                | fixed_hydro_storage | set(retained_dispatch_assets or ()))
    removable = ~both["asset"].isin(retained)
    both.loc[removable, "initial_units"] = 0.0
    both.loc[removable, "initial_storage_units"] = 0.0

    removed_storage = set(
        assets.loc[
            assets["type"].eq("storage") & ~assets["asset"].isin(retained), "asset"
        ]
    )
    milestone = frames["asset_milestone"]
    storage_rows = milestone["asset"].isin(removed_storage)
    milestone.loc[storage_rows, "storage_inflows"] = 0.0
    milestone.loc[storage_rows, "initial_storage_level"] = 0.0
    profile_links = frames["assets_profiles"]
    removed_inflows = profile_links[
        profile_links["asset"].isin(removed_storage)
        & profile_links["profile_type"].eq("inflows")
    ]
    if len(removed_inflows):
        removed_profile_names = set(removed_inflows["profile_name"])
        frames["assets_profiles"] = profile_links.drop(removed_inflows.index).reset_index(drop=True)
        still_used = set(frames["assets_profiles"]["profile_name"])
        orphaned = removed_profile_names - still_used
        frames["profiles_rep_periods"] = frames["profiles_rep_periods"][
            ~frames["profiles_rep_periods"]["profile_name"].isin(orphaned)
        ].reset_index(drop=True)

    config.note_assumption(
        "GREENFIELD snapshot: existing generation, general conversion and storage units are set "
        "to zero except fixed hydro storage, whose power/energy units, inflows and initial levels "
        "remain at dispatch-snapshot values. Inflows and initial levels are removed from other "
        "unavailable storage. Demand/balance assets and ENS remain available. Transport, heat "
        "production assets and synthetic-fuel production/import assets retain dispatch-snapshot "
        "capacities because investment formulations for those sectors may be added later. "
        "asset.capacity remains the MW-per-unit investment size; only config.INVESTABLE_TECHS "
        "can build new capacity.")
    return frames


def assemble():
    assembly_start = perf_counter()
    timings = {}
    tmpl = schema.load_templates()
    cols = schema.schema_columns()
    # run provenance: which TYNDP scenario this build reads (+ what stays NT+ under a variant)
    config.note_assumption(getattr(config, "TYNDP_SCENARIO_NOTE",
                                   "TYNDP scenario = NT (no selector in config)"))

    # ---- 1. supply side: capacity + H2 storage + SMR ------------------------
    capacity_year = int(getattr(config, "EXISTING_CAPACITY_YEAR", YEAR))
    current_cap = _timed(timings, "selected-year capacity topology", capmod.collect_capacities)
    if capacity_year != YEAR:
        previous_cap = _timed(
            timings, "previous-horizon capacities", capmod.collect_capacities,
            None, capacity_year)
        cap = _with_previous_baseline(current_cap, previous_cap, capacity_year)
        cap = _use_target_year_fixed(cap, current_cap, YEAR, capacity_year)
    else:
        cap = current_cap
    # Drop VRE assets with NO PECD profile in ANY horizon (else Tulipa runs them at 100% = phantom
    # always-on, G1). vre.profileless_vre already applies the same-node nearest-year fallback, so a
    # zone missing a file from one horizon only (e.g. IE00 wind absent from 2040) is NOT dropped —
    # it borrows its own profile from a neighbour year. Anything still here has no file at all.
    _dropless = vre.profileless_vre(cap, YEAR)
    if _dropless:
        _d = cap[cap["asset"].isin(_dropless)]
        _by_cc = _d.assign(cc=_d["node"].str[:2]).groupby("cc")["capacity_mw"].sum().round(0)
        cap = cap[~cap["asset"].isin(_dropless)].reset_index(drop=True)
        config.note_approximation(
            f"{len(_dropless)} VRE assets DROPPED (no PECD capacity-factor file in any horizon -> "
            f"would be phantom always-on): {_dropless[:6]}{'...' if len(_dropless) > 6 else ''}. "
            f"Dropped MW by country: {_by_cc.to_dict()}. NOT fabricated; affected zones lean on other "
            "generation / imports (watch their ENS).")
    current_h2s = _timed(timings, "selected-year H2 storage topology", h2.extract_h2_storage)
    current_smr = _timed(timings, "selected-year SMR topology", h2.extract_smr)
    if capacity_year != YEAR:
        h2s = _with_previous_baseline(
            current_h2s, _timed(timings, "previous-horizon H2 storage",
                                h2.extract_h2_storage, capacity_year), capacity_year)
        smr = _with_previous_baseline(
            current_smr, _timed(timings, "previous-horizon SMR",
                                h2.extract_smr, capacity_year), capacity_year)
    else:
        h2s, smr = current_h2s, current_smr
    # Honest flags for scope deferred from this first build
    config.note_approximation(
        "DRES/SRES electrolysers extracted as separate assets but wired to the e-market node "
        "(not yet to dedicated/shared RES flow patterns) — Register row 11 partial (flagged).")
    config.note_approximation(
        "Offshore wind folded radially into onshore nodes; no dedicated offshore hub nodes yet "
        "(Register offshore default = radial, hubs where non-radial — hubs deferred).")
    supply = pd.concat([cap, h2s, smr], ignore_index=True)
    supply = supply.drop_duplicates("asset").reset_index(drop=True)

    # boundary electricity imports from out-of-perimeter neighbours (FR, NO)
    bimp = _timed(timings, "boundary imports", xb.build_boundary_imports, YEAR)
    if len(bimp):
        supply = pd.concat([supply, bimp], ignore_index=True)

    # ---- 2. demand ----------------------------------------------------------
    dframes, elec_wide, h2_wide = _timed(timings, "demand", dmd.run, YEAR)
    e_nodes = [c.split("_", 2)[2] for c in elec_wide.columns if c != "hour"]
    h2_nodes = [c.split("_", 2)[2] for c in h2_wide.columns if c != "hour"]
    demand_assets = dframes["assets"]; peaks = dframes["peaks"]

    # ---- 2a. extra-EU H2 imports: TYNDP two-band corridors (LTC 0-cost + marginal) ----------
    h2_import_ctx = None
    h2imp_ap = h2imp_rp = None
    if getattr(config, "ENABLE_H2_IMPORT_BANDS", False):
        import h2_import_pipeline as h2imp
        h2_nodes_early = [c.split("_", 2)[2] for c in h2_wide.columns if c != "hour"]
        h2imp_rows, h2imp_ap, h2imp_rp, h2_import_ctx = _timed(
            timings, "H2 import bands", h2imp.build, YEAR, h2_nodes_early)
        if len(h2imp_rows):
            supply = pd.concat([supply, h2imp_rows], ignore_index=True)

    # ---- 2b. H2 load-shed / import backstop --------------------------------
    # Priced producer on every H2 demand node so the H2 balance is always feasible;
    # price = TYNDP H2 commodity price (the import price). Sized to cover full demand.
    # With the two-band import corridors ON, this flat backstop is DISABLED — it would sit
    # below the marginal bands and underprice H2; feasibility is guaranteed by ENS at VoLL.
    if config.ENABLE_H2_IMPORT_BACKSTOP and getattr(config, "ENABLE_H2_IMPORT_BANDS", False):
        config.note_assumption(
            "Flat H2 import backstop (71.9 EUR/MWh) DISABLED: two-band extra-EU import corridors "
            "active; unserved H2 now falls to ENS at VoLL (visible, not silently cheap).")
    if config.ENABLE_H2_IMPORT_BACKSTOP and not getattr(config, "ENABLE_H2_IMPORT_BANDS", False):
        h2_gj = common.load_fuel_and_co2_prices(YEAR)["fuel_price_eur_per_gj"].get("Hydrogen")
        if h2_gj:
            h2_imp_price = round(float(h2_gj) * 3.6 * config.H2_IMPORT_MARKUP, 3)  # EUR/GJ -> EUR/MWh
            imp_rows = []
            for col in h2_wide.columns:
                if col == "hour":
                    continue
                node = col.split("_", 2)[2]                       # e.g. NLh2 / DEh2Z1
                peak = float(pd.to_numeric(h2_wide[col], errors="coerce").max() or 0.0)
                imp_rows.append(dict(node=node, asset=f"{node}_H2_Load_Shed", tulipa_type="producer",
                                     carrier="hydrogen", capacity_mw=max(peak, 1.0),
                                     activation_price=h2_imp_price, is_h2_import=True,
                                     pemmdb_sheet="(backstop)"))
            supply = pd.concat([supply, pd.DataFrame(imp_rows)], ignore_index=True)
            config.note_approximation(
                f"H2 load-shed/import backstop added on every H2 node ({len(imp_rows)} producers) "
                f"priced at the TYNDP H2 commodity price {h2_imp_price:.1f} EUR/MWh "
                f"({h2_gj:.2f} EUR/GJ x3.6); guarantees H2 feasibility and represents merchant H2 "
                "imports. Applies to Zone-1 too (local load-shed, not a cross-border edge).")
        else:
            config.note_approximation("H2 import backstop requested but no Hydrogen price found — skipped (flagged).")

    # ---- 3. costs (merit order) --------------------------------------------
    costs = _timed(timings, "cost table", techno.build_cost_table, supply, YEAR)
    cost_by_asset = costs.set_index("asset").to_dict("index")

    # ---- 3b. hydro inflow / availability profiles + milestone updates -------
    hydro_ap, hydro_rp, hydro_ms = _timed(
        timings, "hydro profiles", hyd.build_hydro_profiles, cap, YEAR)
    # SMR carries its own cost fields from the extractor. Fold its gas-fuel (commodity) INTO
    # operational_cost so the SRMC is all-in (VO&M + CO2 + fuel) like the thermal fleet — the flow's
    # commodity_price/producer_efficiency are blanked at flow-build (cost double-count fix #1).
    for _, r in smr.iterrows():
        cost_by_asset.setdefault(r["asset"], {})
        cost_by_asset[r["asset"]].update(
            operational_cost=float(r.get("operational_cost", 0.0)) + float(r.get("commodity_price", 0.0)),
            commodity_price=r.get("commodity_price", 0.0),
            producer_efficiency=r.get("efficiency", 1.0))
    cap_by_asset = supply.set_index("asset")["capacity_mw"].to_dict()
    type_by_asset = supply.set_index("asset")["tulipa_type"].to_dict()

    # offshore-hub nodes (OFFSHORE_HUB_MODE == "hub"): each hub is its own zero-demand bus
    hub_nodes = (sorted(set(supply.loc[supply["hub_node"] == True, "node"]))
                 if "hub_node" in supply.columns else [])

    # ---- 4. flows: crossborder (transport) + connectivity (non-transport) ---
    e_nodes_all = list(e_nodes) + hub_nodes           # hub buses count as electricity nodes
    xb_flows = _timed(
        timings, "cross-border flows", xb.to_flows,
        capacity_year, set(e_nodes_all), set(h2_nodes))
    if capacity_year != YEAR:
        for column in ("from_asset", "to_asset"):
            xb_flows[column] = xb_flows[column].str.replace(
                f"_Demand_{capacity_year}", f"_Demand_{YEAR}", regex=False)
    e_demand_set = set(e_nodes_all); h2_demand_set = set(h2_nodes)
    conn_flows = pd.DataFrame(_timed(
        timings, "connectivity", conn.build_flows,
        supply, YEAR, e_demand_set, h2_demand_set))

    # ---- 5. assemble Tulipa frames -----------------------------------------
    asset_rows, both_rows, comm_rows, mile_rows = [], [], [], []

    # supply assets
    uc_applied, uc_partial, uc_ramp_dropped = [], [], []
    for _, r in supply.iterrows():
        a = r["asset"]; t = r["tulipa_type"]; capmw = float(r.get("capacity_mw") or 0.0)
        is_storage = (t == "storage")
        stomwh = float(r.get("capacity_storage_mwh") or 0.0)
        e2p = float(r.get("energy_to_power_ratio") or 0.0)

        # ---- UC core (config.ENABLE_UNIT_COMMITMENT) --------------------------------------
        # Thermal-sheet assets with a unit count: capacity becomes the UNIT size, initial_units
        # the unit count; min stable % -> min_operating_point (p.u.); ramp MW/h -> p.u./h of the
        # unit size. Missing PEMMDB values leave the field empty (schema default; flagged) — never
        # substituted. OFF -> this block is skipped entirely (byte-identical baseline).
        asset_cap, n_units = capmw, (1.0 if capmw > 0 else 0.0)
        if r.get("pemmdb_sheet") == "SMR" and capmw > 0:
            # Continuous 1 MW-H2 units preserve existing fleet capacity while making
            # endogenous additions independent of each node's inherited fleet size.
            asset_cap, n_units = 1.0, capmw
        uc_fields = {}
        n_u = pd.to_numeric(r.get("n_units"), errors="coerce")
        if (config.ENABLE_UNIT_COMMITMENT and r.get("pemmdb_sheet") == "Thermal"
                and pd.notna(n_u) and n_u >= 1 and capmw > 0):
            n_units = float(int(n_u))
            asset_cap = capmw / n_units
            uc_fields = dict(unit_commitment=config.UC_METHOD,
                             unit_commitment_integer=_b(config.UC_INTEGER_UNITS))
            ms = pd.to_numeric(r.get("min_stable_pct"), errors="coerce")
            if pd.notna(ms) and 0 < ms <= 100:
                uc_fields["min_operating_point"] = round(float(ms) / 100.0, 6)
            # Ramp: PEMMDB rows are FLEET aggregates, so p.u./h = MW/h / fleet MW (Tulipa scales it
            # by capacity x units_on). UNITS GUARDRAIL: the PEMMDB column is unit-inconsistent —
            # FR/PL/BE etc. entered true MW/h, DE/NL entered small legacy constants (likely MW/min)
            # that read as absurd MW/h. A converted ramp implying > RAMP_MAX_FULL_LOAD_H hours to
            # full load is physically meaningless for any thermal fleet -> treated as a units error:
            # ramp DROPPED (unconstrained), never rescaled by a guessed factor. All drops flagged.
            RAMP_MAX_FULL_LOAD_H = 48.0   # legit slow fleets ~20 h (FR nuclear); bogus ones 500-1200 h
            for key, val in (("max_ramp_up", pd.to_numeric(r.get("ramp_up_mw_h"), errors="coerce")),
                             ("max_ramp_down", pd.to_numeric(r.get("ramp_dn_mw_h"), errors="coerce"))):
                if pd.notna(val) and val > 0:
                    frac = float(val) / capmw
                    if frac >= 1.0 / RAMP_MAX_FULL_LOAD_H:
                        uc_fields[key] = round(frac, 6)
                    else:
                        uc_ramp_dropped.append(f"{a}.{key}={val:g}MW/h->{frac:.5f}pu/h")
            if "max_ramp_up" in uc_fields or "max_ramp_down" in uc_fields:
                uc_fields["ramping"] = _b(True)
            uc_applied.append(a)
            if "min_operating_point" not in uc_fields or "ramping" not in uc_fields:
                uc_partial.append(a)

        baseline_zero = r.get("_baseline_zero") is True
        if baseline_zero:
            n_units = 0.0

        # must-run sub-assets (pemmdb_sheet 'Thermal(MR)'): hard hourly floor via Tulipa's
        # documented no-UC construct — unit_commitment='none' + min_operating_point > 0.
        mr_fields = {}
        if r.get("must_run") is True:
            mr_fields = dict(unit_commitment="none",
                             min_operating_point=float(r.get("mr_min_operating_point") or 0.0))
        asset_rows.append(dict(asset=a, type=t, capacity=asset_cap,
                               capacity_storage_energy=stomwh,
                               energy_to_power_ratio=e2p,
                               investment_method="none",
                               storage_method_energy="",
                               use_inter_period_constraints=_b(
                                   is_storage and r.get("is_seasonal") is True),
                               **uc_fields, **mr_fields))
        both_rows.append(dict(asset=a, commission_year=YEAR, milestone_year=YEAR,
                              initial_units=n_units,
                              initial_storage_units=(
                                  1.0 if (is_storage and stomwh > 0 and not baseline_zero) else 0.0),
                              decommissionable=_b(False)))
        ci = cost_by_asset.get(a, {})
        comm_rows.append(dict(asset=a, commission_year=YEAR,
                              conversion_efficiency=(float(ci.get("producer_efficiency", 1.0))
                                                     if t == "conversion" else 1.0),
                              investment_cost=0.0, fixed_cost=0.0,
                              storage_charging_efficiency=_stor_eff(r, "charging") if is_storage else 1.0,
                              storage_discharging_efficiency=_stor_eff(r, "discharging") if is_storage else 1.0))
        hm = hydro_ms.get(a, {})
        mile_rows.append(dict(asset=a, milestone_year=YEAR, investable=_b(False),
                              peak_demand=0.0,
                              storage_inflows=float(hm.get("storage_inflows", 0.0)),
                              max_energy_timeframe_partition=hm.get("max_energy_timeframe_partition"),
                              min_energy_timeframe_partition=(float(r["mr_min_energy_mwh"])
                                                              if r.get("must_run") is True else None),
                              initial_storage_level=hm.get("initial_storage_level")))

    if uc_applied:
        config.note_assumption(
            f"Unit-commitment core ON ({config.UC_METHOD}, integer={config.UC_INTEGER_UNITS}): "
            f"{len(uc_applied)} thermal assets converted to per-unit capacity + initial_units = "
            "PEMMDB unit count, with min_operating_point (min stable %/100) and ramping limits "
            "(MW/h / unit size). Min up/down times and start-up costs exist in PEMMDB_CommonData "
            "but have no construct in this Tulipa schema -> NOT modelled (documented gap).")
        if uc_partial:
            config.note_approximation(
                f"UC: {len(uc_partial)} assets missing min-stable and/or ramp rates in PEMMDB -> "
                f"those fields left at schema defaults (no substitution): {uc_partial[:8]}"
                f"{'...' if len(uc_partial) > 8 else ''}")
        if uc_ramp_dropped:
            config.note_approximation(
                f"UC units guardrail: {len(uc_ramp_dropped)} ramp entries implied > 48 h to full "
                "load (PEMMDB ramp column unit-inconsistent: some TSOs entered legacy MW/min-style "
                "constants in the MW/h column) -> ramp limit DROPPED (unconstrained), no rescaling "
                f"guessed: {uc_ramp_dropped[:6]}{'...' if len(uc_ramp_dropped) > 6 else ''}")

    # demand assets
    for _, r in demand_assets.iterrows():
        a = r["asset"]
        asset_rows.append(dict(asset=a, type="consumer", capacity=0.0,
                               capacity_storage_energy=0.0, energy_to_power_ratio=0.0,
                               investment_method="none", storage_method_energy="",
                               use_inter_period_constraints=_b(False)))
        both_rows.append(dict(asset=a, commission_year=YEAR, milestone_year=YEAR,
                              initial_units=1.0, initial_storage_units=0.0,
                              decommissionable=_b(False)))
        comm_rows.append(dict(asset=a, commission_year=YEAR, conversion_efficiency=1.0,
                              investment_cost=0.0, fixed_cost=0.0,
                              storage_charging_efficiency=1.0, storage_discharging_efficiency=1.0))
        mile_rows.append(dict(asset=a, milestone_year=YEAR, investable=_b(False),
                              peak_demand=float(peaks.get(a, 0.0)), storage_inflows=0.0))

    # offshore-hub buses (hub mode): zero-demand consumer nodes so the hub wind producer + its
    # transmission cables have a balance point. No demand, no profile.
    for hub in hub_nodes:
        a = f"{hub}_E_Demand_{YEAR}"
        asset_rows.append(dict(asset=a, type="consumer", capacity=0.0,
                               capacity_storage_energy=0.0, energy_to_power_ratio=0.0,
                               investment_method="none", storage_method_energy="",
                               use_inter_period_constraints=_b(False)))
        both_rows.append(dict(asset=a, commission_year=YEAR, milestone_year=YEAR,
                              initial_units=1.0, initial_storage_units=0.0,
                              decommissionable=_b(False)))
        comm_rows.append(dict(asset=a, commission_year=YEAR, conversion_efficiency=1.0,
                              investment_cost=0.0, fixed_cost=0.0,
                              storage_charging_efficiency=1.0, storage_discharging_efficiency=1.0))
        mile_rows.append(dict(asset=a, milestone_year=YEAR, investable=_b(False),
                              peak_demand=0.0, storage_inflows=0.0))
    if hub_nodes:
        config.note_assumption(
            f"Offshore-hub mode: {len(hub_nodes)} hub bus nodes created (zero demand) with their "
            "wind producers + ReferenceGrid cables to neighbours.")

    # ENS producer (single asset, wired to every demand node below) — 2024 design
    if config.ENABLE_ENS:
        asset_rows.append(dict(asset="ens", type="producer", capacity=config.ENS_CAPACITY_MW,
                               capacity_storage_energy=0.0, energy_to_power_ratio=0.0,
                               investment_method="none", storage_method_energy="",
                               use_inter_period_constraints=_b(False)))
        both_rows.append(dict(asset="ens", commission_year=YEAR, milestone_year=YEAR,
                              initial_units=1.0, initial_storage_units=0.0,
                              decommissionable=_b(False)))
        comm_rows.append(dict(asset="ens", commission_year=YEAR, conversion_efficiency=1.0,
                              investment_cost=0.0, fixed_cost=0.0,
                              storage_charging_efficiency=1.0, storage_discharging_efficiency=1.0))
        mile_rows.append(dict(asset="ens", milestone_year=YEAR, investable=_b(False),
                              peak_demand=0.0, storage_inflows=0.0))
    flow_rows, fboth_rows, fcomm_rows, fmile_rows = [], [], [], []

    def add_flow(frm, to, carrier, is_transport, capacity, op=0.0, commodity=0.0,
                 prod_eff=1.0, conv=1.0, capacity_coefficient=1.0,
                 iexp=None, iimp=None):
        flow_rows.append(dict(from_asset=frm, to_asset=to, carrier=carrier,
                              is_transport=_b(is_transport),
                              capacity=(float(capacity) if capacity is not None else pd.NA)))
        fcomm_rows.append(dict(from_asset=frm, to_asset=to, commission_year=YEAR,
                               capacity_coefficient=float(capacity_coefficient),
                               conversion_coefficient=float(conv),
                               producer_efficiency=float(prod_eff), investment_cost=0.0, fixed_cost=0.0))
        fmile_rows.append(dict(from_asset=frm, to_asset=to, milestone_year=YEAR,
                               operational_cost=float(op), commodity_price=float(commodity),
                               investable=_b(False)))
        if is_transport:
            fboth_rows.append(dict(from_asset=frm, to_asset=to, commission_year=YEAR,
                                   milestone_year=YEAR,
                                   initial_export_units=float(iexp or 0.0),
                                   initial_import_units=float(iimp or 0.0),
                                   decommissionable=_b(False)))

    for _, r in xb_flows.iterrows():
        add_flow(r["from_asset"], r["to_asset"], r["carrier"], True, r["capacity"],
                 iexp=r["initial_export_units"], iimp=r["initial_import_units"])

    for _, r in conn_flows.iterrows():
        frm, to = r["from_asset"], r["to_asset"]
        ci = cost_by_asset.get(frm, {})
        op = float(ci.get("operational_cost", 0.0)) if frm in cost_by_asset else 0.0
        # #1 cost double-count: operational_cost is the ALL-IN SRMC (VO&M + fuel/eff + CO2), so
        # commodity_price is blanked and producer_efficiency must not re-scale it. producer_efficiency
        # is kept ONLY where it is the asset's conversion physics (conversion assets, e.g. the
        # electrolyser output flow); pure producers get 1.0 (their fuel/eff is already inside SRMC).
        is_conv = type_by_asset.get(frm) == "conversion"
        prod_eff = float(ci.get("producer_efficiency", 1.0)) if is_conv else 1.0
        # #2 non-transport flows carry NO capacity (the asset's own capacity governs); blank it so it
        # can never over-constrain. Transport flows keep their NTC capacity (set in the xb/ENS blocks).
        add_flow(frm, to, r["carrier"], False, None, op=op, commodity=0.0,
                 prod_eff=prod_eff, conv=float(r.get("conversion_coefficient", 1.0)),
                 capacity_coefficient=float(r.get("capacity_coefficient", 1.0)))

    # ENS: a transport flow from the single 'ens' producer to EVERY demand node
    # (electricity + hydrogen), priced at VoLL. Guarantees feasibility; 2024 design.
    if config.ENABLE_ENS:
        n_ens = 0
        for node in e_nodes:
            add_flow("ens", f"{node}_E_Demand_{YEAR}", "electricity", True,
                     config.ENS_CAPACITY_MW, op=config.ENS_PRICE_EUR_PER_MWH,
                     iexp=1.0, iimp=0.0)
            n_ens += 1
        for node in h2_nodes:
            add_flow("ens", f"{node}_H_Demand_{YEAR}", "hydrogen", True,
                     config.ENS_CAPACITY_MW, op=config.ENS_PRICE_EUR_PER_MWH,
                     iexp=1.0, iimp=0.0)
            n_ens += 1
        config.note_assumption(
            f"Universal ENS backstop (2024 design): single 'ens' producer wired by transport "
            f"flow to all {n_ens} demand nodes, capacity {config.ENS_CAPACITY_MW:.0f} MW at "
            f"{config.ENS_PRICE_EUR_PER_MWH:.0f} EUR/MWh (VoLL). Unmet demand -> ens usage in results.")

    # ---- 6. profiles --------------------------------------------------------
    ap_demand = dframes["assets_profiles"].copy(); ap_demand["commission_year"] = YEAR
    rp_demand = dframes["profiles_rep_periods"]
    ap_vre, rp_vre, missing_vre = _timed(
        timings, "VRE profiles", vre.build_vre_profiles, cap, YEAR)
    if len(ap_vre):
        ap_vre = ap_vre.copy(); ap_vre["commission_year"] = YEAR
    ap_hyd = hydro_ap.copy()
    if len(ap_hyd):
        ap_hyd["commission_year"] = YEAR
    prof_parts = [ap_demand, ap_vre, ap_hyd]
    rp_parts = [rp_demand, rp_vre, hydro_rp]
    if h2imp_ap is not None and len(h2imp_ap):        # hourly pipeline-corridor capacity profiles
        h2imp_ap = h2imp_ap.copy(); h2imp_ap["commission_year"] = YEAR
        prof_parts.append(h2imp_ap); rp_parts.append(h2imp_rp)
    if getattr(config, "ENABLE_OTHER_RES", False):    # PEMMDB 'Other RES' hourly output series
        ores_ap, ores_rp = _timed(
            timings, "Other RES profiles", capmod.build_other_res_profiles, cap, YEAR)
        if len(ores_ap):
            ores_ap["commission_year"] = YEAR
            prof_parts.append(ores_ap); rp_parts.append(ores_rp)
    assets_profiles = pd.concat(prof_parts, ignore_index=True)
    profiles_rep_periods = pd.concat(rp_parts, ignore_index=True)

    # ---- 7. temporal metadata (single rep period = whole year) -------------
    rep_periods_data = pd.DataFrame([dict(milestone_year=YEAR, rep_period=1, num_timesteps=HOURS, resolution=1.0)])
    rep_periods_mapping = pd.DataFrame([dict(
        milestone_year=YEAR, period=1, rep_period=1, scenario=1, weight=1.0)])
    timeframe_data = pd.DataFrame([dict(milestone_year=YEAR, period=1, num_timesteps=HOURS)])
    model_parameters = pd.DataFrame([dict(
        discount_year=YEAR, discount_rate=0.0, power_system_base=100.0,
        risk_aversion_weight_lambda=0.0, risk_aversion_confidence_level_alpha=0.95)])

    frames = {
        "asset": pd.DataFrame(asset_rows),
        "asset_both": pd.DataFrame(both_rows),
        "asset_commission": pd.DataFrame(comm_rows),
        "asset_milestone": pd.DataFrame(mile_rows),
        "flow": pd.DataFrame(flow_rows),
        "flow_both": pd.DataFrame(fboth_rows),
        "flow_commission": pd.DataFrame(fcomm_rows),
        "flow_milestone": pd.DataFrame(fmile_rows),
        "assets_profiles": assets_profiles,
        "profiles_rep_periods": profiles_rep_periods,
        "rep_periods_data": rep_periods_data,
        "rep_periods_mapping": rep_periods_mapping,
        "timeframe_data": timeframe_data,
        "model_parameters": model_parameters,
    }

    # ---- 8b. Endogenous synthetic fuels (ADDITIVE, toggleable) --------------
    # Per-country synthesis draws H2 from the SHARED {cc}h2 nodes -> couples synfuel demand to
    # H2 and electricity prices. EU-level demand + imports per TYNDP NT+. See synfuel_pipeline.
    retained_dispatch_assets = set()
    synfuel_ctx = None
    if getattr(config, "ENABLE_SYNFUELS", False):
        import synfuel_pipeline as synf
        sframes, synfuel_ctx = _timed(
            timings, "synfuels", synf.build, YEAR, h2_nodes)
        if "asset" in sframes:
            retained_dispatch_assets.update(sframes["asset"]["asset"].astype(str))
        for k, sdf in sframes.items():
            if sdf is not None and len(sdf):
                frames[k] = pd.concat([frames[k], sdf], ignore_index=True)

    # ---- 8. HHP heat sector (ADDITIVE, toggleable) -------------------------
    # With config.ENABLE_HEAT_HHP off this block is skipped and the build is identical to the
    # baseline. With it on, heat_pipeline returns ONLY the heat rows, concatenated per frame.
    heat_ctx = None
    if config.ENABLE_HEAT_HHP:
        import heat_pipeline as heat
        hframes, heat_ctx = _timed(
            timings, "heat", heat.build, YEAR, e_nodes, h2_nodes)
        if "asset" in hframes:
            retained_dispatch_assets.update(hframes["asset"]["asset"].astype(str))
        for k, hdf in hframes.items():
            if hdf is not None and len(hdf):
                frames[k] = pd.concat([frames[k], hdf], ignore_index=True)

    # ---- 9. Time and existing-capacity policy -------------------------------------
    # Snapshot modes contain exactly the selected native TYNDP year. The helper remains
    # isolated for the future multi-year implementation, which must assemble native yearly
    # snapshots and apply retirement/vintage survival rather than clone this snapshot.
    frames = _validate_snapshot_scope(frames, YEAR, MILESTONE_YEARS)
    frames = _apply_existing_capacity_policy(frames, retained_dispatch_assets)

    # ---- 10. Investment wiring (sweep Gate A; symmetric in base + all arms) ---------
    # Runs after milestone expansion so commission-year costs and limits can be assigned
    # independently. It still sees every asset row, including heat/synfuel additions.
    if getattr(config, "ENABLE_INVESTMENT", False):
        import investment_pipeline
        _timed(timings, "investment", investment_pipeline.apply, frames)

    # TulipaIO preserves blank CSV strings as missing before schema defaults are populated.
    # Materialize the complete v0.22 contract before validation and JuMP construction.
    schema.materialize_defaults(frames)

    timings["total assembly"] = perf_counter() - assembly_start
    print(f"  [timing] total assembly: {timings['total assembly']:.2f} s", flush=True)

    return frames, dict(supply=supply, demand=demand_assets, peaks=peaks,
                        e_nodes=e_nodes, h2_nodes=h2_nodes, costs=costs,
                        elec_wide=elec_wide, h2_wide=h2_wide, missing_vre=missing_vre,
                        heat=heat_ctx, synfuels=synfuel_ctx, timings=timings)


# table name -> output filename (preserve 2024 hyphenated interface names)
FILENAME = {
    "asset": "asset.csv", "asset_both": "asset-both.csv",
    "asset_commission": "asset-commission.csv", "asset_milestone": "asset-milestone.csv",
    "flow": "flow.csv", "flow_both": "flow-both.csv",
    "flow_commission": "flow-commission.csv", "flow_milestone": "flow-milestone.csv",
    "assets_profiles": "assets-profiles.csv", "profiles_rep_periods": "profiles-rep-periods.csv",
    "rep_periods_data": "rep-periods-data.csv", "rep_periods_mapping": "rep-periods-mapping.csv",
    "timeframe_data": "timeframe-data.csv", "model_parameters": "model-parameters.csv",
}


def export(frames):
    tmpl = schema.load_templates()
    out = config.OUTPUT_DIR
    out.mkdir(exist_ok=True)
    # provenance stamp: a results folder that doesn't state its scenario-year/weather is a trap
    import datetime
    investable_techs = list(getattr(config, "INVESTABLE_TECHS", []))
    (out / "provenance.txt").write_text(
        f"scenario: {getattr(config, 'TYNDP_SCENARIO', 'NT')}\n"
        f"target_year: {config.SELECTED_YEAR}\n"
        f"existing_capacity_year: {getattr(config, 'EXISTING_CAPACITY_YEAR', config.SELECTED_YEAR)}\n"
        f"greenfield: {getattr(config, 'GREENFIELD', False)}\n"
        "greenfield_retained_dispatch_infrastructure: fixed hydro storage with inflows, "
        "transport capacities, heat production, synthetic-fuel production/imports "
        "(investment may be added later)\n"
        f"milestone_years: {list(getattr(config, 'MILESTONE_YEARS', [config.SELECTED_YEAR]))}\n"
        f"climate_year: {getattr(config, 'CANONICAL_MODEL', '?')}_{getattr(config, 'CANONICAL_PROJYEAR', '?')} "
        f"(label {getattr(config, 'CANONICAL_WS_LABEL', '?')}, Table-35 weight "
        f"{getattr(config, 'CANONICAL_WEIGHT', '?')})\n"
        f"offshore_mode: {getattr(config, 'OFFSHORE_HUB_MODE', 'radial')} "
        "(radial = OBZ excluded as zones; hub wind + external cables re-mapped onto host onshore zones)\n"
        f"perimeter: {getattr(config, 'PERIMETER', '?')}\n"
        f"unit_commitment: {getattr(config, 'ENABLE_UNIT_COMMITMENT', False)} | synfuels: "
        f"{getattr(config, 'ENABLE_SYNFUELS', False)} | h2_import_bands: "
        f"{getattr(config, 'ENABLE_H2_IMPORT_BANDS', False)} | heat_hhp: "
        f"{getattr(config, 'ENABLE_HEAT_HHP', False)}\n"
        f"investment: {getattr(config, 'ENABLE_INVESTMENT', False)} | "
        f"investable_technologies ({len(investable_techs)}): "
        f"{', '.join(investable_techs) if investable_techs else 'none'} | "
        "costs: costs_harmonised.csv | "
        f"voll_eur_mwh: {config.ENS_PRICE_EUR_PER_MWH}\n"
        f"data_folder: {config.DATA_2026}\n"
        f"built: {datetime.datetime.now().isoformat(timespec='seconds')}\n")
    schema_name = {"assets_profiles": "assets_profiles", "profiles_rep_periods": "profiles_rep_periods",
                   "rep_periods_data": "rep_periods_data", "rep_periods_mapping": "rep_periods_mapping",
                   "timeframe_data": "timeframe_data", "model_parameters": "model_parameters"}
    for table, df in frames.items():
        tkey = table
        if tkey in tmpl:
            df = schema.align_to_template(df, tmpl[tkey])
        df.to_csv(out / FILENAME[table], index=False)
    return out
