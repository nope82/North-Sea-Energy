"""Compare Tulipa results with the TYNDP NT+ TimeSeriesDashboard per country.

KPIs: electricity generation mix, storage charge/discharge (plus all flexible demand) and hydrogen
production mix. Tulipa analysis workbooks come from utils/workflow_tulipa_outputs.py; dashboard
workbooks from utils/workflow_tyndp_outputs.py (generated here if missing).
"""

from pathlib import Path
import re

import pandas as pd

from compare_cases import load_case_file, _case_path
import workflow_tyndp_outputs as tyndp


# ---------------------------------------------------------------- user configuration
TULIPA_LABEL = "tulipa_2040_fix_inv"
TULIPA_FOLDER = "tulipa_output/tulipa_output_prices_2040_fix_inv"

TYNDP_YEAR = 2040
TYNDP_WEATHER_FOLDER = "Weather scenario 071"
# Re-read the dashboard Excel files even if the analysis workbooks already exist.
REBUILD_TYNDP = False

OUTPUT_DIR = "output"

# Countries to keep; None keeps every country present in both datasets.
COUNTRIES: list[str] | None = None

# ---------------------------------------------------------------- country mapping
# Tulipa zone (asset-name prefix before the first "_") -> dashboard country (file prefix).
# Default is the first two characters of the zone (DKE1/DKW1 -> DK, ITCA/ITN1 -> IT, NOS2 -> NO,
# SE01 -> SE, NLh2 -> NL); the overrides below take precedence.
ZONE_COUNTRY_OVERRIDES = {
    "UKNI": "NI",  # the dashboard has a separate NI file
}
# Tulipa hydrogen zones belonging to H2 Zone 1, which the dashboard keeps in a separate tab.
H2_ZONE1_RE = re.compile(r"h2Z1$")

# ---------------------------------------------------------------- technology mapping
# First matching regex wins. Tulipa rules match the asset name; dashboard rules match "<tab>|<category>".
TULIPA_TECH_RULES = [
    (r"Battery", "Battery"),
    (r"Hydro_Pump_Storage", "Pumped hydro"),
    (r"Hydro_Run_of_River", "Hydro run-of-river"),
    (r"Hydro_(?:Reservoir|Pondage)", "Hydro reservoir"),
    (r"Wind_Offshore", "Wind offshore"),
    (r"Wind_Onshore", "Wind onshore"),
    (r"Solar_Rooftop", "Solar rooftop"),
    (r"Solar", "Solar utility"),
    (r"Nuclear", "Nuclear"),
    (r"Biofuel", "Biofuel"),
    (r"Gas_", "Gas"),
    (r"Hard_coal|Lignite", "Coal"),
    (r"(?i)_oil", "Oil"),
    (r"Hydrogen_(?:CCGT|OCGT)", "Hydrogen thermal"),
    (r"OtherNonRES", "Other non-RES"),
    (r"Other_RES", "Other RES"),
    (r"Demand_Side_Response", "DSR"),
    (r"Electrolyser", "Electrolyser"),
    (r"(?i)heatpump", "Heat pump"),
    (r"Steam_methane_reformer", "SMR"),
    (r"^ens", "ENS"),
]
TYNDP_TECH_RULES = [
    (r"Battery Storage", "Battery"),
    (r"Pump Storage", "Pumped hydro"),
    (r"Run-of-River", "Hydro run-of-river"),
    (r"Reservoir|Pondage", "Hydro reservoir"),
    (r"Offshore Wind|Wind Offshore", "Wind offshore"),
    (r"Onshore Wind|Wind Onshore", "Wind onshore"),
    (r"^Prosumer\|Solar", "Solar rooftop"),
    (r"Solar", "Solar utility"),
    (r"Nuclear", "Nuclear"),
    (r"(?i)bio", "Biofuel"),
    (r"Gas", "Gas"),
    (r"(?i)hard coal|lignite", "Coal"),
    (r"(?i)oil", "Oil"),
    (r"Hydrogen (?:CCGT|OCGT|Fuel cell)", "Hydrogen thermal"),
    (r"Others non-renewable", "Other non-RES"),
    (r"Others renewable", "Other RES"),
    (r"Demand Side Response", "DSR"),
    (r"EV (?:charge|discharge)", "EV"),
    (r"Electrolyzers|^H2 Zone 2\|(?:DRES|SRES)$", "Electrolyser"),
    (r"Heat Pump", "Heat pump"),
    (r"Steam methane reformer", "SMR"),
    (r"Pyrolysis", "Pyrolysis"),
    (r"Adequacy Units", "Adequacy units"),
]
STORAGE_TECHS = ("Battery", "Pumped hydro")
UNMAPPED = "Unmapped"
TWH = 1e6


def zone_to_country(zone: str) -> str:
    return ZONE_COUNTRY_OVERRIDES.get(zone, zone[:2])


def classify(names: pd.Series, rules: list[tuple[str, str]]) -> pd.Series:
    tech = pd.Series(UNMAPPED, index=names.index)
    unassigned = pd.Series(True, index=names.index)
    for pattern, label in rules:
        hit = unassigned & names.str.contains(pattern, regex=True)
        tech[hit] = label
        unassigned &= ~hit
    return tech


def _zone(assets: pd.Series) -> pd.Series:
    return assets.astype(str).str.split("_", n=1).str[0]


def _asset_type(assets: pd.Series) -> pd.Series:
    return assets.astype(str).str.split("_", n=1).str[-1].str.replace(r"_\d{4}$", "", regex=True)


# ---------------------------------------------------------------- loaders
def load_tulipa_flows(file_key: str) -> pd.DataFrame:
    """Tulipa generation mix (flows into E_Demand) or flex demand (flows out of E_Demand), per country/technology."""
    df = load_case_file(TULIPA_LABEL, TULIPA_FOLDER, file_key)
    if df is None:
        raise FileNotFoundError(f"Run utils/workflow_tulipa_outputs.py for {TULIPA_FOLDER} first.")
    generation = file_key == "total_generation_mix"
    asset = df["from_asset"] if generation else df["to_asset"]
    demand = df["to_asset"] if generation else df["from_asset"]
    return pd.DataFrame({
        "zone": _zone(demand),
        "country": _zone(demand).map(zone_to_country),
        "asset_type": _asset_type(asset),
        "technology": classify(asset, TULIPA_TECH_RULES),
        "MWh": df["Total_Flow"],
    })


def load_tulipa_h2_production() -> pd.DataFrame:
    """Tulipa hydrogen production from var_flow.csv, keeping the receiving H2 zone (to separate H2 Zone 1)."""
    path = _case_path(TULIPA_FOLDER) / "var_flow.csv"
    df = pd.read_csv(path, usecols=["from_asset", "to_asset", "solution", "time_block_start", "time_block_end"])
    df = df[df["from_asset"].str.contains("Electrolyser|Steam_methane_reformer", regex=True)]
    df = df[~df["to_asset"].str.contains("E_Demand", regex=False)]
    df = df.drop_duplicates(subset=["from_asset", "to_asset", "solution", "time_block_start"])
    df["MWh"] = df["solution"] * (df["time_block_end"] - df["time_block_start"] + 1)
    df = df.groupby(["from_asset", "to_asset"], as_index=False)["MWh"].sum()
    h2_zone = _zone(df["to_asset"])
    df = df[~h2_zone.str.contains(H2_ZONE1_RE)]
    h2_zone = _zone(df["to_asset"])
    return pd.DataFrame({
        "zone": h2_zone,
        "country": h2_zone.map(zone_to_country),
        "asset_type": _asset_type(df["from_asset"]),
        "technology": classify(df["from_asset"], TULIPA_TECH_RULES),
        "MWh": df["MWh"],
    })


def tyndp_case_folder() -> Path:
    folder = tyndp.output_folder(TYNDP_YEAR, TYNDP_WEATHER_FOLDER)
    missing = not (folder / "analysis" / "total_generation_mix.xlsx").is_file()
    if REBUILD_TYNDP or missing:
        tyndp.export_dashboard_case(TYNDP_YEAR, TYNDP_WEATHER_FOLDER)
    return folder


def load_tyndp(file_key: str, folder: Path, label: str) -> pd.DataFrame:
    """Dashboard generation mix, flex demand or H2 production per country/technology."""
    df = pd.read_excel(folder / "analysis" / f"{file_key}.xlsx", sheet_name=None)
    df = next(iter(df.values()))
    if file_key == "hydrogen_production":
        names = "H2 Zone 2|" + df["technology"].astype(str)
        return pd.DataFrame({
            "zone": df["zone"], "country": df["country"], "asset_type": names,
            "technology": classify(names, TYNDP_TECH_RULES), "MWh": df["total_production"],
        })
    asset = df["from_asset"] if file_key == "total_generation_mix" else df["to_asset"]
    names = df["sheet"].astype(str) + "|" + df["category"].astype(str)
    return pd.DataFrame({
        "zone": _zone(asset), "country": df["Node"], "asset_type": names,
        "technology": classify(names, TYNDP_TECH_RULES), "MWh": df["Total_Flow"],
    })


# ---------------------------------------------------------------- comparison
def compare(tulipa: pd.DataFrame, tyndp_df: pd.DataFrame, countries: list[str], tulipa_label: str, tyndp_label: str) -> pd.DataFrame:
    """Side-by-side TWh per country and technology, with a per-country total row."""
    def per_tech(df, label):
        df = df[df["country"].isin(countries)]
        return df.groupby(["country", "technology"])["MWh"].sum().div(TWH).rename(label)

    table = pd.concat([per_tech(tulipa, tulipa_label), per_tech(tyndp_df, tyndp_label)], axis=1).fillna(0.0)
    totals = table.groupby(level="country").sum()
    totals.index = pd.MultiIndex.from_product([totals.index, ["Total"]], names=table.index.names)
    table = pd.concat([table, totals]).sort_index()
    return _add_diff(table, tulipa_label, tyndp_label).reset_index()


def _add_diff(table: pd.DataFrame, a: str, b: str, suffix: str = "") -> pd.DataFrame:
    table[f"diff{suffix}_TWh"] = table[a] - table[b]
    table[f"diff{suffix}_%"] = (table[f"diff{suffix}_TWh"] / table[b].where(table[b].abs() > 1e-9) * 100).round(1)
    return table


def storage_table(gen_t, flex_t, gen_y, flex_y, countries, tulipa_label, tyndp_label) -> pd.DataFrame:
    """Charge and discharge per country for storage technologies, with round-trip ratio."""
    def part(df, label):
        df = df[df["country"].isin(countries) & df["technology"].isin(STORAGE_TECHS)]
        return df.groupby(["country", "technology"])["MWh"].sum().div(TWH).rename(label)

    table = pd.concat([
        part(flex_t, f"{tulipa_label}_charge"), part(flex_y, f"{tyndp_label}_charge"),
        part(gen_t, f"{tulipa_label}_discharge"), part(gen_y, f"{tyndp_label}_discharge"),
    ], axis=1).fillna(0.0)
    table = _add_diff(table, f"{tulipa_label}_charge", f"{tyndp_label}_charge", "_charge")
    table = _add_diff(table, f"{tulipa_label}_discharge", f"{tyndp_label}_discharge", "_discharge")
    for label in (tulipa_label, tyndp_label):
        charge = table[f"{label}_charge"]
        table[f"{label}_discharge/charge"] = (table[f"{label}_discharge"] / charge.where(charge > 1e-9)).round(3)
    return table.reset_index()


def mapping_tables(frames: dict[str, pd.DataFrame]) -> tuple[pd.DataFrame, pd.DataFrame]:
    """(zone -> country mapping, asset/category -> technology mapping) actually used."""
    stacked = pd.concat([df.assign(source=name) for name, df in frames.items()], ignore_index=True)
    zones = stacked[["source", "zone", "country"]].drop_duplicates().sort_values(["source", "country", "zone"])
    techs = (
        stacked.groupby(["source", "technology", "asset_type"], as_index=False)["MWh"].sum()
        .assign(TWh=lambda d: d["MWh"] / TWH).drop(columns="MWh")
        .sort_values(["source", "technology", "asset_type"])
    )
    return zones, techs


def export_tyndp_comparison() -> dict[str, pd.DataFrame]:
    folder = tyndp_case_folder()
    tyndp_label = f"tyndp_TY{TYNDP_YEAR}_WS{TYNDP_WEATHER_FOLDER.split()[-1]}"

    gen_t = load_tulipa_flows("total_generation_mix")
    flex_t = load_tulipa_flows("total_endogenous_flex_demand")
    h2_t = load_tulipa_h2_production()
    gen_y = load_tyndp("total_generation_mix", folder, tyndp_label)
    flex_y = load_tyndp("total_endogenous_flex_demand", folder, tyndp_label)
    h2_y = load_tyndp("hydrogen_production", folder, tyndp_label)

    countries = sorted(set(gen_t["country"]) & set(gen_y["country"]))
    if COUNTRIES:
        countries = [c for c in countries if c in COUNTRIES]
    only_tulipa = sorted(set(gen_t["country"]) - set(gen_y["country"]))
    only_tyndp = sorted(set(gen_y["country"]) - set(gen_t["country"]))
    print(f"Comparing {len(countries)} countries; only in Tulipa: {only_tulipa}; only in TYNDP: {only_tyndp}")

    frames = {
        f"{TULIPA_LABEL}_generation": gen_t, f"{TULIPA_LABEL}_flex": flex_t, f"{TULIPA_LABEL}_h2": h2_t,
        f"{tyndp_label}_generation": gen_y, f"{tyndp_label}_flex": flex_y, f"{tyndp_label}_h2": h2_y,
    }
    zones, techs = mapping_tables(frames)
    tables = {
        "generation_mix": compare(gen_t, gen_y, countries, TULIPA_LABEL, tyndp_label),
        "storage": storage_table(gen_t, flex_t, gen_y, flex_y, countries, TULIPA_LABEL, tyndp_label),
        "flex_demand": compare(flex_t, flex_y, countries, TULIPA_LABEL, tyndp_label),
        "h2_production": compare(h2_t, h2_y, countries, TULIPA_LABEL, tyndp_label),
        "country_mapping": zones,
        "tech_mapping": techs,
        "unmapped": techs[techs["technology"] == UNMAPPED],
    }

    output = _case_path(OUTPUT_DIR) / f"tyndp_comparison_{TULIPA_LABEL}_TY{TYNDP_YEAR}_WS{TYNDP_WEATHER_FOLDER.split()[-1]}.xlsx"
    output.parent.mkdir(parents=True, exist_ok=True)
    with pd.ExcelWriter(output, engine="xlsxwriter") as writer:
        for sheet, table in tables.items():
            table.to_excel(writer, sheet_name=sheet[:31], index=False)
    print(f"Comparison written to {output}")
    return tables


def main() -> None:
    export_tyndp_comparison()


if __name__ == "__main__":
    main()
