"""Cross-border transport flows (TYNDP 2026).

2024 read a PLEXOS 'Crossborder exchanges' sheet (Min/Max rows). 2026 ships
Line-data/ReferenceGrid_Electricity.xlsx and ReferenceGrid_Hydrogen.xlsx with one
sheet per horizon (Year_2040): columns Border | Summary Direction 1 | Summary Direction 2
(NTC in MW per direction). H2 grid is ENTSOG-2024-vintage (Register: document provenance).

The NTC->transport-flow transform is reused from 2024 (post-seam): capacity=1 per unit,
initial units = NTC; is_transport=true; cross-border H2 attaches to Zone-2 nodes only.
"""
from __future__ import annotations
import pandas as pd
import config, common


def _read_reference_grid(path, year):
    sheet = f"Year_{year}"
    df = pd.read_excel(path, sheet_name=sheet, header=0)
    # normalise expected columns
    cols = {c.strip().lower(): c for c in df.columns if isinstance(c, str)}
    border_c = cols.get("border")
    d1 = next((cols[k] for k in cols if "summary direction 1" in k), None)
    d2 = next((cols[k] for k in cols if "summary direction 2" in k), None)
    if border_c is None or d1 is None or d2 is None:
        raise ValueError(f"{path.name}: expected Border / Summary Direction 1 / 2 columns")
    out = df[[border_c, d1, d2]].copy()
    out.columns = ["border", "dir1", "dir2"]
    return out


def _split_border(b):
    if not isinstance(b, str) or "-" not in b:
        return None
    a, _, c = b.partition("-")
    return a.strip(), c.strip()


def build_crossborder(year=None, carrier="electricity"):
    """Return long flows: from_node, to_node, fwd_mw, rev_mw (in-scope only)."""
    year = year or config.SELECTED_YEAR
    if carrier == "electricity":
        path = config.LINE_DIR / "ReferenceGrid_Electricity.xlsx"
        # virtual market buses (review X1, config.virtual_market_nodes(); e.g. PL00E/PL00I) are in scope:
        # their borders carry the host zone's NTCs
        virtual = config.virtual_market_nodes()
        scope_nodes = set(config.ONSHORE_NODES) | set(virtual)
    else:
        virtual = {}
        path = config.LINE_DIR / "ReferenceGrid_Hydrogen.xlsx"
        scope_nodes = None  # H2 nodes filtered by country prefix
        config.note_assumption(
            "H2 grid uses ENTSOG TYNDP-2024 vintage collection (ReferenceGrid_Hydrogen); "
            "electricity grid is 2026 vintage -> different provenance.")
    rg = _read_reference_grid(path, year)
    rows = []
    for _, r in rg.iterrows():
        pair = _split_border(r["border"])
        if pair is None:
            continue
        a, b = pair
        if scope_nodes is not None:
            if a not in scope_nodes or b not in scope_nodes:
                continue
            if a in virtual or b in virtual:
                config.note_assumption(
                    f"Virtual market bus border kept: {r['border']} (dir1 {r['dir1']} / dir2 {r['dir2']} MW) "
                    f"-> {virtual.get(a, a)}<->{virtual.get(b, b)} via a zero-demand bus.")
        else:
            if not (common.in_scope(a) and common.in_scope(b)):
                continue
        fwd = pd.to_numeric(r["dir1"], errors="coerce")
        rev = pd.to_numeric(r["dir2"], errors="coerce")
        rows.append(dict(from_node=a, to_node=b,
                         fwd_mw=float(fwd) if pd.notna(fwd) else 0.0,
                         rev_mw=float(rev) if pd.notna(rev) else 0.0))
    return pd.DataFrame(rows)


def h2_transit_nodes(year, h2_nodes):
    """Review X2: hydrogen nodes that exist only in ReferenceGrid_Hydrogen Year_<year> (no demand series, so the
    demand pipeline never creates them) and route hydrogen between modelled nodes: in scope, not a junction
    (IB_*, */INT, contracted elsewhere), not Zone 1, and with a border that has capacity to at least TWO modelled
    hydrogen nodes. A dead end (one neighbour) carries no flow and is left out. 2030-2050: FIh2Al, PLh2nbc."""
    rg = _read_reference_grid(config.LINE_DIR / "ReferenceGrid_Hydrogen.xlsx", year)
    known = set(h2_nodes)
    nbrs = {}
    for _, r in rg.iterrows():
        pair = _split_border(r["border"])
        if pair is None:
            continue
        fwd = float(pd.to_numeric(r["dir1"], errors="coerce") or 0.0)
        rev = float(pd.to_numeric(r["dir2"], errors="coerce") or 0.0)
        if fwd <= 0 and rev <= 0:
            continue
        for n, o in (pair, pair[::-1]):
            if (n not in known and common.in_scope(n) and not _is_h2_junction(n) and not _is_zone1(n)
                    and o in known):
                nbrs.setdefault(n, set()).add(o)
    return sorted(n for n, s in nbrs.items() if len(s) >= 2)


def build_boundary_imports(year=None):
    """Electricity imports from out-of-perimeter neighbours (FR, NO) as priced producers.

    For each ReferenceGrid border between a perimeter node and a configured neighbour node,
    take the NTC in the (neighbour -> perimeter) direction as the import capacity, and a
    representative per-neighbour import price (config knob; no TYNDP hourly boundary prices
    in the bundle). One producer per (perimeter node, neighbour country), capacity = summed NTC.

    Direction convention (flagged): dir1 = A->B, dir2 = B->A for border 'A-B'.
    """
    year = year or config.SELECTED_YEAR
    if not config.ENABLE_BOUNDARY_IMPORTS:
        return pd.DataFrame()
    peri = set(config.ONSHORE_NODES)
    ext2cc = {}                                    # external node (or prefix) -> country tag
    for cc, nodes in config.BOUNDARY_NEIGHBOR_NODES.items():
        for n in nodes:
            ext2cc[n] = cc
    def cc_of(node):
        for n, cc in ext2cc.items():
            if node == n or node.startswith(n):
                return cc
        return None
    rg = _read_reference_grid(config.LINE_DIR / "ReferenceGrid_Electricity.xlsx", year)
    agg = {}                                       # (perimeter_node, cc) -> import NTC MW
    for _, r in rg.iterrows():
        pair = _split_border(r["border"])
        if pair is None:
            continue
        a, b = pair
        if a in peri and cc_of(b):                 # import into A from B = dir2 (B->A)
            peri_node, cc, imp = a, cc_of(b), r["dir2"]
        elif b in peri and cc_of(a):               # import into B from A = dir1 (A->B)
            peri_node, cc, imp = b, cc_of(a), r["dir1"]
        else:
            continue
        imp = pd.to_numeric(imp, errors="coerce")
        if not (pd.notna(imp) and imp > 0):
            continue
        agg[(peri_node, cc)] = agg.get((peri_node, cc), 0.0) + float(imp)
    rows = []
    for (peri_node, cc), ntc in sorted(agg.items()):
        rows.append(dict(node=peri_node, asset=f"{peri_node}_Import_{cc}", tulipa_type="producer",
                         carrier="electricity", capacity_mw=round(ntc, 1),
                         activation_price=float(config.BOUNDARY_IMPORT_PRICE[cc]),
                         is_boundary_import=True, pemmdb_sheet="(boundary)"))
    if rows:
        prices = ", ".join(f"{cc}={config.BOUNDARY_IMPORT_PRICE[cc]:.0f}" for cc in config.BOUNDARY_IMPORT_PRICE)
        config.note_approximation(
            f"Boundary electricity imports from {sorted(config.BOUNDARY_NEIGHBOR_NODES)} added as "
            f"{len(rows)} priced producers at perimeter nodes, capped by ReferenceGrid NTC. "
            f"Representative flat import prices EUR/MWh ({prices}) — no TYNDP hourly boundary prices "
            "available; tunable. Import-only (no export sink); NTC direction convention dir1=A->B assumed.")
    return pd.DataFrame(rows)


def _is_zone1(node: str) -> bool:
    return node.upper().endswith("Z1")


def _is_h2_junction(node: str) -> bool:
    """Virtual pass-through nodes of the ENTSOG H2 reference grid: interconnection-block
    junctions ('IB_*') and internal/interface buses ('<zone>/INT' etc.). These are NOT
    demand zones; borders routed through them must be CONTRACTED into zone-to-zone edges,
    not dropped. Real out-of-perimeter zones (e.g. BAh2) are deliberately NOT junctions —
    contracting through them would smuggle out-of-scope flows (scope decision)."""
    return node.startswith("IB_") or "/" in node


def _contract_h2_junctions(year, vset):
    """Zone-to-zone H2 edges recovered from borders routed through virtual junction nodes.

    FIX (found live, Results-1307 diagnosis): to_flows() kept only borders whose BOTH
    endpoints are valid H2 demand nodes, silently dropping every border through 'IB_*' /
    '*/INT' junctions — islanding SKh2W (5.08 GW via IB_SKh2C/IB_SKh2W), ITh2 (4.4-5.9 GW
    via IB_ITh2), UKh2 in 2040/50 (BEh2<->UKh2 via UKh2/INT) and cutting HU/RO off the
    backbone, forcing 22-35 TWh/yr of H2 demand onto the 1000 EUR/MWh ENS backstop. The
    IB_-strip convention already existed in h2_import_pipeline.resolve(); this applies the
    equivalent normalization to the pipeline grid.

    Method: union junction nodes into connected components (junction-junction edges chain
    them); for each valid zone attached to a component, sum its per-direction attachment
    capacities (parallel legs add); for every zone pair (A,B) on the same component emit a
    collapsed edge with fwd = min(A->comp, comp->B), rev = min(B->comp, comp->A) — the
    bottleneck through the junction. Multi-junction internal limits inside one component are
    approximated by the attachment minimum (logged). Returns rows like build_crossborder."""
    rg = _read_reference_grid(config.LINE_DIR / "ReferenceGrid_Hydrogen.xlsx", year)
    parent = {}
    def find(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    def union(x, y):
        parent[find(x)] = find(y)
    legs = []                                     # (zone, junction, into_mw, outof_mw)
    for _, r in rg.iterrows():
        pair = _split_border(r["border"])
        if pair is None:
            continue
        a, b = pair
        ja, jb = _is_h2_junction(a), _is_h2_junction(b)
        fwd = float(pd.to_numeric(r["dir1"], errors="coerce") or 0.0)   # a -> b
        rev = float(pd.to_numeric(r["dir2"], errors="coerce") or 0.0)   # b -> a
        if fwd <= 0 and rev <= 0:
            continue
        if ja and jb:
            union(a, b)
        elif ja and b in vset:
            legs.append((b, a, rev, fwd))          # zone b -> junction a = dir2
        elif jb and a in vset:
            legs.append((a, b, fwd, rev))          # zone a -> junction b = dir1
    comp_attach = {}                               # comp -> {zone: [into, outof]}
    for zone, junc, into, outof in legs:
        att = comp_attach.setdefault(find(junc), {}).setdefault(zone, [0.0, 0.0])
        att[0] += into
        att[1] += outof
    rows = []
    for comp, attach in comp_attach.items():
        zones = sorted(attach)
        if len(zones) < 2:
            continue
        for i, za in enumerate(zones):
            for zb in zones[i + 1:]:
                fwd = min(attach[za][0], attach[zb][1])   # za -> comp -> zb
                rev = min(attach[zb][0], attach[za][1])   # zb -> comp -> za
                if fwd <= 0 and rev <= 0:
                    continue
                rows.append(dict(from_node=za, to_node=zb, fwd_mw=fwd, rev_mw=rev))
                config.note_assumption(
                    f"H2 grid: border via virtual junction(s) [{comp}] contracted to "
                    f"{za}<->{zb} (fwd {fwd:.0f} / rev {rev:.0f} MW; bottleneck of the "
                    "attachment legs; parallel legs summed).")
    return pd.DataFrame(rows)


def hub_cable_additions(year=None, valid_e_nodes=None):
    """RADIAL mode only: folded offshore hubs carry their wind to the host onshore zone; their
    EXTERNAL cables (to a node that folds to a DIFFERENT host) must be added to the host zone's
    interconnectors, else the folded wind has no outlet (e.g. DKNS->BE, NLLL->UK).

    Each ReferenceGrid border touching a hub is resolved by 'effective node' (a hub -> its host;
    an onshore node -> itself; a foreign offshore -> its single onshore zone). One row per border
    => no double counting (incl. hub<->hub links like DEKF-DKKF). Returns ({(n1,n2): mw}, skipped)."""
    import capacity_pipeline as capmod
    year = year or config.SELECTED_YEAR
    if getattr(config, "OFFSHORE_HUB_MODE", "radial") != "radial":
        return {}, []
    hosts = capmod._hub_host_map(year)
    valid = set(valid_e_nodes or [])
    def eff(node):
        if node in hosts:
            return hosts[node]                                  # a hub -> its host onshore zone
        if node in valid:
            return node                                         # onshore node in scope
        return capmod.SINGLE_ONSHORE.get(node[:2])              # foreign offshore -> its onshore zone
    rg = _read_reference_grid(config.LINE_DIR / "ReferenceGrid_Electricity.xlsx", year)
    add, skipped = {}, []
    for _, r in rg.iterrows():
        pair = _split_border(r["border"])
        if pair is None:
            continue
        a, b = (p.replace("_OFF", "") for p in pair)
        if a not in hosts and b not in hosts:                  # border must touch a hub
            continue
        ea, eb = eff(a), eff(b)
        if ea is None or eb is None or ea not in valid or eb not in valid:
            skipped.append(r["border"]); continue
        if ea == eb:                                            # folds to the same host: internal
            continue
        cap = max(float(pd.to_numeric(r["dir1"], errors="coerce") or 0.0),
                  float(pd.to_numeric(r["dir2"], errors="coerce") or 0.0))
        if cap > 0:
            key = tuple(sorted((ea, eb)))
            add[key] = add.get(key, 0.0) + cap
    return add, skipped


def to_flows(year=None, valid_e_nodes=None, valid_h2_nodes=None):
    """Build transport-flow rows for electricity + hydrogen between demand nodes.

    Only edges whose BOTH endpoints are real demand nodes are kept (no dangling
    import/interconnector nodes). Zone-1 H2 nodes are isolated -> any edge touching
    a Z1 node is dropped (hard rule: Zone 1 has no cross-border edges)."""
    year = year or config.SELECTED_YEAR
    flows = []
    valid = {"electricity": valid_e_nodes, "hydrogen": valid_h2_nodes}
    for carrier, code in (("electricity", "E"), ("hydrogen", "H")):
        cb = build_crossborder(year, carrier)
        vset = valid[carrier]
        if carrier == "hydrogen" and vset:
            # recover borders routed through virtual junction nodes (IB_*, */INT) as
            # contracted zone-to-zone edges, then merge parallel edges per unordered
            # pair (parallel paths add capacity; a pair may have both a direct and a
            # contracted route). Orientation normalised so fwd/rev stay consistent.
            contracted = _contract_h2_junctions(year, set(vset))
            if len(contracted):
                cb = pd.concat([cb, contracted], ignore_index=True)
            merged = {}
            for _, r in cb.iterrows():
                a, b, fwd, rev = r["from_node"], r["to_node"], r["fwd_mw"], r["rev_mw"]
                if b < a:
                    a, b, fwd, rev = b, a, rev, fwd
                m = merged.setdefault((a, b), [0.0, 0.0])
                m[0] += fwd
                m[1] += rev
            cb = pd.DataFrame([dict(from_node=a, to_node=b, fwd_mw=f, rev_mw=v)
                               for (a, b), (f, v) in sorted(merged.items())])
        for _, r in cb.iterrows():
            a, b = r["from_node"], r["to_node"]
            if vset is not None and (a not in vset or b not in vset):
                continue
            if carrier == "hydrogen" and (_is_zone1(a) or _is_zone1(b)):
                # Hard rule: Zone 1 carries NO INTERNATIONAL cross-border flow. But the ENTSOG
                # grid gives an INTRA-country Zone-1<->Zone-2 feed (e.g. DEh2-DEh2Z1) -> keep that
                # (same country prefix); drop only edges to a different country.
                if a[:2] != b[:2]:
                    config.note_assumption(
                        "International H2 edge touching a Zone-1 node dropped (Zone 1 has no "
                        "cross-border flow).")
                    continue
                config.note_assumption(
                    "Intra-country H2 Zone-1<->Zone-2 pipeline kept (e.g. DEh2-DEh2Z1) so Zone 1 is "
                    "fed by its national backbone; demand stays SEPARATE (Z1/Z2 never summed).")
            # Transport flow in Tulipa ranges from -(import_units*capacity) to
            # +(export_units*capacity). Encode the NTC as the CAPACITY (not as units):
            # capacity = forward NTC, export_units = 1, import_units = rev/fwd so the
            # reverse bound = rev_mw. This lets the flow vary within +/-NTC instead of
            # being frozen at the unit count.
            fwd = float(r["fwd_mw"]); rev = float(r["rev_mw"])
            base = fwd if fwd > 0 else (rev if rev > 0 else 0.0)
            if base <= 0:
                continue
            exp_u = (fwd / base) if base > 0 else 0.0
            imp_u = (rev / base) if base > 0 else 0.0
            flows.append(dict(from_asset=f"{a}_{code}_Demand_{year}",
                              to_asset=f"{b}_{code}_Demand_{year}", carrier=carrier,
                              is_transport=True, capacity=base,
                              initial_export_units=exp_u, initial_import_units=imp_u,
                              commission_year=year, milestone_year=year))

    # ---- HUB mode: real transmission cables between hub buses and their neighbours ----
    if getattr(config, "OFFSHORE_HUB_MODE", "radial") == "hub":
        import capacity_pipeline as capmod
        hosts = capmod._hub_host_map(year)
        valid = set(valid_e_nodes or [])                       # includes hub bus codes
        rg = _read_reference_grid(config.LINE_DIR / "ReferenceGrid_Electricity.xlsx", year)
        for _, r in rg.iterrows():
            pair = _split_border(r["border"])
            if pair is None:
                continue
            a, b = (p.replace("_OFF", "") for p in pair)
            if a not in hosts and b not in hosts:              # only hub-touching borders
                continue
            if a not in valid or b not in valid or a == b:     # both endpoints must be real nodes
                continue
            cap = max(float(pd.to_numeric(r["dir1"], errors="coerce") or 0.0),
                      float(pd.to_numeric(r["dir2"], errors="coerce") or 0.0))
            if cap <= 0:
                continue
            flows.append(dict(from_asset=f"{a}_E_Demand_{year}", to_asset=f"{b}_E_Demand_{year}",
                              carrier="electricity", is_transport=True, capacity=cap,
                              initial_export_units=1.0, initial_import_units=1.0,
                              commission_year=year, milestone_year=year))
        return pd.DataFrame(flows)

    # ---- RADIAL mode: add folded hubs' EXTERNAL cables to the host zone's interconnectors ----
    adds, skipped = hub_cable_additions(year, valid_e_nodes)
    for (host, partner), mw in adds.items():
        fa = f"{host}_E_Demand_{year}"; pb = f"{partner}_E_Demand_{year}"
        existing = next((fl for fl in flows if fl["carrier"] == "electricity"
                         and {fl["from_asset"], fl["to_asset"]} == {fa, pb}), None)
        if existing:
            existing["capacity"] += mw                          # widen the existing cable
        else:
            flows.append(dict(from_asset=fa, to_asset=pb, carrier="electricity",
                              is_transport=True, capacity=mw,
                              initial_export_units=1.0, initial_import_units=1.0,
                              commission_year=year, milestone_year=year))
    if adds:
        desc = ", ".join(f"{h}<->{p}+{mw:.0f}" for (h, p), mw in adds.items())
        config.note_approximation(
            "Folded offshore-hub external cables added to host-zone interconnectors "
            f"({desc} MW) so the folded island wind can export (e.g. DKNS->BE). Capacity pooled at "
            "the host zone (radial approx: the hub's own internal cable limit is not enforced)."
            + (f" Unmapped hub links skipped: {skipped}." if skipped else ""))
    return pd.DataFrame(flows)


if __name__ == "__main__":
    f = to_flows()
    print("crossborder flows:", len(f))
    print(f[["from_asset", "to_asset", "carrier", "initial_export_units", "initial_import_units"]].to_string())
