"""Capacity extraction from TYNDP 2026 PEMMDB per-node workbooks.

2024 read ONE PLEXOS workbook ('Yearly Outputs', marker 'Installed Capacities [MW]').
2026 ships ONE FILE PER NODE with category sheets (Thermal, Other Non-RES, Battery,
Electrolyser, Wind, Solar, Hydro, DSR, Other RES). This module is a full rewrite of
the extractor (pre-seam), but the produced intermediate is the recycling seam that
downstream Tulipa transforms reuse.

Units (verified against the sheets, NOT assumed):
  Thermal / Other Non-RES / Battery power : MW
  Battery / Hydro reservoir storage       : MWh / GWh (GWh converted)
  Wind / Solar installed capacities       : GW  (converted to MW)
  Hydro turbining                         : MW ; reservoir : GWh
"""
from __future__ import annotations
import re
import pandas as pd
import config, common

# ---------------------------------------------------------------- low-level helpers
def _read(path, sheet):
    return pd.read_excel(path, sheet_name=sheet, header=None)


def _num(x):
    v = pd.to_numeric(x, errors="coerce")
    return None if pd.isna(v) else float(v)


def _find_header_row(df, must_have):
    """Return index of the first row whose lowercased cells contain all `must_have` substrings."""
    for r in range(min(20, len(df))):
        cells = [str(x).strip().lower() for x in list(df.iloc[r])]
        joined = " | ".join(cells)
        if all(any(m in c for c in cells) or m in joined for m in must_have):
            return r
    return None


# ---------------------------------------------------------------- per-sheet extractors
def extract_thermal(df, node, year=None):
    """Thermal dispatchable producers. Header r7: Fuel | Type | Net generating capacity (MW).

    Also reads the UC-core columns (located by header TEXT, never position): Number of units,
    Min stable power (% of max), Ramp up/down rate (MW/h). Carried on every row; only used when
    config.ENABLE_UNIT_COMMITMENT is on (orchestrator)."""
    year = year or config.SELECTED_YEAR
    rows = []
    hdr = _find_header_row(df, ["fuel & plant type", "net generating capacity"])
    if hdr is None:
        hdr = 7
    hdr_cells = {c: str(df.iloc[hdr, c]).strip().lower() for c in range(df.shape[1])
                 if isinstance(df.iloc[hdr, c], str)}
    def hcol(sub):
        return next((c for c, v in hdr_cells.items() if sub in v), None)
    c_units, c_minstable = hcol("number of units"), hcol("min stable power")
    c_rup, c_rdn = hcol("ramp up rate"), hcol("ramp down rate")
    c_bio_u, c_bio_pct = hcol("number of biofuel units"), hcol("biofuel usage")
    c_bio_pr = hcol("custom biofuel price")
    # Unavailability block (review M1): 'Unavailability' header over three columns — forced outage (annual
    # rate) %, planned outage number of days, planned outage winter share %. Exact header text, read always,
    # used only when config.OUTAGE_DERATING is not "none" (corrections_pipeline.outage_profiles).
    c_unav = next((c for c, v in hdr_cells.items() if v == "unavailability"), None)
    unav = lambda r, k: (_num(df.iloc[r, c_unav + k]) if c_unav is not None and c_unav + k < df.shape[1] else None)
    fuel = None
    for r in range(hdr + 1, len(df)):
        f0 = df.iloc[r, 0]
        if isinstance(f0, str) and f0.strip():
            fuel = f0.strip()
        typ = df.iloc[r, 1]
        cap = _num(df.iloc[r, 2])
        if cap is None or cap <= 0 or fuel is None:
            continue
        typ = "" if (not isinstance(typ, str) or not typ.strip() or typ.strip() == "-") else typ.strip()
        name = common.slug(fuel) + (("_" + common.slug(typ)) if typ else "")
        # Hydrogen-fired plants (Hydrogen_CCGT/OCGT) are CONVERSIONS drawing real molecules from the
        # H2 demand node (H2_demand -> plant -> E_demand), so the H2 price is ENDOGENOUS. All other
        # thermal stays a producer with the fuel priced into its SRMC.
        ttype = "conversion" if fuel.strip().lower() == "hydrogen" else "producer"
        n_u = _num(df.iloc[r, c_units]) if c_units is not None else None
        r_up = _num(df.iloc[r, c_rup]) if c_rup is not None else None
        r_dn = _num(df.iloc[r, c_rdn]) if c_rdn is not None else None
        row = dict(node=node, asset=f"{node}_{name}", tulipa_type=ttype,
                   carrier="electricity", capacity_mw=cap,
                   fuel=fuel, fuel_type=(typ or "-"), pemmdb_sheet="Thermal",
                   n_units=n_u,
                   min_stable_pct=_num(df.iloc[r, c_minstable]) if c_minstable is not None else None,
                   ramp_up_mw_h=r_up, ramp_dn_mw_h=r_dn,
                   forced_outage_pct=unav(r, 0), planned_outage_days=unav(r, 1), planned_winter_pct=unav(r, 2))
        # ---- biofuel-converted units (config.ENABLE_BIOFUEL_SPLIT) ------------------------
        # PEMMDB flags biofuel plants INSIDE their host fuel row: 'Number of biofuel units'
        # (out of 'Number of units'), 'Biofuel usage [%]' (biofuel ENERGY share in those units
        # - co-firing when <100), 'Custom biofuel price (EUR/Net GJ)' (per-unit override,
        # populated for the Danish nodes only). The TYNDP dashboard's Biofuel capacity equals
        # the UNIT-share split (verified DK: 2.2412 GW vs dashboard 2.2422), so capacity is
        # prorated by units; usage% prices the co-fired energy in techno_pipeline. Host
        # fuel/type ride along for the efficiency/VoM/EF lookups. The asset name deliberately
        # avoids 'coal'/'Lignite'/'_Gas_'/'oil' substrings (NL00_Biofuel_HC_new,
        # DKE1_Biofuel_GAS_OCGT_old) so merit-order/benchmark classifiers never mistake
        # biofuel for its host fossil fuel.
        bio_u = _num(df.iloc[r, c_bio_u]) if c_bio_u is not None else None
        parts = []                       # (row_dict, part_units, benchmark_kpi)
        if (getattr(config, "ENABLE_BIOFUEL_SPLIT", False) and bio_u and bio_u > 0
                and n_u and n_u > 0 and ttype == "producer"):
            share = min(bio_u / n_u, 1.0)
            bio_mw = cap * share
            use = _num(df.iloc[r, c_bio_pct]) if c_bio_pct is not None else None
            tag = _BIO_HOST_TAG.get(fuel.strip().lower(), common.slug(fuel).upper())
            parts.append((dict(node=node,
                               asset=f"{node}_Biofuel_{tag}" + (("_" + common.slug(typ)) if typ else ""),
                               tulipa_type="producer", carrier="electricity", capacity_mw=bio_mw,
                               fuel="Biofuel", fuel_type=(typ or "-"), host_fuel=fuel,
                               bio_use_frac=(min(use / 100.0, 1.0) if use else 1.0),
                               biofuel_price_gj=_num(df.iloc[r, c_bio_pr]) if c_bio_pr is not None else None,
                               pemmdb_sheet="Thermal", n_units=float(int(bio_u)),
                               min_stable_pct=row["min_stable_pct"],
                               ramp_up_mw_h=(r_up * share if r_up else None),
                               ramp_dn_mw_h=(r_dn * share if r_dn else None),
                               forced_outage_pct=row["forced_outage_pct"],
                               planned_outage_days=row["planned_outage_days"],
                               planned_winter_pct=row["planned_winter_pct"]),
                          float(int(bio_u)), "Biofuel"))
            if bio_u < n_u:              # fossil remainder stays
                row["capacity_mw"] = cap - bio_mw
                row["n_units"] = float(int(n_u - bio_u))
                row["ramp_up_mw_h"] = r_up * (1 - share) if r_up else None
                row["ramp_dn_mw_h"] = r_dn * (1 - share) if r_dn else None
                parts.append((row, row["n_units"], _MUSTRUN_FUEL_KPI.get(fuel.strip().lower())))
        else:
            parts.append((row, float(int(n_u)) if n_u else None,
                          _MUSTRUN_FUEL_KPI.get(fuel.strip().lower())))
        # ---- monthly must-run obligations (config.ENABLE_MUST_RUN, VALIDATED cells only) ----
        # 'Number of must run units' per month (cols 7-18). Adopted only where the hard
        # interpretation reconciles with the TYNDP dashboard (mustrun_validated_cells.csv);
        # obligations sit on biofuel-converted units FIRST (they are the same physical units),
        # remainder on the fossil host — mirroring the calibration's allocation.
        mr_monthly = ([_num(df.iloc[r, c]) or 0.0 for c in range(7, 19)]
                      if getattr(config, "ENABLE_MUST_RUN", False) else [0.0] * 12)
        ms = row["min_stable_pct"]
        if max(mr_monthly) > 0 and ms and ms > 0 and n_u and n_u > 0:
            unit_mw = cap / n_u
            remaining = list(mr_monthly)
            for part, U, kpi in parts:
                alloc = [min(m, U) for m in remaining] if (U and kpi) else [0.0] * 12
                if U and kpi:
                    remaining = [m - a for m, a in zip(remaining, alloc)]
                if U and kpi and max(alloc) > 0 and _mustrun_cell_validated(node, kpi, year):
                    rows.extend(_apply_must_run(part, U, alloc, ms, unit_mw,
                                                cell=(year, _mustrun_cc(node), kpi)))
                else:
                    if U and kpi and max(alloc) > 0:
                        config.note_approximation(
                            f"Must-run SKIPPED for {part['asset']} "
                            f"({sum(alloc) / 12:.1f} avg units/mo): cell "
                            f"({year},{_mustrun_cc(node)},{kpi}) failed the "
                            "dashboard reconciliation (hard interpretation would exceed TYNDP's "
                            "own generation) — semantics on the ENTSO-E clarification list.")
                    rows.append(part)
        else:
            rows.extend(p for p, _, _ in parts)
    return rows


# month lengths, PEMMDB 2007-calendar convention (non-leap)
_MR_HOURS = [744, 672, 744, 720, 744, 720, 744, 744, 720, 744, 720, 744]
_MUSTRUN_FUEL_KPI = {"hydrogen": "Hydrogen GT", "gas": "Natural Gas", "hard coal": "Coal",
                     "lignite": "Coal", "oil shale": "Coal", "light oil": "Crude Oil",
                     "heavy oil": "Crude Oil", "nuclear": "Nuclear"}
_MR_CELLS = None


def _mustrun_cc(node):
    if node.startswith("UKNI"):
        return "NI"
    if node.startswith("UK"):
        return "UK"
    return node[:2]


def _mustrun_cells():
    """{(year, country, kpi): row} of the reconciliation whitelist whose verdict is adopted
    (config.MUSTRUN_VERDICTS; the shipped rows are 'OK'/'TIGHT')."""
    global _MR_CELLS
    if _MR_CELLS is None:
        import csv
        path = config.BASE_DIR / "mustrun_validated_cells.csv" if hasattr(config, "BASE_DIR") \
            else __import__("pathlib").Path(__file__).parent / "mustrun_validated_cells.csv"
        if not path.exists():
            raise SystemExit(f"ENABLE_MUST_RUN=True but whitelist missing: {path} — STOP.")
        adopt = set(getattr(config, "MUSTRUN_VERDICTS", ("OK", "TIGHT")))
        with open(path) as f:
            _MR_CELLS = {(int(r["year"]), r["cc"], r["kpi"]): r for r in csv.DictReader(f) if r["verdict"] in adopt}
    return _MR_CELLS


def _mustrun_cell_validated(node, kpi, year=None):
    """(year, country, kpi) must be in the frozen reconciliation whitelist."""
    return (year or config.SELECTED_YEAR, _mustrun_cc(node), kpi) in _mustrun_cells()


def _cap_mustrun_floors(df, year=None):
    """Review M3c: for whitelist cells with verdict 'CAPPED', scale every floor of the cell by
    s = min(1, dash_twh / annual energy of the cell's hourly floors), so no (country, fuel) cell is forced to
    produce more than TYNDP's own run generates there. dash_twh is the NT+ KPI dashboard generation for the
    build's weather scenario, stored in the whitelist row. Upper bound on must-run where the cap binds."""
    year = year or config.SELECTED_YEAR
    cells = {k: r for k, r in _mustrun_cells().items() if r["verdict"] == "CAPPED" and k[0] == year}
    if not cells or "mr_cell" not in df.columns:
        return df
    notes = []
    for k, r in sorted(cells.items()):
        sel = df["mr_cell"].apply(lambda c: c == k) & (df["must_run"] == True)
        if not sel.any():
            continue
        floor_twh = float((df.loc[sel, "mr_min_operating_point"].astype(float) * df.loc[sel, "capacity_mw"].astype(float)).sum()) * 8.76 / 1000.0
        dash = float(r["dash_twh"])
        s = min(1.0, dash / floor_twh) if floor_twh > 0 else 1.0
        df.loc[sel, "mr_min_operating_point"] = df.loc[sel, "mr_min_operating_point"].astype(float) * s
        notes.append(f"{k[1]} {k[2]} x{s:.3f}")
    config.note_approximation(
        "Must-run of cells whose hard reading exceeds TYNDP's generation adopted with floors capped at TYNDP's "
        f"generation per (country, fuel) (review M3c; UPPER BOUND where the cap binds): {'; '.join(notes)}.")
    return df


def _apply_must_run(part, U, alloc, ms_pct, unit_mw, cell=None):
    """Split (or annotate) one seam part for its must-run obligation.

    Hard hourly floor = MIN monthly obligation x unit size x min-stable (enforced via
    min_operating_point on a unit_commitment='none' asset — Tulipa's documented must-run
    construct); the seasonal profile enters as min_energy_timeframe_partition = the full
    monthly obligation energy (annual partition — our timeframe is one period). The MR
    sub-asset is tagged pemmdb_sheet='Thermal(MR)' so the orchestrator's UC block skips it
    (a UC asset cannot carry a hard floor: units_on may be zero)."""
    mr_max, mr_min = max(alloc), min(alloc)
    min_energy = round(sum(a * unit_mw * (ms_pct / 100.0) * h
                           for a, h in zip(alloc, _MR_HOURS)), 3)
    if mr_max >= U - 1e-9:               # whole part obligated -> annotate in place
        part.update(must_run=True, pemmdb_sheet="Thermal(MR)",
                    mr_min_operating_point=round((ms_pct / 100.0) * (mr_min / U), 6),
                    mr_min_energy_mwh=min_energy, mr_cell=cell)
        return [part]
    share = mr_max / U
    mr_row = dict(part)
    mr_row.update(asset=part["asset"] + "_MR", capacity_mw=mr_max * unit_mw,
                  n_units=float(int(mr_max)), must_run=True, pemmdb_sheet="Thermal(MR)",
                  mr_min_operating_point=round((ms_pct / 100.0) * (mr_min / mr_max), 6),
                  mr_min_energy_mwh=min_energy, mr_cell=cell,
                  ramp_up_mw_h=(part.get("ramp_up_mw_h") * share
                                if part.get("ramp_up_mw_h") else None),
                  ramp_dn_mw_h=(part.get("ramp_dn_mw_h") * share
                                if part.get("ramp_dn_mw_h") else None))
    part["capacity_mw"] = part["capacity_mw"] - mr_max * unit_mw
    part["n_units"] = float(int(U - mr_max))
    for k in ("ramp_up_mw_h", "ramp_dn_mw_h"):
        if part.get(k):
            part[k] = part[k] * (1 - share)
    return [mr_row, part]


# Host-fuel tags for biofuel asset names: MUST NOT contain the substrings the merit-order /
# benchmark classifiers key on ('coal', 'Lignite', '_Gas_', 'oil', 'Oil', 'OtherNonRES').
_BIO_HOST_TAG = {
    "hard coal": "HC", "lignite": "LG", "gas": "GAS", "light oil": "LOIL",
    "heavy oil": "HOIL", "oil shale": "OSH", "nuclear": "NUC",
}


def extract_other_res(df, node):
    """PEMMDB 'Other RES' sheet (Small Biomass / Geothermal / Marine / Waste): one must-run-like
    producer per node. Capacity = 'Installed capacity excl. clim.dependent bands'; the sheet's
    own hourly TOTAL output series (col C, 8760 h) becomes the availability ceiling via
    build_other_res_profiles. SRMC 0 (renewable: dispatches first, curtails economically -
    matches TYNDP, whose dashboard generation sits 0-7% below the series sum).
    FR15 GUARDRAIL: its header capacity is a stale copy of FR00's total (1,823 MW vs a real
    36 MW per-tech sum) - the only node where header and tech sum disagree - so the tech sum
    wins whenever the two diverge. Nodes with capacity but NO hourly series (some ring nodes,
    e.g. DZ00 2040/50) are SKIPPED and flagged: a profileless must-run would fabricate a flat
    8760 h output."""
    if not getattr(config, "ENABLE_OTHER_RES", False):
        return []
    cap = None
    for r in range(min(12, len(df))):
        lab = df.iloc[r, 0]
        if isinstance(lab, str) and "installed capacity excl" in lab.lower():
            cap = _num(df.iloc[r, 1])
            tech_vals = [_num(df.iloc[r + 1, c]) for c in range(4, min(9, df.shape[1]))]
            tech_sum = sum(v for v in tech_vals if v is not None)
            if cap is None or (tech_sum and abs(cap - tech_sum) > 1.5):
                config.note_approximation(
                    f"Other RES {node}: header capacity {cap} MW inconsistent with per-tech sum "
                    f"{tech_sum:.1f} MW (FR15-style stale header) -> using the tech sum.")
                cap = tech_sum
            break
    if not cap or cap <= 0:
        return []
    series = pd.to_numeric(df.iloc[10:10 + 8760, 2], errors="coerce")
    if series.notna().sum() < 8760:
        config.note_approximation(
            f"Other RES {node}: {cap:.0f} MW capacity but no complete hourly series "
            f"({int(series.notna().sum())} of 8760 values) -> asset SKIPPED (no fabricated profile).")
        return []
    return [dict(node=node, asset=f"{node}_Other_RES", tulipa_type="producer",
                 carrier="electricity", capacity_mw=float(cap), other_res=True,
                 pemmdb_sheet="Other RES")]


def build_other_res_profiles(cap_df, year=None):
    """Availability profiles for the Other_RES producers: clip(hourly TOTAL output / capacity,
    0, 1) from each node's own PEMMDB sheet (the RoR pattern: profile_type='availability',
    profile_name=asset). Returns (assets_profiles df, profiles_rep_periods df)."""
    year = year or config.SELECTED_YEAR
    pem_dir = config.PEMMDB_DIR / str(year)
    profiles, rp = [], []
    sel = cap_df[cap_df.get("other_res") == True] if "other_res" in cap_df.columns else cap_df.iloc[0:0]
    for _, r in sel.iterrows():
        node, asset, cap = r["node"], r["asset"], float(r["capacity_mw"])
        path = pem_dir / f"PEMMDB_{node}_{config.SCENARIO}_{year}.xlsx"
        df = _read(path, "Other RES")
        series = pd.to_numeric(df.iloc[10:10 + 8760, 2], errors="coerce")
        avail = (series / cap).clip(0.0, 1.0)
        if float(series.max()) > cap * 1.001:
            config.note_approximation(
                f"Other RES {node}: hourly output peaks at {series.max():.1f} MW above the "
                f"{cap:.1f} MW capacity (AZ00-style header/series mismatch) -> availability "
                "clipped at 1.0 (small energy loss).")
        profiles.append(dict(asset=asset, profile_type="availability", profile_name=asset))
        rp += [dict(profile_name=asset, rep_period=1, timestep=t, milestone_year=year,
                    value=round(float(v), 6))
               for t, v in enumerate(avail, start=1)]
    return pd.DataFrame(profiles), pd.DataFrame(rp)


def extract_other_non_res(df, node):
    """Other Non-RES dispatchable producers (price-band columns).
    Rows: Price Band label (r7), Installed capacity (r8), PEMMDB type(s) (r10),
    Avg efficiency (r13), Avg CO2 t/MWh_el (r14), Avg Market Offer Price (r12).

    COLUMN SEMANTICS (verified against the sheets): one column per (price band x climate
    scenario). Most nodes use a single WS061-WS090 column per band, but some (DE00, PL00)
    repeat the SAME band once per climate year (WS065/WS071/WS077) with identical capacity/
    eff/CO2 — those repeats are NOT extra bands and must be deduplicated, else the capacity
    is double/triple-counted (was +8.8 GW as phantom `_b2/_b3` assets). Genuine multi-band
    nodes (e.g. ITN1: 5 bands, different techs) have distinct band labels -> kept."""
    rows = []
    # locate label rows by their text in column 1
    def row_with(label):
        for r in range(min(20, len(df))):
            v = df.iloc[r, 1]
            if isinstance(v, str) and label in v.lower():
                return r
        return None
    r_cap = row_with("installed capacity")
    r_type = row_with("pemmdb type")
    r_eff = row_with("efficiency")
    r_co2 = row_with("co2 em")
    r_price = row_with("market offer price")
    if r_cap is None:
        return rows
    # band-label row: the row whose cells read 'Price Band N' (col1 is empty there)
    r_band = None
    for r in range(min(20, len(df))):
        if any(str(df.iloc[r, c]).strip().lower().startswith("price band")
               for c in range(2, min(df.shape[1], 12))):
            r_band = r
            break
    seen_cols = set()   # (band label, PEMMDB type) -> climate-scenario repeats are skipped
    seen = {}
    for c in range(2, df.shape[1]):
        cap = _num(df.iloc[r_cap, c])
        if cap is None or cap <= 0:
            continue
        ptype = df.iloc[r_type, c] if r_type is not None else None
        ptype_s = str(ptype).strip() if isinstance(ptype, str) else f"band{c-1}"
        band = str(df.iloc[r_band, c]).strip() if r_band is not None else f"col{c}"
        if (band, ptype_s) in seen_cols:
            continue                       # same band, next climate-scenario column -> skip
        seen_cols.add((band, ptype_s))
        eff = _num(df.iloc[r_eff, c]) if r_eff is not None else None
        co2 = _num(df.iloc[r_co2, c]) if r_co2 is not None else None
        price = _num(df.iloc[r_price, c]) if r_price is not None else None
        # PEMMDB type like 'OtherNon-RES/Gas/OCGT old 2' -> slug last two parts
        tag = common.slug(ptype_s.split("/")[-1]) if "/" in ptype_s else common.slug(ptype_s)
        # distinct bands can share a PEMMDB type -> keep unique asset keys per band
        seen[tag] = seen.get(tag, 0) + 1
        if seen[tag] > 1:
            tag = f"{tag}_b{seen[tag]}"
        rows.append(dict(node=node, asset=f"{node}_OtherNonRES_{tag}", tulipa_type="producer",
                         carrier="electricity", capacity_mw=cap,
                         efficiency=eff, co2_factor_t_per_mwh=co2, market_offer_price=price,
                         fuel="OtherNonRES", fuel_type=ptype_s, pemmdb_sheet="Other Non-RES"))
    return rows


def extract_battery(df, node):
    """Extract total or utility-scale batteries according to BATTERY_EXTRACTION_MODE."""
    rows = []
    utility_only = config.BATTERY_EXTRACTION_MODE == "utility_scale"
    hdr = _find_header_row(df, ["net maximum capacity", "storage capacity"])
    if hdr is None:
        hdr = 7
    for r in range(hdr + 1, len(df)):
        label = df.iloc[r, 0]
        if not isinstance(label, str):
            continue
        label = label.strip().lower()
        if (label != "battery utility scale" if utility_only else "total" not in label):
            continue
        gen = _num(df.iloc[r, 2]); sto = _num(df.iloc[r, 4]); eff = _num(df.iloc[r, 6])
        if gen is None or gen <= 0:
            continue
        e2p = (sto / gen) if (sto and gen) else 0.0
        rte = float(eff) if (eff and 0 < eff <= 1) else config.BATTERY_DEFAULT_RTE
        flow_eff = rte ** 0.5                         # per-flow charge = discharge = sqrt(round-trip)
        rows.append(dict(node=node, asset=f"{node}_Battery_Storage", tulipa_type="storage",
                         carrier="electricity", capacity_mw=gen, capacity_storage_mwh=sto or 0.0,
                         energy_to_power_ratio=e2p, roundtrip_efficiency=rte,
                         storage_charging_efficiency=flow_eff, storage_discharging_efficiency=flow_eff,
                         is_seasonal=False,
                         pemmdb_sheet="Battery Utility Scale" if utility_only else "Battery"))
        break
    return rows


def extract_electrolyser(df, node):
    """Electrolyser conversions (the three configs).

    PEMMDB electrolyser capacity is provided as electrical input power (MW_e).
    Tulipa conversion asset capacity is interpreted on the produced carrier side, so
    we store MW_h2 = MW_e * efficiency and keep efficiency separately for dispatch.
    Header r7: Type | Net max capacity | units | eff.
    """
    rows = []
    hdr = _find_header_row(df, ["type", "net maximum capacity", "average efficiency"])
    if hdr is None:
        hdr = 7
    CONFIG_TAG = {
        "e-market z1": "Z1", "e-market z2": "Z2",
        "shared res": "SharedRES", "dedicated r": "DedicatedRES",
    }
    for r in range(hdr + 1, len(df)):
        label = df.iloc[r, 0]
        if not isinstance(label, str) or "electrolyser" not in label.lower():
            continue
        cap_mw_e = _num(df.iloc[r, 2]); eff = _num(df.iloc[r, 4])
        if cap_mw_e is None or cap_mw_e <= 0:
            continue
        eff_for_cap = float(eff) if (eff is not None and 0 < eff <= 1) else 1.0
        if eff is None or not (0 < eff <= 1):
            config.note_approximation(
                f"{node}: electrolyser row '{label}' has missing/invalid efficiency ({eff}); "
                "assuming 1.0 for MW_e->MW_h2 capacity conversion."
            )
        cap_mw_h2 = cap_mw_e * eff_for_cap
        low = label.lower()
        tag = next((v for k, v in CONFIG_TAG.items() if k in low), common.slug(label))
        # e-market is the grid-connected electrolyser; mirror 2024 name for that one
        name = f"{node}_Electrolyser" if tag in ("Z2", "Z1") else f"{node}_Electrolyser_{tag}"
        if tag == "Z1":
            name = f"{node}_Electrolyser_Z1"
        rows.append(dict(node=node, asset=name, tulipa_type="conversion",
                         carrier="hydrogen", capacity_mw=cap_mw_h2, capacity_mw_e=cap_mw_e,
                         efficiency=eff,
                         config=tag, pemmdb_sheet="Electrolyser"))
    config.note_assumption(
        "Electrolyser capacity conversion: PEMMDB Net maximum capacity (MW_e) is converted to "
        "Tulipa asset capacity in MW_h2 via row efficiency (capacity_mw = MW_e * efficiency)."
    )
    return rows


def _apply_electrolyser_collapse_policy(df):
    is_electrolyser = (df["pemmdb_sheet"].astype(str).str.startswith("Electrolyser")
                       if "pemmdb_sheet" in df.columns else pd.Series(False, index=df.index))
    electrolyser_rows = df[is_electrolyser]
    if electrolyser_rows.empty:
        return df

    if getattr(config, "CORRECTIONS", "baseline") != "baseline":
        message = (
            f"CORRECTIONS={config.CORRECTIONS!r}: keeping {len(electrolyser_rows)} "
            "electrolyser configurations separate for correction-specific routing."
        )
        print(f"  [capacity] WARNING: {message}")
        config.note_assumption(message)
        return df

    collapsed = []
    for node, rows in electrolyser_rows.groupby("node", sort=False):
        capacity_mw_e = pd.to_numeric(rows["capacity_mw_e"], errors="coerce").fillna(0.0).sum()
        capacity_mw_h2 = pd.to_numeric(rows["capacity_mw"], errors="coerce").fillna(0.0).sum()
        efficiency = float(capacity_mw_h2 / capacity_mw_e) if capacity_mw_e > 0 else 1.0
        collapsed.append(dict(
            node=node,
            asset=f"{node}_Electrolyser",
            tulipa_type="conversion",
            carrier="hydrogen",
            capacity_mw=float(capacity_mw_h2),
            capacity_mw_e=float(capacity_mw_e),
            efficiency=efficiency,
            config="Collapsed",
            pemmdb_sheet="Electrolyser",
        ))

    message = (
        f"CORRECTIONS='baseline': collapsed {len(electrolyser_rows)} electrolyser "
        f"configurations into {len(collapsed)} node-level assets; capacity is summed on "
        "MW-H2/MW-e bases and aggregate efficiency is total MW-H2 / total MW-e."
    )
    print(f"  [capacity] WARNING: {message}")
    config.note_assumption(message)
    return pd.concat([df[~is_electrolyser], pd.DataFrame(collapsed)], ignore_index=True)


def _installed_gw_rows(df, node, want, asset_tech, sheet):
    """Generic: scan a Wind/Solar sheet for 'Installed capacities <want> Total' (GW) rows."""
    rows = []
    for r in range(5, len(df)):
        label = df.iloc[r, 0]
        if not isinstance(label, str):
            continue
        low = label.lower()
        if "installed capacities" in low and want in low and "total" in low:
            gw = _num(df.iloc[r, 1])
            if gw and gw > 0:
                rows.append(dict(node=node, asset=f"{node}_{asset_tech}", tulipa_type="producer",
                                 carrier="electricity", capacity_mw=gw * 1000.0,
                                 vre=True, pemmdb_sheet=sheet))
    return rows


def extract_wind(df, node):
    rows = []
    rows += _installed_gw_rows(df, node, "onshore wind", "Wind_Onshore", "Wind")
    rows += _installed_gw_rows(df, node, "offshore wind", "Wind_Offshore", "Wind")
    return rows


def extract_solar(df, node):
    rows = []
    # Photovoltaic total (utility) and Rooftop, both GW
    for r in range(5, len(df)):
        label = df.iloc[r, 0]
        if not isinstance(label, str):
            continue
        low = label.lower()
        gw = _num(df.iloc[r, 1])
        if gw is None or gw <= 0:
            continue
        if low.startswith("installed capacities photovoltaic e-market"):
            # DOUBLE-COUNT FIX: "Photovoltaic (GW)" is the TOTAL PV = e-market + rooftop + dedicated
            # + shared-RES. The grid-connected utility PV is the **e-market** line; rooftop is added
            # separately below. Using the TOTAL here (as before) double-counted the rooftop GW (e.g.
            # NL 87=25+62, DE 400=182+217). Dedicated/shared-RES PV feeds H2 electrolysers, not the
            # electricity market, so it is correctly excluded from the e-market node.
            # Utility-scale PV still requires a PECD utility profile (else it'd be a phantom, G1).
            util_profile = config.PECD_DIR / str(config.SELECTED_YEAR) / f"Solar PV Utility {node}.csv"
            if util_profile.exists():
                rows.append(dict(node=node, asset=f"{node}_Solar_Photovoltaic", tulipa_type="producer",
                                 carrier="electricity", capacity_mw=gw * 1000.0, vre=True, pemmdb_sheet="Solar"))
            elif gw > 0:
                config.note_approximation(
                    f"{node}: no 'Solar PV Utility {node}.csv' PECD profile -> Solar_Photovoltaic "
                    f"(e-market utility) asset NOT created ({gw*1000:.0f} MW); prevents a profile-less "
                    "always-on phantom (G1). Rooftop PV is still modelled separately.")
        elif low.startswith("installed capacities rooftop"):
            rows.append(dict(node=node, asset=f"{node}_Solar_Rooftop", tulipa_type="producer",
                             carrier="electricity", capacity_mw=gw * 1000.0, vre=True, pemmdb_sheet="Solar"))
    return rows


def extract_hydro(df, node):
    """Hydro -> Tulipa constructs (verified labels):
      Run-of-River          -> producer + availability profile (HRR inflow)
      Reservoir             -> storage + inflows (HRI)
      Pump Storage open loop-> storage + inflows (HOL)
      Pure Pump (closed)    -> storage, no inflows
    The 'hydro' tag + 'inflow_code' drive the profile build in hydro_pipeline.

    NOTE on is_seasonal: hardcoded False for ALL reservoirs/pumps, matching the
    working Tulipa reference (which sets False on every reservoir/pump, incl. NO/SE).
    Reason: this build runs ONE 8760-hour representative period (full chronology), so
    the normal storage balance already tracks the reservoir level across the whole
    year -- the inter-period 'seasonal' machinery isn't needed and isn't used.
    REVISIT IF: the temporal setup moves to clustered representative periods (e.g. the
    3-weather-year setup). Then the big reservoirs WOULD need is_seasonal=True to carry
    water across periods, and this should become conditional on the temporal mode.
    """
    rows = []
    def val_for(prefix):
        for r in range(5, len(df)):
            label = df.iloc[r, 0]
            if isinstance(label, str) and label.lower().startswith(prefix):
                return _num(df.iloc[r, 1])
        return None

    ror = val_for("run of river - total turb")
    if ror and ror > 0:
        rows.append(dict(node=node, asset=f"{node}_Hydro_Run_of_River", tulipa_type="producer",
                         carrier="electricity", capacity_mw=ror, vre=False,
                         hydro="ror", inflow_code="HRR", pemmdb_sheet="Hydro"))

    res_turb = val_for("reservoir - total turb"); res_cap = val_for("reservoir - total reservoir")
    if res_turb and res_turb > 0:
        # conventional reservoir: generation-only (inflow-fed, NOT grid-charged) -> discharge eff 1.0,
        # no charge flow (dropped in connectivity). Matches the working reference.
        rows.append(dict(node=node, asset=f"{node}_Hydro_Reservoir", tulipa_type="storage",
                         carrier="electricity", capacity_mw=res_turb,
                         capacity_storage_mwh=(res_cap or 0.0) * 1000.0,
                         energy_to_power_ratio=((res_cap or 0.0) * 1000.0 / res_turb) if res_turb else 0.0,
                         storage_charging_efficiency=1.0, storage_discharging_efficiency=1.0,
                         is_seasonal=False, hydro="reservoir", inflow_code="HRI", pemmdb_sheet="Hydro"))

    # Pondage: run-of-river with a small (hours-scale) natural buffer -> inflow-fed, generation-only
    # storage like the reservoir, with the DAILY HPI inflow file. ~5 GW across AT/LV/SI/HR/PT/BA/SK/GR
    # in the ring perimeter (was skipped in the North Sea scope, which has none).
    pd_turb = val_for("pondage - total turb")
    pd_res = val_for("pondage - total reservoir")
    if pd_turb and pd_turb > 0:
        rows.append(dict(node=node, asset=f"{node}_Hydro_Pondage", tulipa_type="storage",
                         carrier="electricity", capacity_mw=pd_turb,
                         capacity_storage_mwh=(pd_res or 0.0) * 1000.0,
                         energy_to_power_ratio=((pd_res or 0.0) * 1000.0 / pd_turb) if pd_turb else 0.0,
                         storage_charging_efficiency=1.0, storage_discharging_efficiency=1.0,
                         is_seasonal=False, hydro="pondage", inflow_code="HPI", pemmdb_sheet="Hydro"))

    po_turb = val_for("pump storage (open loop, with natural inflows) - total turb")
    po_res = val_for("pump storage (open loop, with natural inflows) - total reservoir")
    if po_turb and po_turb > 0:
        e2p = ((po_res or 0.0) * 1000.0 / po_turb) if po_turb else 0.0
        rows.append(dict(node=node, asset=f"{node}_Hydro_Pump_Storage_Open", tulipa_type="storage",
                         carrier="electricity", capacity_mw=po_turb,
                         capacity_storage_mwh=(po_res or 0.0) * 1000.0, energy_to_power_ratio=e2p,
                         storage_charging_efficiency=config.PHS_FLOW_EFFICIENCY,
                         storage_discharging_efficiency=config.PHS_FLOW_EFFICIENCY,
                         is_seasonal=False, hydro="pump_open", inflow_code="HOL", pemmdb_sheet="Hydro"))

    pp_turb = val_for("pure pump storage (closed loop, no natural inflows) - total turb")
    pp_res = val_for("pure pump storage (closed loop, no natural inflows) - total reservoir")
    if pp_turb and pp_turb > 0:
        e2p = ((pp_res or 0.0) * 1000.0 / pp_turb) if pp_turb else 0.0
        rows.append(dict(node=node, asset=f"{node}_Hydro_Pump_Storage_Closed", tulipa_type="storage",
                         carrier="electricity", capacity_mw=pp_turb,
                         capacity_storage_mwh=(pp_res or 0.0) * 1000.0, energy_to_power_ratio=e2p,
                         storage_charging_efficiency=config.PHS_FLOW_EFFICIENCY,
                         storage_discharging_efficiency=config.PHS_FLOW_EFFICIENCY,
                         is_seasonal=False, hydro="pump_closed", inflow_code=None, pemmdb_sheet="Hydro"))
    return rows


def extract_dsr(df, node):
    """DSR -> single priced producer (gap approximation). Bands collapsed to one.
    Rows: Capacity (r8), Price (r11) across price-band columns."""
    rows = []
    def row_with(label):
        for r in range(min(14, len(df))):
            v = df.iloc[r, 1]
            if isinstance(v, str) and label in v.lower():
                return r
        return None
    r_cap = row_with("capacity"); r_price = row_with("price")
    if r_cap is None:
        return rows
    caps, prices = [], []
    for c in range(2, df.shape[1]):
        cap = _num(df.iloc[r_cap, c])
        pr = _num(df.iloc[r_price, c]) if r_price is not None else None
        if cap and cap > 0:
            caps.append(cap); prices.append(pr if pr is not None else 0.0)
    if not caps:
        return rows
    total_cap = sum(caps)
    # single activation price = capacity-weighted average (collapse bands)
    wprice = sum(c * p for c, p in zip(caps, prices)) / total_cap
    config.note_approximation(
        "DSR collapsed to a single priced producer (capacity-weighted activation price); "
        "load-shedding not shifting (Register gap default).")
    rows.append(dict(node=node, asset=f"{node}_Demand_Side_Response", tulipa_type="producer",
                     carrier="electricity", capacity_mw=total_cap,
                     activation_price=wprice, is_dsr=True, pemmdb_sheet="DSR"))
    return rows


# DK offshore wind HUBS -> radially folded onto the nearest onshore DK zone.
# Host mapping derived from ReferenceGrid_Electricity (which onshore zone each hub links to):
#   DKW1 (North Sea): DKKA, DKN1-9, DKNS    DKE1 (Baltic/East): DKHE, DKK2, DKKF, DKB2 (via Bornholm)
DK_HUB_HOST = {
    "DKKA": "DKW1", "DKN1": "DKW1", "DKN2": "DKW1", "DKN3": "DKW1", "DKN4": "DKW1",
    "DKN5": "DKW1", "DKN6": "DKW1", "DKN7": "DKW1", "DKN8": "DKW1", "DKN9": "DKW1",
    "DKNS": "DKW1", "DKHE": "DKE1", "DKK2": "DKE1", "DKKF": "DKE1", "DKB2": "DKE1",
}
# countries with a single in-scope onshore node (their hubs fold there). DK is split -> DK_HUB_HOST.
SINGLE_ONSHORE = {"NL": "NL00", "BE": "BE00", "DE": "DE00", "UK": "UK00"}


def _offshore_grid_hosts(year):
    """Data-driven hub -> host: for each offshore hub, the SAME-country in-scope onshore node it
    cables to in the ReferenceGrid. Generalises the DK/NL/BE/DE single-zone maps to ANY multi-zone
    country (e.g. NO: NONC->NOM1, NOND->NON1, NOSF/NOWF->NOS2, NOWB->NOS3; LT: LTH1->LT00) without
    a hardcoded list. Returns {hub_code: onshore_node}."""
    import re
    try:
        rg = pd.read_excel(config.LINE_DIR / "ReferenceGrid_Electricity.xlsx", sheet_name=f"Year_{year}")
    except Exception:
        return {}
    rg.columns = [str(c).strip() for c in rg.columns]
    onshore = set(config.ONSHORE_NODES)
    out = {}
    for _, r in rg.iterrows():
        b = str(r.get("Border", ""))
        if "-" not in b:
            continue
        a, _, c = b.partition("-")
        a = a.strip(); c = c.strip()
        a_hub, c_hub = a.endswith("_OFF"), c.endswith("_OFF")
        a0, c0 = a.replace("_OFF", ""), c.replace("_OFF", "")
        # hub on one side, a same-country onshore zone on the other
        if a_hub and not c_hub and c0 in onshore and a0[:2] == c0[:2]:
            out.setdefault(a0, c0)
        if c_hub and not a_hub and a0 in onshore and c0[:2] == a0[:2]:
            out.setdefault(c0, a0)
    return out


def _hub_host_map(year=None):
    """Discover every in-scope offshore hub (PEMMDB *_OFF file) -> its host onshore zone.
    Resolution order: explicit DK split (DK_HUB_HOST) -> single-zone country map (SINGLE_ONSHORE)
    -> data-driven same-country grid connection (_offshore_grid_hosts, covers multi-zone NO etc.).
    Used by both radial folding and the hub-cable / hub-node logic."""
    import glob, os, re
    year = year or config.SELECTED_YEAR
    pem = config.PEMMDB_DIR / str(year)
    hosts = {h: v for h, v in DK_HUB_HOST.items() if v in config.ONSHORE_NODES}
    grid_hosts = _offshore_grid_hosts(year)
    for f in glob.glob(str(pem / f"PEMMDB_*_OFF_{config.SCENARIO}_{year}.xlsx")):
        code = re.search(r'PEMMDB_(\w+?)_OFF', os.path.basename(f)).group(1)
        if code in hosts or code[:2] not in config.COUNTRY_PREFIXES:
            continue
        host = SINGLE_ONSHORE.get(code[:2]) or grid_hosts.get(code)
        if host and host in config.ONSHORE_NODES:
            hosts[code] = host
    return hosts


def _hubs_node_qualified(year, hosts):
    """Hubs that have >=1 non-zero cable to an IN-SCOPE node (an onshore zone or another hub).
    A hub whose only links leave the perimeter (e.g. DKB2 -> Bornholm DKBH) can't be a useful
    node -> it should be folded instead, otherwise its bus is stranded (G6)."""
    import re
    year = year or config.SELECTED_YEAR
    try:
        rg = pd.read_excel(config.LINE_DIR / "ReferenceGrid_Electricity.xlsx", sheet_name=f"Year_{year}")
    except Exception:
        return set()
    rg.columns = [str(c).strip() for c in rg.columns]
    d1 = next((c for c in rg.columns if "summary direction 1" in c.lower()), None)
    d2 = next((c for c in rg.columns if "summary direction 2" in c.lower()), None)
    inscope = set(config.ONSHORE_NODES) | set(hosts.keys())
    qual = set()
    for _, r in rg.iterrows():
        cap = max(float(pd.to_numeric(r.get(d1), errors="coerce") or 0.0),
                  float(pd.to_numeric(r.get(d2), errors="coerce") or 0.0))
        if cap <= 0:
            continue
        toks = [t for t in re.split(r'[-_>< ]+', str(r.get("Border", ""))) if t and t != "OFF"]
        if len(toks) < 2:
            continue
        a, b = toks[0], toks[1]
        if a in hosts and b in inscope and a != b:
            qual.add(a)
        if b in hosts and a in inscope and a != b:
            qual.add(b)
    return qual


def _hub_offshore_gw(path):
    """Read 'Installed capacities Offshore wind Total (GW)' from a hub PEMMDB file."""
    try:
        df = _read(path, "Wind")
    except Exception:
        return None
    for r in range(5, len(df)):
        lab = df.iloc[r, 0]
        if isinstance(lab, str) and "installed capacities" in lab.lower() \
           and "offshore wind" in lab.lower() and "total" in lab.lower():
            return _num(df.iloc[r, 1])
    return None


def extract_offshore_hubs(year=None):
    """Offshore wind hubs (PEMMDB *_OFF) for ALL in-scope countries.

    OFFSHORE_HUB_MODE == 'radial': fold each hub's wind onto its host onshore zone as a separate
      Wind_Offshore producer that keeps its OWN hub PECD profile (via pecd_node). Hub cables are
      added to the host's interconnectors in crossborder_pipeline.hub_cable_additions.
    OFFSHORE_HUB_MODE == 'hub': emit the hub's wind producer AT the hub node (node=hub bus) + a
      flag so the orchestrator builds the zero-demand bus; cables come from crossborder.to_flows.
    """
    year = year or config.SELECTED_YEAR
    pem_dir = config.PEMMDB_DIR / str(year)
    mode = getattr(config, "OFFSHORE_HUB_MODE", "radial")
    hosts = _hub_host_map(year)
    cabled = _hubs_node_qualified(year, hosts) if mode == "hub" else set()
    rows = []
    n_node = n_fold = 0
    for hub, host in hosts.items():
        if host not in config.ONSHORE_NODES:
            continue
        path = pem_dir / f"PEMMDB_{hub}_OFF_{config.SCENARIO}_{year}.xlsx"
        if not path.exists():
            continue
        gw = _hub_offshore_gw(path)
        if not (gw and gw > 0):
            continue
        if mode == "hub" and hub in cabled:
            # producer sits at the hub bus; the bus node is created by the orchestrator
            rows.append(dict(node=hub, asset=f"{hub}_Wind_Offshore", tulipa_type="producer",
                             carrier="electricity", capacity_mw=gw * 1000.0, vre=True,
                             pecd_node=f"{hub}_OFF", hub_node=True, pemmdb_sheet="Wind(hub)"))
            n_node += 1
        else:  # radial fold (always in radial mode; also hub-mode hubs with NO cable -> fold)
            rows.append(dict(node=host, asset=f"{host}_Wind_Offshore_{hub}", tulipa_type="producer",
                             carrier="electricity", capacity_mw=gw * 1000.0, vre=True,
                             pecd_node=f"{hub}_OFF", pemmdb_sheet="Wind(hub)"))
            n_fold += 1
    if rows:
        tot = sum(r["capacity_mw"] for r in rows) / 1000.0
        if mode == "hub":
            config.note_assumption(
                f"Offshore hubs ({tot:.1f} GW): {n_node} modelled as own bus nodes (real cables), "
                f"{n_fold} cable-less hubs folded onto host zones (would otherwise strand).")
        else:
            config.note_approximation(
                f"Offshore wind hubs radially folded onto host onshore zones ({len(rows)} hubs, {tot:.1f} GW): "
                "each a Wind_Offshore producer at its host with its own hub PECD profile; hub external "
                "cables added to host interconnectors; hubs' own internal cable limits NOT enforced (radial approx).")
    return rows


def extract_offshore_electrolysers(year=None):
    """Extract offshore electrolyser rows from PEMMDB *_OFF files and fold to host onshore zones."""
    year = year or config.SELECTED_YEAR
    pem_dir = config.PEMMDB_DIR / str(year)
    hosts = _hub_host_map(year)
    rows = []
    for hub, host in hosts.items():
        if host not in config.ONSHORE_NODES:
            continue
        path = pem_dir / f"PEMMDB_{hub}_OFF_{config.SCENARIO}_{year}.xlsx"
        if not path.exists():
            continue
        try:
            xl = pd.ExcelFile(path)
        except Exception:
            continue
        if "Electrolyser" not in xl.sheet_names:
            continue
        hub_rows = extract_electrolyser(_read(path, "Electrolyser"), hub)
        for rr in hub_rows:
            rr2 = dict(rr)
            rr2["node"] = host
            rr2["asset"] = rr2["asset"].replace(f"{hub}_Electrolyser", f"{host}_Electrolyser_{hub}")
            rr2["pemmdb_sheet"] = "Electrolyser(hub)"
            rows.append(rr2)
    if rows:
        mw_e = sum(float(r.get("capacity_mw_e") or 0.0) for r in rows)
        config.note_assumption(
            f"Offshore electrolyser capacities included from PEMMDB *_OFF files: "
            f"{len(rows)} assets, {mw_e:.2f} MW_e, folded to host onshore zones."
        )
    return rows


# ---------------------------------------------------------------- node driver
SHEET_EXTRACTORS = [
    ("Thermal", extract_thermal),
    ("Other Non-RES", extract_other_non_res),
    ("Battery", extract_battery),
    ("Electrolyser", extract_electrolyser),
    ("Wind", extract_wind),
    ("Solar", extract_solar),
    ("Hydro", extract_hydro),
    ("Other RES", extract_other_res),   # gated inside by config.ENABLE_OTHER_RES
]


def extract_node(path, node, year=None):
    rows = []
    xl = pd.ExcelFile(path)
    for sheet, fn in SHEET_EXTRACTORS:
        if sheet in xl.sheet_names:
            try:
                if sheet == "Thermal":
                    rows += fn(_read(path, sheet), node, year=year)
                else:
                    rows += fn(_read(path, sheet), node)
            except Exception as e:
                print(f"  [capacity] {node}/{sheet} extract error: {e}")
    if config.ENABLE_DSR and "DSR" in xl.sheet_names:
        try:
            rows += extract_dsr(_read(path, "DSR"), node)
        except Exception as e:
            print(f"  [capacity] {node}/DSR extract error: {e}")
    return rows


def collect_capacities(nodes=None, year=None) -> pd.DataFrame:
    """Walk the in-scope PEMMDB node files and return a long capacity table (the seam)."""
    nodes = nodes or config.ONSHORE_NODES
    year = year or config.SELECTED_YEAR
    pem_dir = config.PEMMDB_DIR / str(year)
    all_rows = []
    for node in nodes:
        path = pem_dir / f"PEMMDB_{node}_{config.SCENARIO}_{year}.xlsx"
        if not path.exists():
            print(f"  [capacity] MISSING {path.name} — skipping {node}")
            continue
        all_rows += extract_node(path, node, year=year)
    all_rows += extract_offshore_electrolysers(year)
    all_rows += extract_offshore_hubs(year)        # DK offshore hubs folded radially onto DKE1/DKW1
    df = pd.DataFrame(all_rows)
    df = _apply_electrolyser_collapse_policy(df)
    if getattr(config, "ENABLE_MUST_RUN", False) and "CAPPED" in getattr(config, "MUSTRUN_VERDICTS", ()):
        df = _cap_mustrun_floors(df, year=year)
    config.note_assumption(
        "Capacities read from per-node PEMMDB_2.X workbooks (2026); offshore wind folded "
        "radially via the onshore node 'Offshore wind Total' (Register radial default).")
    if getattr(config, "ENABLE_OTHER_RES", False) and "other_res" in df.columns:
        ores = df[df.other_res == True]
        config.note_assumption(
            f"Other RES ingested (PEMMDB 'Other RES' sheet: small biomass/geothermal/marine/"
            f"waste): {len(ores)} nodes, {ores.capacity_mw.sum()/1000:.1f} GW, SRMC 0, "
            "availability = the sheet's own hourly output series (must-run-like; curtailable).")
    if getattr(config, "ENABLE_BIOFUEL_SPLIT", False) and "fuel" in df.columns:
        bio = df[df.fuel == "Biofuel"]
        if len(bio):
            config.note_assumption(
                f"Biofuel-converted thermal units split from their host fuel rows (PEMMDB "
                f"'Number of biofuel units', capacity prorated by UNIT share): {len(bio)} assets, "
                f"{bio.capacity_mw.sum()/1000:.2f} GW; EF=0 (biogenic), host efficiency/VoM; "
                "co-firing rows (<100% usage) get blended fuel price + prorated host CO2.")
    return df


if __name__ == "__main__":
    df = collect_capacities()
    print(df.groupby("tulipa_type")["asset"].count())
    print(df[["node", "asset", "tulipa_type", "capacity_mw"]].to_string())
