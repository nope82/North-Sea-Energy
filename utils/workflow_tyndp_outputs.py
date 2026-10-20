"""Turn TYNDP NT+ TimeSeriesDashboard workbooks into analysis workbooks shaped like workflow_tulipa_outputs.

Writes to output/tyndp_dashboard/TY{year}_WS{ws}/analysis/ the files read by compare_cases.FILE_SPECS:
total_generation_mix.xlsx, total_endogenous_flex_demand.xlsx and hydrogen_production.xlsx (MWh).
"""

from pathlib import Path
import re

import pandas as pd


REPO_ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_ROOT = REPO_ROOT / "NT+_TimeSeriesDashboard" / "NT+_TimeSeriesDashboard"
OUTPUT_BASE = REPO_ROOT / "output" / "tyndp_dashboard"

# User configuration: dashboard year and weather scenario sub-folder.
YEAR = 2040
WEATHER_FOLDER = "Weather scenario 071"

# Tabs that make up the electricity system; "Offshore" is skipped where a file does not have it.
ELECTRICITY_SHEETS = ("E-Market", "Prosumer", "Offshore")
HYDROGEN_SHEETS = ("H2 Zone 2",)

# Load columns that are inflexible demand rather than endogenous flexible demand.
INFLEXIBLE_LOAD_CATEGORIES = ("Native Demand", "Fixed Demand")
# H2 generation columns that are not production (storage only shifts hydrogen in time).
H2_NON_PRODUCTION_CATEGORIES = ("H2 storage discharge (gen.)",)

FILE_RE = re.compile(r"^(?P<cc>[A-Z]{2})_TimeSeriesDashboard_TY(?P<year>\d{4})_WS(?P<ws>\d+).*\.xlsx$")
UNIT_RE = re.compile(r"\s*\[[^\]]*\]\s*$")
DATA_START_LABEL = "Hour of Year"
HEADER_LABELS = ("Sum [GWh] or [kt]", "Market Zone", "Category", "Element", "Generation/Load")


def scenario_folder(year: int = YEAR, weather_folder: str = WEATHER_FOLDER) -> Path:
    return DASHBOARD_ROOT / str(year) / weather_folder


def output_folder(year: int = YEAR, weather_folder: str = WEATHER_FOLDER) -> Path:
    """Case folder for compare_cases: the workbooks go into its analysis/ sub-folder."""
    return OUTPUT_BASE / f"TY{year}_WS{weather_folder.split()[-1]}"


def dashboard_files(year: int = YEAR, weather_folder: str = WEATHER_FOLDER) -> dict[str, Path]:
    """Return {country code: workbook path} for one year / weather scenario folder."""
    folder = scenario_folder(year, weather_folder)
    if not folder.is_dir():
        raise FileNotFoundError(f"Dashboard folder not found: {folder}")
    return {
        match["cc"]: path
        for path in sorted(folder.glob("*.xlsx"))
        if (match := FILE_RE.match(path.name))
    }


def read_dashboard_sheet(path: Path, sheet: str) -> tuple[pd.DataFrame, pd.DataFrame] | None:
    """Return (column metadata, hourly MW data) for a time-series tab, or None for non time-series tabs.

    Metadata has one row per data column with the header labels found above the 'Hour of Year' row.
    """
    raw = pd.read_excel(path, sheet_name=sheet, header=None)
    first_col = raw.iloc[:, 0].astype(str).str.strip()
    start_rows = first_col.index[first_col == DATA_START_LABEL]
    if len(start_rows) == 0:
        return None
    start = start_rows[0]

    label_col = raw.iloc[:start, 1].astype(str).str.strip()
    meta_rows = {label: idx for idx, label in label_col.items() if label in HEADER_LABELS}
    data_cols = list(range(2, raw.shape[1]))
    meta = pd.DataFrame({label: raw.iloc[row, data_cols].values for label, row in meta_rows.items()})
    meta.insert(0, "column", data_cols)
    for label in ("Market Zone", "Category", "Element", "Generation/Load"):
        meta[label] = meta[label].astype(str).str.strip()

    data = raw.iloc[start + 1:, data_cols].apply(pd.to_numeric, errors="coerce").fillna(0.0)
    data.index = pd.to_numeric(raw.iloc[start + 1:, 0], errors="coerce")
    data = data.loc[data.index.notna()]
    return meta, data


def dashboard_annual_totals(
    year: int = YEAR,
    weather_folder: str = WEATHER_FOLDER,
    sheets: tuple[str, ...] | None = ELECTRICITY_SHEETS + HYDROGEN_SHEETS,
    countries: list[str] | None = None,
) -> pd.DataFrame:
    """One row per dashboard column: country, sheet, zone, category, element, role and annual MWh.

    sheets=None reads every time-series tab of each file.
    """
    rows = []
    for cc, path in dashboard_files(year, weather_folder).items():
        if countries and cc not in countries:
            continue
        print(f"Reading {path.name}")
        available = pd.ExcelFile(path).sheet_names
        for sheet in available if sheets is None else [s for s in sheets if s in available]:
            parsed = read_dashboard_sheet(path, sheet)
            if parsed is None:
                continue
            meta, data = parsed
            rows.append(pd.DataFrame({
                "country": cc,
                "sheet": sheet,
                "zone": meta["Market Zone"].values,
                "category_raw": meta["Category"].values,
                "category": meta["Category"].str.replace(UNIT_RE, "", regex=True).values,
                "element": meta["Element"].values,
                "role": meta["Generation/Load"].values,
                "hours": len(data),
                "total_MWh": data.sum().values,
                "min_MW": data.min().values,
                "max_MW": data.max().values,
            }))
    return pd.concat(rows, ignore_index=True)


def inspect_dashboard(year: int = YEAR, weather_folder: str = WEATHER_FOLDER, countries: list[str] | None = None) -> pd.DataFrame:
    """Write the column inventory of every time-series tab to dashboard_columns.csv."""
    result = dashboard_annual_totals(year, weather_folder, sheets=None, countries=countries)
    out = output_folder(year, weather_folder)
    out.mkdir(parents=True, exist_ok=True)
    result.to_csv(out / "dashboard_columns.csv", index=False)
    print(f"Column inventory written to {out / 'dashboard_columns.csv'}")
    return result


def _flow_table(df: pd.DataFrame, generation: bool) -> pd.DataFrame:
    """Shape dashboard columns like total_var_flows_per_node output (Node, from_asset, to_asset, Total_Flow)."""
    asset = df["zone"] + "_" + df["category"]
    demand = df["country"] + "_E_Demand"
    out = pd.DataFrame({
        "Node": df["country"],
        "from_asset": asset if generation else demand,
        "to_asset": demand if generation else asset,
        "Total_Flow": df["total_MWh"].abs(),
        "sheet": df["sheet"],
        "category": df["category"],
        "element": df["element"],
    })
    return out[out["Total_Flow"] > 0].sort_values(["Node", "Total_Flow"], ascending=[True, False], ignore_index=True)


def build_analysis_workbooks(totals: pd.DataFrame, case_folder: Path) -> dict[str, pd.DataFrame]:
    """Write the three analysis workbooks for one dashboard case and return them."""
    elec = totals[totals["sheet"].isin(ELECTRICITY_SHEETS)]
    h2 = totals[totals["sheet"].isin(HYDROGEN_SHEETS)]

    generation = _flow_table(elec[elec["role"] == "Generation"], generation=True)
    flex = _flow_table(
        elec[(elec["role"] == "Load") & ~elec["category"].isin(INFLEXIBLE_LOAD_CATEGORIES)],
        generation=False,
    )
    h2_prod = h2[(h2["role"] == "Generation") & ~h2["category"].isin(H2_NON_PRODUCTION_CATEGORIES)]
    hydrogen = (
        pd.DataFrame({
            "country": h2_prod["country"],
            "technology": h2_prod["category"],
            "total_production": h2_prod["total_MWh"].abs(),
            "zone": h2_prod["zone"],
            "element": h2_prod["element"],
        })
        .query("total_production > 0")
        .sort_values(["country", "technology"], ignore_index=True)
    )

    analysis = case_folder / "analysis"
    analysis.mkdir(parents=True, exist_ok=True)
    tables = {
        "total_generation_mix.xlsx": ("All nodes", generation),
        "total_endogenous_flex_demand.xlsx": ("All nodes", flex),
        "hydrogen_production.xlsx": ("Hydrogen_Production", hydrogen),
    }
    for filename, (sheet, table) in tables.items():
        with pd.ExcelWriter(analysis / filename, engine="xlsxwriter") as writer:
            table.to_excel(writer, sheet_name=sheet, index=False)
        print(f"Written {analysis / filename}")
    return {filename: table for filename, (_, table) in tables.items()}


def export_dashboard_case(year: int = YEAR, weather_folder: str = WEATHER_FOLDER, countries: list[str] | None = None) -> Path:
    """Read one dashboard year / weather folder and write its analysis workbooks; return the case folder."""
    case_folder = output_folder(year, weather_folder)
    case_folder.mkdir(parents=True, exist_ok=True)
    totals = dashboard_annual_totals(year, weather_folder, countries=countries)
    totals.to_csv(case_folder / "dashboard_annual_totals.csv", index=False)
    build_analysis_workbooks(totals, case_folder)
    return case_folder


def main() -> None:
    export_dashboard_case(YEAR, WEATHER_FOLDER)


if __name__ == "__main__":
    main()
