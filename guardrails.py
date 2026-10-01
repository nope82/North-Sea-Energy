"""Build-time guardrails (input side) — diagnostic report section 6.

Run on the ASSEMBLED inputs before the Tulipa solve. CRITICAL/HIGH failures stop
the build (raise SystemExit); MEDIUM/INFO are logged. Result-side checks
(G3 net positions, G4 VOLL hours, realised G2/G5) run in the post-processing
step after the solve, not here.

  G1 CRITICAL  every VRE asset has an availability profile
               (missing -> Tulipa defaults to 100% on: the Belgium phantom plant)
  G2 CRITICAL  implied VRE capacity factor within bounds (solar <=0.25, wind <=0.60)
  G6 MEDIUM    no UNINTENDED isolated demand node (intended islands are config exceptions)
"""
from __future__ import annotations
import pandas as pd
import config

SOLAR_CF_MAX = 0.25
# Best North-Sea/Norwegian offshore sites in PECD v4.2 reach ~0.61 annual CF (e.g. NOSF hub);
# the cap accommodates genuine high-quality offshore while still catching a profile/units bug.
WIND_CF_MAX = 0.65
# demand nodes intentionally isolated (no interconnectors) — accepted G6 exceptions.
# UKh2 is an intended H2 island. (DEh2Z1 is now fed by the intra-DE DEh2->DEh2Z1 pipeline,
# so it is no longer isolated and is deliberately NOT listed here — G6 must confirm the link.)
ACCEPTED_ISLANDS = getattr(config, "ACCEPTED_ISLANDS", ["UKh2"])


def _vre_assets(asset_df):
    m = asset_df["asset"].str.contains("Wind|Solar", regex=True)
    if "type" in asset_df.columns:
        m &= asset_df["type"].eq("producer")
    return set(asset_df.loc[m, "asset"])


def check_inputs(frames):
    asset_df = frames["asset"]; ap = frames["assets_profiles"]
    rp = frames["profiles_rep_periods"]; flow = frames["flow"]
    results = []   # (id, severity, passed, message)

    # G1 — every VRE asset has an availability profile
    vre = _vre_assets(asset_df)
    have = set(ap.loc[ap["profile_type"].eq("availability"), "asset"])
    miss = sorted(vre - have)
    results.append(("G1", "CRITICAL", not miss,
                    "every VRE asset has an availability profile" if not miss
                    else f"VRE assets with NO profile (default to 100% on): {miss}"))

    # G2 — implied capacity factor within bounds
    cf = rp.groupby("profile_name")["value"].mean()
    name_of = dict(zip(ap["asset"], ap["profile_name"]))
    bad = []
    for a in sorted(vre & have):
        c = float(cf.get(name_of.get(a, ""), 0.0))
        if "Solar" in a and c > SOLAR_CF_MAX:
            bad.append(f"{a} CF={c:.2f}>{SOLAR_CF_MAX}")
        elif "Wind" in a and c > WIND_CF_MAX:
            bad.append(f"{a} CF={c:.2f}>{WIND_CF_MAX}")
    results.append(("G2", "CRITICAL", not bad,
                    "implied VRE capacity factors within bounds" if not bad
                    else f"implausible implied CF: {bad}"))

    # G6 — no UNINTENDED isolated demand node (MEDIUM)
    if "type" in asset_df.columns:
        consumers = set(asset_df.loc[asset_df["type"].eq("consumer"), "asset"])
    else:
        consumers = set()
    is_tx = flow["is_transport"].astype(str).str.lower().eq("true")
    connected = set(flow.loc[is_tx, "from_asset"]) | set(flow.loc[is_tx, "to_asset"])
    isolated = [c for c in sorted(consumers) if c not in connected]
    # Heat demand nodes ({C}_HH2_heat / {C}_HCH4_heat) are intentionally LOCAL: served by their
    # heat-pump/boiler conversions + shed (all non-transport flows), never by interconnectors.
    # They are not electricity/H2 islands, so they are not G6 failures. (No-op when heat is off.)
    # EU synfuel nodes (EU_SNG_Demand / EU_ELiquids_Demand) are served by non-transport synthesis
    # + import flows only — intentionally not on the transport grid, like the heat nodes.
    unintended = [c for c in isolated
                  if c.split("_")[0] not in ACCEPTED_ISLANDS and not str(c).endswith("_heat")
                  and not str(c).startswith("EU_")]
    results.append(("G6", "MEDIUM", not unintended,
                    f"no unintended isolated demand node (accepted islands: {ACCEPTED_ISLANDS})"
                    if not unintended else f"UNINTENDED isolated demand nodes: {unintended}"))

    # G7 — electricity storage carries realistic (non-lossless) round-trip efficiency
    ac = frames.get("asset_commission")
    types = dict(zip(asset_df["asset"], asset_df["type"])) if "type" in asset_df.columns else {}
    lossless = []
    if ac is not None:
        for _, r in ac.iterrows():
            a = r["asset"]
            if types.get(a) != "storage" or "H2_Storage" in a or "Reservoir" in a or "Pondage" in a:
                continue                    # reservoir/pondage are generation-only; H2 store ok
            ce = r.get("storage_charging_efficiency"); de = r.get("storage_discharging_efficiency")
            rte = (float(ce) * float(de)) if (pd.notna(ce) and pd.notna(de)) else 1.0
            if not (0.30 <= rte <= 0.98):                  # lossless or implausible
                lossless.append(f"{a} RTE={rte:.3f}")
    results.append(("G7", "HIGH", not lossless,
                    "storage round-trip efficiencies realistic (no lossless wash trade)"
                    if not lossless else f"lossless/implausible storage RTE: {lossless}"))

    # G8 — conventional reservoirs are inflow-fed and NOT grid-chargeable
    am = frames.get("asset_milestone")
    inflow_by = dict(zip(am["asset"], am["storage_inflows"])) if am is not None and "storage_inflows" in am.columns else {}
    res = [a for a in asset_df["asset"] if "Hydro_Reservoir" in a or "Hydro_Pondage" in a]
    bad8 = []
    for a in res:
        initial_units = float(
            frames["asset_both"].loc[frames["asset_both"]["asset"].eq(a), "initial_units"]
            .fillna(0).max()
        )
        grid_charged = len(flow[flow["to_asset"] == a]) > 0   # any incoming (charge) flow
        inflow = float(inflow_by.get(a, 0.0) or 0.0)
        if grid_charged:
            bad8.append(f"{a} grid-chargeable")
        if initial_units > 0 and inflow <= 0:
            bad8.append(f"{a} inflow=0")
        if initial_units <= 0 and inflow > 0:
            bad8.append(f"{a} inflow={inflow:,.0f} MWh but initial_units=0")
    results.append(("G8", "MEDIUM", not bad8,
                    "reservoirs inflow-fed and not grid-chargeable"
                    if not bad8 else f"reservoir issues: {bad8}"))

    # G9 — inflow-fed storage cannot structurally OVERFLOW (Tulipa has no spill path; an hour where
    # inflow > turbine + storage headroom makes the LP INFEASIBLE — caught live on LV00 pondage 2050
    # after a 310h solve attempt; this check costs seconds and runs pre-solve).
    bad9 = []
    if am is not None and "storage_inflows" in am.columns:
        asset_both = frames.get("asset_both")
        initial_power_units = (asset_both.set_index("asset")["initial_units"].to_dict()
                               if asset_both is not None and len(asset_both) else {})
        initial_storage_units = (asset_both.set_index("asset")["initial_storage_units"].to_dict()
                                 if asset_both is not None and len(asset_both) else {})
        cap_of = {
            row["asset"]: (
                float(row["capacity"] or 0) * float(initial_power_units.get(row["asset"], 1.0)),
                float(row.get("capacity_storage_energy", 0) or 0)
                * float(initial_storage_units.get(row["asset"], 1.0)),
            )
            for _, row in asset_df.iterrows()
        }
        init_of = dict(zip(am["asset"], am.get("initial_storage_level", [None] * len(am))))
        for _, r in am[am["storage_inflows"].fillna(0) > 0].iterrows():
            a = r["asset"]; annual = float(r["storage_inflows"])
            if cap_of.get(a, (0.0, 0.0)) == (0.0, 0.0):
                bad9.append(f"{a} inflow {annual:,.0f} MWh with zero available storage units")
                continue
            prof = rp[rp["profile_name"] == f"{a}_inflow"].sort_values("timestep")["value"].to_numpy()
            if not len(prof):
                continue
            turb, cap = (float(x or 0) for x in cap_of.get(a, (0, 0)))
            initial_level_pu = init_of.get(a)
            lvl = (float(initial_level_pu) * cap
                   if pd.notna(initial_level_pu) else 0.0)
            over = 0.0
            for v in prof * annual:
                lvl = max(0.0, lvl + v - turb)
                if lvl > cap:
                    over = max(over, lvl - cap); lvl = min(lvl, cap)
            if over > 1.0:
                bad9.append(f"{a} overflow {over:,.0f} MWh (turb {turb:.0f} MW, cap {cap:,.0f} MWh)")
    results.append(("G9", "CRITICAL", not bad9,
                    "inflow-fed storages structurally feasible (no forced overflow)"
                    if not bad9 else f"storage overflow -> LP INFEASIBLE: {bad9}"))

    # G10 — investable assets carry complete annuity inputs. Tulipa v0.22 silently
    # defaults an EMPTY economic/technical_lifetime to 1 YEAR (= full capex charged per
    # year) and discount_rate to 0 — a wrong-but-feasible model, invisible downstream
    # (investment_mechanics.md). Also: symmetry demands investability only via
    # investment_pipeline (never hand-edited), so cost fields must match its hard rules.
    bad10 = []
    if am is not None and "investable" in am.columns:
        inv_assets = set(am[am["investable"].astype(str).str.lower() == "true"]["asset"])
        if inv_assets:
            ac = frames.get("asset_commission")
            a_inv = asset_df[asset_df["asset"].isin(inv_assets)]
            for col, floor in (("discount_rate", 0.0), ("economic_lifetime", 1.0),
                               ("technical_lifetime", 1.0)):
                col_num = pd.to_numeric(a_inv.get(col), errors="coerce")
                miss = a_inv[col_num.isna() | (col_num <= floor)]["asset"].tolist()
                if miss:
                    bad10.append(f"{col} empty/<= {floor:g} on {len(miss)}: {miss[:4]}")
            if ac is not None:
                c_inv = ac[ac["asset"].isin(inv_assets)]
                energy_cost_assets = set(c_inv[
                    pd.to_numeric(c_inv["investment_cost_storage_energy"], errors="coerce") > 0
                ]["asset"])
                power_rows = c_inv[~c_inv["asset"].isin(energy_cost_assets)]
                power_cost = pd.to_numeric(power_rows["investment_cost"], errors="coerce")
                miss = power_rows[power_cost.isna() | (power_cost <= 0)]["asset"].tolist()
                energy_rows = c_inv[c_inv["asset"].isin(energy_cost_assets)]
                energy_cost = pd.to_numeric(
                    energy_rows["investment_cost_storage_energy"], errors="coerce")
                miss.extend(energy_rows[energy_cost.isna() | (energy_cost <= 0)]["asset"].tolist())
                if miss:
                    bad10.append(f"applicable investment cost empty/<=0 on {len(miss)}: {miss[:4]}")
        elif getattr(config, "ENABLE_INVESTMENT", False):
            bad10.append("ENABLE_INVESTMENT=True but zero investable assets in build")
    results.append(("G10", "CRITICAL", not bad10,
                    "investable assets have complete annuity inputs (or none investable)"
                    if not bad10 else f"investment wiring broken: {bad10}"))

    # G11 — an existing old fleet must not lose its future-build option. This applies to
    # every explicitly selected *_new technology; legacy families without approved new-build
    # costs are deliberately outside INVESTABLE_TECHS rather than assigned fabricated costs.
    bad11 = []
    if getattr(config, "ENABLE_INVESTMENT", False) and am is not None and ac is not None:
        names = set(asset_df["asset"].astype(str))
        investable_assets = set(am.loc[
            am["investable"].astype(str).str.lower().eq("true"), "asset"])
        positive_cost_assets = set(ac.loc[
            pd.to_numeric(ac["investment_cost"], errors="coerce").gt(0), "asset"])
        for new_stem in getattr(config, "INVESTABLE_TECHS", []):
            if not new_stem.endswith("_new"):
                continue
            family = new_stem[:-len("_new")]
            old_marker = f"_{family}_old"
            old_nodes = {
                asset.split("_", 1)[0] for asset in names
                if old_marker in asset and not asset.endswith("_MR")
            }
            for node in sorted(old_nodes):
                new_asset = f"{node}_{new_stem}"
                if new_asset not in names:
                    bad11.append(f"{new_asset} missing (old {family} fleet exists)")
                elif new_asset not in investable_assets:
                    bad11.append(f"{new_asset} not investable")
                elif new_asset not in positive_cost_assets:
                    bad11.append(f"{new_asset} has no positive investment cost")
    results.append(("G11", "CRITICAL", not bad11,
                    "every old fleet with a selected *_new family has a cost-complete "
                    "investable new-build option"
                    if not bad11 else f"old-to-new investment coverage broken: {bad11}"))

    # G12 — selected hydrogen turbines must be investable and correctly wired in every
    # electricity country with an H2 balance. Check every electricity node, which is stronger
    # than one arbitrary candidate per country and prevents hidden within-country restrictions.
    bad12 = []
    selected_h2_turbines = (
        set(getattr(config, "INVESTABLE_TECHS", [])) & {"Hydrogen_CCGT", "Hydrogen_OCGT"}
        if getattr(config, "ENABLE_INVESTMENT", False) else set()
    )
    if selected_h2_turbines and am is not None:
        milestone_years = sorted(pd.to_numeric(am["milestone_year"], errors="coerce").dropna().unique())
        for year_value in milestone_years:
            year = int(year_value)
            e_suffix = f"_E_Demand_{year}"
            h_suffix = f"_H_Demand_{year}"
            electricity_nodes = sorted(
                name[:-len(e_suffix)] for name in names if name.endswith(e_suffix))
            h2_countries = {name[:-len(h_suffix)][:2] for name in names if name.endswith(h_suffix)}
            investable_year = set(am.loc[
                am["milestone_year"].eq(year)
                & am["investable"].astype(str).str.lower().eq("true"), "asset"])
            flow_pairs = set(zip(flow["from_asset"], flow["to_asset"]))
            for node in electricity_nodes:
                if node[:2] not in h2_countries:
                    continue
                for stem in sorted(selected_h2_turbines):
                    asset = f"{node}_{stem}"
                    if asset not in names:
                        bad12.append(f"{asset} missing")
                        continue
                    if asset not in investable_year:
                        bad12.append(f"{asset} not investable")
                    if (asset, f"{node}_E_Demand_{year}") not in flow_pairs:
                        bad12.append(f"{asset} has no electricity output flow")
                    if not any(to_asset == asset and str(from_asset).startswith(node[:2])
                               and str(from_asset).endswith(h_suffix)
                               for from_asset, to_asset in flow_pairs):
                        bad12.append(f"{asset} has no same-country H2 input flow")
    results.append(("G12", "CRITICAL", not bad12,
                    "selected H2 CCGT/OCGT options cover every eligible electricity node"
                    if not bad12 else f"hydrogen turbine geography/wiring broken: {bad12[:12]}"))
    return results


def gate(frames, stop_on=("CRITICAL", "HIGH")):
    """Print all checks; raise SystemExit if any stop_on-severity check fails."""
    res = check_inputs(frames)
    print("\n--- INPUT GUARDRAILS (pre-solve, diagnostic-report sec 6) ---")
    for gid, sev, ok, msg in res:
        print(f"  [{gid}] {sev:8} {'PASS' if ok else 'FAIL'} - {msg}")
    fails = [r for r in res if not r[2] and r[1] in stop_on]
    if fails:
        ids = ", ".join(r[0] for r in fails)
        raise SystemExit(f"\nBUILD STOPPED - {len(fails)} {'/'.join(stop_on)} guardrail failure(s): {ids}. "
                         "Fix the inputs (see messages above) and re-run.")
    return res
