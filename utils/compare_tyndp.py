"""Compare Tulipa results with the TYNDP NT+ TimeSeriesDashboard per country.

KPIs: electricity generation mix, storage charge/discharge (plus all flexible demand), hydrogen
production mix, hydrogen use (native demand and consuming assets) and installed capacity. Tulipa analysis workbooks come from utils/workflow_tulipa_outputs.py;
dashboard workbooks from utils/workflow_tyndp_outputs.py (generated here if missing).
"""

from pathlib import Path
import re

import pandas as pd

from compare_cases import load_case_file, _case_path
from plots import load_initial_installed_capacity, _installed_capacity_source
import workflow_tyndp_outputs as tyndp


# ---------------------------------------------------------------- user configuration
TULIPA_LABEL = "tulipa_2050_fix_inv"                                #Name for the comparison of the scenario
TULIPA_FOLDER = "tulipa_output/tulipa_output_prices_north_sea_2026_2050de_fixed_investment"   #Location of the results that will be compared from Tulipa
# Tulipa input folder (asset.csv, asset-both.csv) for the initial capacities; None searches inside TULIPA_FOLDER.
TULIPA_INPUT_FOLDER: str | None = None

TYNDP_YEAR = 2050
TYNDP_WEATHER_FOLDER = "Weather scenario 092"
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
    (r"Hydrogen_(?:CCGT|OCGT|Fuel_Cell)", "Hydrogen thermal"),
    (r"OtherNonRES", "Other non-RES"),
    (r"Other_RES", "Other RES"),
    (r"Demand_Side_Response", "DSR"),
    (r"Electrolyser", "Electrolyser"),
    (r"(?i)heatpump", "Heat pump"),
    (r"Steam_methane_reformer", "SMR"),
    (r"H2_Storage", "H2 storage"),
    (r"^ens", "ENS"),
]
TYNDP_TECH_RULES = [
    (r"Battery", "Battery"),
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
    (r"Electrolyzers|^H2 Zone 2\|(?:DRES|SRES)", "Electrolyser"),
    (r"Heat Pump", "Heat pump"),
    (r"Steam methane reformer|\|SMR$", "SMR"),
    (r"H2f Storage", "H2 storage"),
    (r"Pyrolysis", "Pyrolysis"),
    (r"Adequacy Units", "Adequacy units"),
]
STORAGE_TECHS = ("Battery", "Pumped hydro")
# Hydrogen use: Tulipa rules match the consuming to_asset, dashboard rules the H2 Zone 2 load category.
TULIPA_H2_USE_RULES = [
    (r"Hydrogen_(?:CCGT|OCGT|Fuel_Cell)", "Hydrogen thermal"),
    (r"H2_Storage", "H2 storage"),
    (r"(?i)HH2_boiler", "H2 boiler"),
    (r"(?i)HH2_heatpump", "H2 heat pump"),
    (r"ELiq", "E-liquids synthesis"),
    (r"SNG", "SNG synthesis"),
]
TYNDP_H2_USE_RULES = [
    (r"H2 to H2 power plants", "Hydrogen thermal"),
    (r"H2 storage charge", "H2 storage"),
    (r"H2 Boiler", "H2 boiler"),
    (r"(?i)H2 Heat Pump", "H2 heat pump"),
    (r"eLiquids", "E-liquids synthesis"),
    (r"(?i)to sng", "SNG synthesis"),
]
NATIVE_DEMAND = "Native demand"
H2_EXPORT = "Export (not compared)"
ZONE_TRANSFER = "Transfer to H2 Zone 1"
# Installed Capacity rows that would double count power capacity (pumping side, H2 injection, energy volumes).
CAPACITY_EXCLUDE_CATEGORY_RE = r"\(pump\)|Injection|Volume"
CAPACITY_EXCLUDE_UNIT_RE = r"Wh"
CAPACITY_DROP_TECHS = ("Unmapped", "ENS")
UNMAPPED = "Unmapped"
TWH = 1e6
GW = 1e3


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


def _h2_zone(zones: pd.Series) -> pd.Series:
    return zones.str.contains(H2_ZONE1_RE).map({True: "H2 Zone 1", False: "H2 Zone 2"})


# ---------------------------------------------------------------- loaders
def tulipa_input_dir() -> Path:
    """TULIPA_INPUT_FOLDER, or the sub-folder of TULIPA_FOLDER holding asset.csv and asset-both.csv."""
    if TULIPA_INPUT_FOLDER:
        return _case_path(TULIPA_INPUT_FOLDER)
    case = _case_path(TULIPA_FOLDER)
    candidates = [case / "input_data", *sorted(p for p in case.iterdir() if p.is_dir())]
    for folder in candidates:
        if (folder / "asset.csv").is_file() and (folder / "asset-both.csv").is_file():
            return folder
    raise FileNotFoundError(f"No Tulipa input folder with asset.csv and asset-both.csv in {case}; set TULIPA_INPUT_FOLDER.")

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
        "value": df["Total_Flow"],
    })


def load_tulipa_h2_production() -> pd.DataFrame:
    """Tulipa hydrogen production from var_flow.csv, keeping the receiving H2 node to tell H2 Zone 1 from Zone 2."""
    path = _case_path(TULIPA_FOLDER) / "var_flow.csv"
    df = pd.read_csv(path, usecols=["from_asset", "to_asset", "solution", "time_block_start", "time_block_end"])
    df = df[df["from_asset"].str.contains("Electrolyser|Steam_methane_reformer", regex=True)]
    df = df[~df["to_asset"].str.contains("E_Demand", regex=False)]
    df = df.drop_duplicates(subset=["from_asset", "to_asset", "solution", "time_block_start"])
    df["MWh"] = df["solution"] * (df["time_block_end"] - df["time_block_start"] + 1)
    df = df.groupby(["from_asset", "to_asset"], as_index=False)["MWh"].sum()
    h2_zone = _zone(df["to_asset"])
    return pd.DataFrame({
        "zone": h2_zone,
        "country": h2_zone.map(zone_to_country),
        "h2_zone": _h2_zone(h2_zone),
        "asset_type": _asset_type(df["from_asset"]),
        "technology": classify(df["from_asset"], TULIPA_TECH_RULES),
        "value": df["MWh"],
    })


def load_tulipa_capacity() -> pd.DataFrame:
    """Tulipa installed capacity (MW): input initial fleet plus new investments, as in plots.plot_investment_capacity."""
    analysis_dir = _case_path(TULIPA_FOLDER) / "analysis"
    initial = load_initial_installed_capacity(analysis_dir, tulipa_input_dir())
    investment_path = analysis_dir / "investment_capacity.xlsx"
    if investment_path.is_file():
        investments = pd.read_excel(investment_path, sheet_name="Summary")[["asset", "investment_in_year"]]
    else:
        print(f"No {investment_path.name} in {analysis_dir}; Tulipa new investments taken as 0.")
        investments = pd.DataFrame(columns=["asset", "investment_in_year"])
    df = _installed_capacity_source(initial, investments)
    df = df[df["installed_capacity"].abs() > 1e-9]
    zone = _zone(df["asset"])
    return pd.DataFrame({
        "zone": zone,
        "country": zone.map(zone_to_country),
        "asset_type": _asset_type(df["asset"]),
        "technology": classify(df["asset"], TULIPA_TECH_RULES),
        "value": df["installed_capacity"],
        "initial": df["initial_capacity"],
        "investment": df["investment_in_year"],
    })


def tyndp_case_folder() -> Path:
    folder = tyndp.output_folder(TYNDP_YEAR, TYNDP_WEATHER_FOLDER)
    analysis = folder / "analysis"
    totals_csv = folder / "dashboard_annual_totals.csv"
    # Caches written before H2 Zone 1 was added lack the Exchanges tab and must be re-read from Excel.
    outdated = not totals_csv.is_file() or tyndp.EXCHANGE_SHEET not in set(pd.read_csv(totals_csv, usecols=["sheet"])["sheet"])
    if REBUILD_TYNDP or outdated or not (analysis / "total_generation_mix.xlsx").is_file():
        tyndp.export_dashboard_case(TYNDP_YEAR, TYNDP_WEATHER_FOLDER)
    else:
        tyndp.rebuild_analysis_workbooks(TYNDP_YEAR, TYNDP_WEATHER_FOLDER)
        if not (analysis / "investment_capacity.xlsx").is_file():
            tyndp.export_dashboard_capacity(TYNDP_YEAR, TYNDP_WEATHER_FOLDER)
    return folder


def _h2_use(use_type: pd.Series, names: pd.Series, rules: list[tuple[str, str]]) -> pd.Series:
    tech = classify(names, rules)
    tech[use_type == "native demand"] = NATIVE_DEMAND
    tech[use_type == "export"] = H2_EXPORT
    tech[use_type == "zone transfer"] = ZONE_TRANSFER
    return tech


def load_tulipa_h2_consumption() -> pd.DataFrame:
    """Tulipa hydrogen use per H2 node (native demand, consuming assets, zone transfers, exports)."""
    df = load_case_file(TULIPA_LABEL, TULIPA_FOLDER, "hydrogen_consumption")
    if df is None:
        raise FileNotFoundError(f"Run utils/workflow_tulipa_outputs.py for {TULIPA_FOLDER} first (hydrogen_consumption.xlsx).")
    hub = _zone(df["from_asset"])
    native = df["use_type"] == "native demand"
    return pd.DataFrame({
        "zone": hub,
        "country": hub.map(zone_to_country),
        "h2_zone": _h2_zone(hub),
        "asset_type": _asset_type(df["to_asset"]).where(~native, "H_Demand (native)"),
        "technology": _h2_use(df["use_type"], df["to_asset"], TULIPA_H2_USE_RULES),
        "value": df["total_consumption"],
    })


def load_tyndp_h2_consumption(folder: Path) -> pd.DataFrame:
    """Dashboard H2 Zone 1/2 load columns (native demand or assets) plus the Zone 2 -> Zone 1 transfer."""
    df = pd.read_excel(folder / "analysis" / "hydrogen_consumption.xlsx", sheet_name="Hydrogen_Consumption")
    return pd.DataFrame({
        "zone": _zone(df["to_asset"]), "country": df["country"], "h2_zone": df["h2_zone"],
        "asset_type": df["h2_zone"] + "|" + df["category"].astype(str),
        "technology": _h2_use(df["use_type"], df["category"].astype(str), TYNDP_H2_USE_RULES),
        "value": df["total_consumption"],
    })


def load_tyndp_capacity(folder: Path) -> pd.DataFrame:
    """Dashboard installed capacity (MW) per country/technology, without double-counting rows."""
    df = pd.read_excel(folder / "analysis" / "investment_capacity.xlsx", sheet_name="Summary")
    df = df[
        ~df["category"].astype(str).str.contains(CAPACITY_EXCLUDE_CATEGORY_RE, regex=True)
        & ~df["unit"].astype(str).str.contains(CAPACITY_EXCLUDE_UNIT_RE, regex=True)
    ]
    names = df["system"].astype(str) + "|" + df["category"].astype(str)
    return pd.DataFrame({
        "zone": df["zone"], "country": df["country"], "asset_type": names,
        "technology": classify(names, TYNDP_TECH_RULES), "value": df["total"],
    })


def load_tyndp(file_key: str, folder: Path, label: str) -> pd.DataFrame:
    """Dashboard generation mix, flex demand or H2 production per country/technology."""
    df = pd.read_excel(folder / "analysis" / f"{file_key}.xlsx", sheet_name=None)
    df = next(iter(df.values()))
    if file_key == "hydrogen_production":
        names = df["h2_zone"].astype(str) + "|" + df["technology"].astype(str)
        return pd.DataFrame({
            "zone": df["zone"], "country": df["country"], "h2_zone": df["h2_zone"], "asset_type": names,
            "technology": classify(names, TYNDP_TECH_RULES), "value": df["total_production"],
        })
    asset = df["from_asset"] if file_key == "total_generation_mix" else df["to_asset"]
    names = df["sheet"].astype(str) + "|" + df["category"].astype(str)
    return pd.DataFrame({
        "zone": _zone(asset), "country": df["Node"], "asset_type": names,
        "technology": classify(names, TYNDP_TECH_RULES), "value": df["Total_Flow"],
    })


# ---------------------------------------------------------------- comparison
def _with_totals(table: pd.DataFrame) -> pd.DataFrame:
    totals = table.groupby(level="country").sum()
    totals.index = pd.MultiIndex.from_product([totals.index, ["Total"]], names=table.index.names)
    return pd.concat([table, totals]).sort_index()


def compare(tulipa: pd.DataFrame, tyndp_df: pd.DataFrame, countries: list[str], tulipa_label: str, tyndp_label: str,
            scale: float = TWH, unit: str = "TWh") -> pd.DataFrame:
    """Side-by-side values per country and technology (in `unit`), with a per-country total row."""
    def per_tech(df, label):
        df = df[df["country"].isin(countries)]
        return df.groupby(["country", "technology"])["value"].sum().div(scale).rename(label)

    table = pd.concat([per_tech(tulipa, tulipa_label), per_tech(tyndp_df, tyndp_label)], axis=1).fillna(0.0)
    return _add_diff(_with_totals(table), tulipa_label, tyndp_label, unit=unit).reset_index()


def _add_diff(table: pd.DataFrame, a: str, b: str, suffix: str = "", unit: str = "TWh") -> pd.DataFrame:
    table[f"diff{suffix}_{unit}"] = table[a] - table[b]
    table[f"diff{suffix}_%"] = (table[f"diff{suffix}_{unit}"] / table[b].where(table[b].abs() > 1e-9) * 100).round(1)
    return table


def h2_table(tulipa: pd.DataFrame, tyndp_df: pd.DataFrame, countries: list[str], tulipa_label: str, tyndp_label: str) -> pd.DataFrame:
    """TWh per country, H2 zone and technology, with a total per zone and for both zones together.

    The Zone 2 -> Zone 1 transfer is shown but left out of the totals, since that hydrogen is used in Zone 1.
    """
    keys = ["country", "h2_zone", "technology"]

    def per_tech(df, label):
        df = df[df["country"].isin(countries)]
        return df.groupby(keys)["value"].sum().div(TWH).rename(label)

    table = pd.concat([per_tech(tulipa, tulipa_label), per_tech(tyndp_df, tyndp_label)], axis=1).fillna(0.0)
    final = table[table.index.get_level_values("technology") != ZONE_TRANSFER]
    zone_totals = final.groupby(level=["country", "h2_zone"]).sum()
    zone_totals.index = pd.MultiIndex.from_tuples([(*i, "Total") for i in zone_totals.index], names=keys)
    country_totals = final.groupby(level="country").sum()
    country_totals.index = pd.MultiIndex.from_tuples([(c, "All zones", "Total") for c in country_totals.index], names=keys)
    table = pd.concat([table, zone_totals, country_totals]).sort_index()
    return _add_diff(table, tulipa_label, tyndp_label).reset_index()


def capacity_table(cap_t, cap_y, countries, tulipa_label, tyndp_label) -> pd.DataFrame:
    """Installed capacity in GW per country/technology, with the Tulipa split into initial fleet and investments."""
    cap_t = cap_t[~cap_t["technology"].isin(CAPACITY_DROP_TECHS)]
    cap_y = cap_y[~cap_y["technology"].isin(CAPACITY_DROP_TECHS)]
    table = compare(cap_t, cap_y, countries, tulipa_label, tyndp_label, scale=GW, unit="GW")
    split = cap_t[cap_t["country"].isin(countries)].groupby(["country", "technology"])[["initial", "investment"]].sum() / GW
    split = _with_totals(split).reset_index().rename(columns={
        "initial": f"{tulipa_label}_initial", "investment": f"{tulipa_label}_investment",
    })
    table = table.merge(split, on=["country", "technology"], how="left")
    table[split.columns[2:]] = table[split.columns[2:]].fillna(0.0)
    first = ["country", "technology", *split.columns[2:]]
    return table[first + [c for c in table.columns if c not in first]]


def storage_table(gen_t, flex_t, gen_y, flex_y, countries, tulipa_label, tyndp_label) -> pd.DataFrame:
    """Charge and discharge per country for storage technologies, with round-trip ratio."""
    def part(df, label):
        df = df[df["country"].isin(countries) & df["technology"].isin(STORAGE_TECHS)]
        return df.groupby(["country", "technology"])["value"].sum().div(TWH).rename(label)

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


def mapping_tables(frames: dict[str, tuple[pd.DataFrame, str]]) -> tuple[pd.DataFrame, pd.DataFrame]:
    """(zone -> country mapping, asset/category -> technology mapping) actually used; frames maps name -> (df, unit)."""
    stacked = pd.concat([df.assign(source=name, unit=unit) for name, (df, unit) in frames.items()], ignore_index=True)
    zones = stacked[["source", "zone", "country"]].drop_duplicates().sort_values(["source", "country", "zone"])
    techs = (
        stacked.groupby(["source", "technology", "asset_type", "unit"], as_index=False)["value"].sum()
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
    cap_t = load_tulipa_capacity()
    cap_y = load_tyndp_capacity(folder)
    h2use_t = load_tulipa_h2_consumption()
    h2use_y = load_tyndp_h2_consumption(folder)

    countries = sorted(set(gen_t["country"]) & set(gen_y["country"]))
    if COUNTRIES:
        countries = [c for c in countries if c in COUNTRIES]
    only_tulipa = sorted(set(gen_t["country"]) - set(gen_y["country"]))
    only_tyndp = sorted(set(gen_y["country"]) - set(gen_t["country"]))
    print(f"Comparing {len(countries)} countries; only in Tulipa: {only_tulipa}; only in TYNDP: {only_tyndp}")

    frames = {
        f"{TULIPA_LABEL}_generation": (gen_t, "MWh"), f"{TULIPA_LABEL}_flex": (flex_t, "MWh"),
        f"{TULIPA_LABEL}_h2": (h2_t, "MWh"), f"{TULIPA_LABEL}_capacity": (cap_t, "MW"),
        f"{TULIPA_LABEL}_h2_use": (h2use_t, "MWh"),
        f"{tyndp_label}_generation": (gen_y, "MWh"), f"{tyndp_label}_flex": (flex_y, "MWh"),
        f"{tyndp_label}_h2": (h2_y, "MWh"), f"{tyndp_label}_capacity": (cap_y, "MW"),
        f"{tyndp_label}_h2_use": (h2use_y, "MWh"),
    }
    zones, techs = mapping_tables(frames)
    tables = {
        "generation_mix": compare(gen_t, gen_y, countries, TULIPA_LABEL, tyndp_label),
        "storage": storage_table(gen_t, flex_t, gen_y, flex_y, countries, TULIPA_LABEL, tyndp_label),
        "flex_demand": compare(flex_t, flex_y, countries, TULIPA_LABEL, tyndp_label),
        "h2_production": h2_table(h2_t, h2_y, countries, TULIPA_LABEL, tyndp_label),
        "h2_consumption": h2_table(
            h2use_t[h2use_t["technology"] != H2_EXPORT], h2use_y, countries, TULIPA_LABEL, tyndp_label,
        ),
        "installed_capacity": capacity_table(cap_t, cap_y, countries, TULIPA_LABEL, tyndp_label),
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
