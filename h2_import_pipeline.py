"""Extra-EU hydrogen imports — TYNDP two-band representation (additive module).

Replaces the generic flat-price H2 load-shed backstop with the REAL import corridors from
Hydrogen/H2 IMPORTS GENERATORS PROPERTIES.xlsx (+ hourly caps in H2 IMPORT PROFILES.xlsx):

  * LOW band  = long-term contracts (take-or-pay): offer price 0 EUR/MWh (sunk cost -> zero
                short-run marginal cost, dispatches with priority like VRE), capacity = the
                contracted delivery rate (ammonia terminal MW, or an hourly pipeline profile).
  * HIGH band = flexible/spot volumes: offer price = the corridor's marginal supply cost
                (pipelines 73.7-164.4, ammonia terminals 196.4 EUR/MWh in 2040), same
                capacity envelope.

Corridors (2040): pipelines MA->ESh2, TN/DZ->ITh2, UA->SKh2E, NO->NLh2; ammonia terminals in
BE/DE/NL/IT/PL/GR/FRx2. Each band is its OWN producer on the corridor's H2 node, so the
LTC-vs-spot split stays auditable. Feasibility remains guaranteed by the universal ENS at VoLL;
the old 71.9 EUR/MWh backstop is disabled when this module is on (it would underprice the bands).

No hardcoded numbers: capacities, prices, and hourly profiles all come from the two files.
Node resolution: exact H2-node match -> strip 'IB_' prefix -> country-backbone {cc}h2 fallback
(flagged); unresolvable corridors are skipped + flagged, never guessed.
"""
from __future__ import annotations
import pandas as pd
import config, common

HOURS = 8760


def build(year, h2_nodes):
    """Return (supply_rows_df, assets_profiles_df, profiles_rep_periods_df, ctx)."""
    year = year or config.SELECTED_YEAR
    # scenario-routed (config selector): NT -> Hydrogen/, HEV/LEV -> the variant's Hydrogen/ files
    props_p = getattr(config, "H2_IMPORTS_PROPS",
                      config.HYDROGEN_DIR / "H2 IMPORTS GENERATORS PROPERTIES.xlsx")
    prof_p = getattr(config, "H2_IMPORTS_PROFILES",
                     config.HYDROGEN_DIR / "H2 IMPORT PROFILES.xlsx")
    for p in (props_p, prof_p):
        if not p.exists():
            raise ValueError(f"H2 imports: required input missing: {p} — STOP.")
    props = pd.read_excel(props_p, sheet_name=0, header=0)
    props.columns = [str(c).strip() for c in props.columns]
    profs = pd.read_excel(prof_p, sheet_name=0, header=0)

    h2_set = set(h2_nodes)

    def resolve(node):
        """Corridor H2 node -> model H2 node (exact -> strip IB_ -> country backbone)."""
        n = str(node).strip()
        if n in h2_set:
            return n, "exact"
        if n.startswith("IB_") and n[3:] in h2_set:
            return n[3:], "IB_-stripped"
        cc = n.replace("IB_", "")[:2]
        fb = next((x for x in h2_set if x.lower() == f"{cc.lower()}h2"), None)
        if fb:
            return fb, f"country-fallback({n}->{fb})"
        return None, None

    rows, AP, RP = [], [], []
    ctx = dict(corridors=[], skipped=[], remapped=[])
    py = props[props["YEAR"] == year]
    for _, r in py.iterrows():
        corridor = str(r["CORRIDOR"]).strip()          # e.g. TN-ITh2-LOW / Ammonia_NL-NLh2-HIGH
        band = corridor.rsplit("-", 1)[-1].upper()
        if band not in ("LOW", "HIGH"):
            ctx["skipped"].append(f"{corridor}: unrecognised band suffix")
            continue
        target, how = resolve(r["NODE TO"])
        if target is None:
            ctx["skipped"].append(f"{corridor}: node '{r['NODE TO']}' unresolvable — skipped")
            continue
        if not common.in_scope(target):
            ctx["skipped"].append(f"{corridor}: {target} out of perimeter")
            continue
        if how != "exact":
            ctx["remapped"].append(f"{corridor}: {r['NODE TO']} -> {target} ({how})")
        price = float(pd.to_numeric(r["OFFER PRICE [€/MWh]"], errors="coerce") or 0.0)
        origin = str(r["NODE FROM"]).strip()
        asset = f"{target}_H2_Import_{common.slug(origin)}_{band}"

        cap_raw = r["MAX CAPACITY [MW]"]
        series = None
        if str(cap_raw).strip().upper().startswith("TIME-SERIES"):
            col = f"{corridor}-{year}"
            if col not in profs.columns:
                ctx["skipped"].append(f"{corridor}: profile column '{col}' missing — skipped")
                continue
            series = pd.to_numeric(profs[col], errors="coerce").fillna(0.0).iloc[:HOURS].reset_index(drop=True)
            cap = float(series.max())
        else:
            cap = float(pd.to_numeric(cap_raw, errors="coerce") or 0.0)
        if cap <= 0:
            continue                                    # zero-capacity corridor-year (e.g. NO 2030)

        rows.append(dict(node=target, asset=asset, tulipa_type="producer", carrier="hydrogen",
                         capacity_mw=cap, activation_price=price, is_h2_import=True,
                         h2_import_band=band, pemmdb_sheet="H2 IMPORTS"))
        if series is not None:
            AP.append(dict(asset=asset, profile_type="availability", profile_name=asset))
            norm = (series / cap).clip(0.0, 1.0)
            for t, v in enumerate(norm.iloc[:HOURS], start=1):
                RP.append(dict(profile_name=asset, rep_period=1, timestep=t, milestone_year=year,
                               value=round(float(v), 6)))
        ctx["corridors"].append(dict(asset=asset, band=band, cap_mw=cap, price=price,
                                     annual_cap_twh=(float(series.sum()) / 1e6 if series is not None
                                                     else cap * HOURS / 1e6)))

    low = [c for c in ctx["corridors"] if c["band"] == "LOW"]
    high = [c for c in ctx["corridors"] if c["band"] == "HIGH"]
    config.note_assumption(
        f"Extra-EU H2 imports (TYNDP two-band, H2 IMPORTS GENERATORS PROPERTIES/PROFILES): "
        f"{len(low)} LTC corridors at 0 EUR/MWh (annual deliverable {sum(c['annual_cap_twh'] for c in low):.1f} "
        f"TWh: take-or-pay -> zero short-run marginal cost) + {len(high)} flexible corridors at "
        f"{min((c['price'] for c in high), default=0):.1f}-{max((c['price'] for c in high), default=0):.1f} "
        "EUR/MWh. Pipeline corridors carry hourly capacity profiles; ammonia terminals flat MW. "
        "Feasibility backstop = universal ENS at VoLL (the flat 71.9 EUR/MWh H2 backstop is OFF "
        "with this module - it would underprice the marginal bands).")
    for m in ctx["remapped"]:
        config.note_approximation(f"H2 imports: corridor node remapped — {m}")
    for s in ctx["skipped"]:
        config.note_approximation(f"H2 imports: {s}")
    return (pd.DataFrame(rows), pd.DataFrame(AP), pd.DataFrame(RP), ctx)


if __name__ == "__main__":
    nodes = ["ATh2","BEh2","BGh2","CHh2","CYh2","CZh2","DEh2","DEh2Z1","DKh2","EEh2","ESh2","FIh2",
             "FIh2N","FIh2S","FRh2","FRh2N","FRh2S","FRh2SW","FRh2Va","GRh2","HRh2","HUh2","IEh2",
             "ITh2","LTh2","LTh2Z1","LUh2","LVh2","MTh2","NLh2","PLh2","PTh2","PTh2Z1","ROh2",
             "SEh2","SIh2","SKh2E","SKh2W","UKh2"]
    df, ap, rp, cx = build(config.SELECTED_YEAR, nodes)
    print(f"import producers: {len(df)} | profiles: {len(ap)} ({len(rp)} rows)")
    for c in sorted(cx["corridors"], key=lambda x: (x["band"], -x["cap_mw"])):
        print(f"  {c['asset']:42} {c['band']:4} cap={c['cap_mw']:8.0f} MW  price={c['price']:6.1f}  "
              f"<= {c['annual_cap_twh']:6.2f} TWh/yr")
    print("remapped:", cx["remapped"])
    print("skipped:", cx["skipped"])
    lo=sum(c['annual_cap_twh'] for c in cx['corridors'] if c['band']=='LOW')
    print(f"LOW-band total deliverable: {lo:.1f} TWh (benchmark ~196.9)")
