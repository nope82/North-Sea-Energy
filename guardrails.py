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
        grid_charged = len(flow[flow["to_asset"] == a]) > 0   # any incoming (charge) flow
        inflow = float(inflow_by.get(a, 0.0) or 0.0)
        if grid_charged:
            bad8.append(f"{a} grid-chargeable")
        if inflow <= 0:
            bad8.append(f"{a} inflow=0")
    results.append(("G8", "MEDIUM", not bad8,
                    "reservoirs inflow-fed and not grid-chargeable"
                    if not bad8 else f"reservoir issues: {bad8}"))

    # G9 — inflow-fed storage cannot structurally OVERFLOW (Tulipa has no spill path; an hour where
    # inflow > turbine + storage headroom makes the LP INFEASIBLE — caught live on LV00 pondage 2050
    # after a 310h solve attempt; this check costs seconds and runs pre-solve).
    bad9 = []
    inflow_names = set(ap.loc[ap["profile_type"].eq("inflows"), "profile_name"])
    negative_inflows = rp[
        rp["profile_name"].isin(inflow_names)
        & pd.to_numeric(rp["value"], errors="coerce").lt(0)
    ]
    if not negative_inflows.empty:
        counts = negative_inflows.groupby("profile_name").size().to_dict()
        bad9.append(f"negative inflow profile values: {counts}")
    if am is not None and "storage_inflows" in am.columns:
        asset_both = frames.get("asset_both")
        initial_power_units = {}
        initial_storage_units = {}
        if asset_both is not None and len(asset_both):
            unit_values = asset_both[["asset", "initial_units", "initial_storage_units"]].copy()
            for column in ("initial_units", "initial_storage_units"):
                unit_values[column] = pd.to_numeric(unit_values[column], errors="coerce").fillna(0.0)
            unit_totals = unit_values.groupby("asset")[["initial_units", "initial_storage_units"]].sum()
            initial_power_units = unit_totals["initial_units"].to_dict()
            initial_storage_units = unit_totals["initial_storage_units"].to_dict()
        cap_of = {}
        for _, asset_row in asset_df.iterrows():
            asset = asset_row["asset"]
            power = pd.to_numeric(asset_row.get("capacity"), errors="coerce")
            storage = pd.to_numeric(asset_row.get("capacity_storage_energy", 0), errors="coerce")
            power_units = initial_power_units.get(asset, 1.0)
            storage_units = initial_storage_units.get(asset, 1.0)
            cap_of[asset] = (
                (float(power) if pd.notna(power) else 0.0) * float(power_units),
                (float(storage) if pd.notna(storage) else 0.0) * float(storage_units),
            )
        init_of = dict(zip(am["asset"], am.get("initial_storage_level", [None] * len(am))))
        for _, r in am[am["storage_inflows"].fillna(0) > 0].iterrows():
            a = r["asset"]; annual = float(r["storage_inflows"])
            available = cap_of.get(a, (0.0, 0.0))
            if available == (0.0, 0.0):
                bad9.append(f"{a} inflow {annual:,.0f} MWh with zero available storage units")
                continue
            prof = rp[rp["profile_name"] == f"{a}_inflow"].sort_values("timestep")["value"].to_numpy()
            if not len(prof):
                continue
            turb, cap = available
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
                    "inflow profiles nonnegative and no forced storage overflow detected"
                    if not bad9 else f"negative inflow or structural overflow: {bad9}"))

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
                cost_num = pd.to_numeric(c_inv["investment_cost"], errors="coerce")
                miss = c_inv[cost_num.isna() | (cost_num <= 0)]["asset"].tolist()
                if miss:
                    bad10.append(f"investment_cost empty/<=0 on {len(miss)}: {miss[:4]}")
        elif getattr(config, "ENABLE_INVESTMENT", False):
            bad10.append("ENABLE_INVESTMENT=True but zero investable assets in build")
    results.append(("G10", "CRITICAL", not bad10,
                    "investable assets have complete annuity inputs (or none investable)"
                    if not bad10 else f"investment wiring broken: {bad10}"))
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
