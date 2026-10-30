"""Rule-driven connectivity (TYNDP 2026) — reused logic from 2024 (post-seam).

Wires every supply/storage/conversion asset to the demand node(s) of its carrier so
the Tulipa balance is closed. Node->H2-node mapping uses the country prefix to the
Zone-2 backbone H2 node (Zone-1 served only locally).
"""
from __future__ import annotations
import pandas as pd
import config


def _country(node):  # NL00 -> NL ; DKE1 -> DK
    return node[:2]


def build_flows(cap_df, year, e_demand_nodes, h2_demand_nodes):
    """Return a list of connectivity flow dicts (non-transport)."""
    flows = []
    # country -> Zone-2 backbone H2 demand asset (prefer plain '<cc>h2').
    # SORTED iteration: h2_demand_nodes arrives as a SET, and for countries with no plain backbone
    # (SK: only SKh2E/SKh2W) the fallback previously picked whichever the process hash-seed yielded
    # first — SK00's electrolysers flipped between SKh2E/SKh2W across otherwise-identical builds.
    # Alphabetical -> SKh2E consistently (also the node the UA import corridor feeds).
    h2_by_country = {}
    for hn in sorted(h2_demand_nodes):
        cc = hn[:2]
        if hn.lower() == f"{cc.lower()}h2":           # the plain Zone-2 node
            h2_by_country[cc] = hn
    for hn in sorted(h2_demand_nodes):                  # fallback if no plain node
        h2_by_country.setdefault(hn[:2], hn)

    def e_demand(node):
        cc_node = node
        return f"{cc_node}_E_Demand_{year}" if cc_node in e_demand_nodes else None

    def h2_demand_for(node):
        # a producer/conversion sitting on a specific H2 node feeds THAT node's demand
        # (keeps Zone-1 isolated: DEh2Z1 -> DEh2Z1, never collapsed to the Zone-2 DEh2).
        if node in h2_demand_nodes:
            return f"{node}_H_Demand_{year}"
        hn = h2_by_country.get(_country(node))
        return f"{hn}_H_Demand_{year}" if hn else None

    def add(frm, to, carrier, conv=1.0, capacity_coefficient=1.0):
        if frm and to:
            flows.append(dict(from_asset=frm, to_asset=to, carrier=carrier,
                              is_transport=False, capacity=0.0, conversion_coefficient=conv,
                              capacity_coefficient=capacity_coefficient,
                              commission_year=year, milestone_year=year))

    for _, r in cap_df.iterrows():
        asset = r["asset"]; node = r["node"]; typ = r["tulipa_type"]; carrier = r.get("carrier")
        ed = e_demand(node)
        if typ == "producer":
            if carrier == "electricity":
                add(asset, ed, "electricity")
            else:  # H2-producing producer (e.g. SMR-like) -> H2 demand
                add(asset, h2_demand_for(node), "hydrogen")
        elif typ == "storage":
            if carrier == "electricity":
                # reservoir & pondage = inflow-fed, generation-only -> discharge ONLY, no grid charge
                if r.get("hydro") not in ("reservoir", "pondage"):
                    add(ed, asset, "electricity")          # charge from grid (pumps/batteries)
                add(asset, ed, "electricity")              # discharge to grid (all)
            else:
                hd = h2_demand_for(node)
                add(hd, asset, "hydrogen",
                    capacity_coefficient=float(r.get("charge_capacity_coefficient") or 1.0))
                add(asset, hd, "hydrogen")
        elif typ == "conversion":
            if "Electrolyser" in asset:           # elec -> H2
                add(ed, asset, "electricity")
                add(asset, h2_demand_for(node), "hydrogen")
            elif "Hydrogen" in asset:             # H2-fired power: H2_demand -> plant -> E_demand
                add(h2_demand_for(node), asset, "hydrogen")
                add(asset, ed, "electricity")
            # SMR is modelled as an H2 producer (gas cost in SRMC) -> handled by the producer branch
    config.note_assumption(
        "Connectivity rule-driven (2024 logic): supply/storage/conversion wired to the "
        "carrier demand node; electrolysers e-market->Zone-2 H2; SMR is an H2 producer->local H2 demand.")
    config.note_assumption(
        "Hydrogen-fired power (Hydrogen_CCGT/OCGT) modelled as a CONVERSION drawing from the H2 "
        "demand node (H2_demand -> plant -> E_demand): the H2 price is ENDOGENOUS; plant SRMC is "
        "VO&M only (no fuel term, no CO2).")
    return flows
