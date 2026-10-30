"""Stack analysis workbooks from several Tulipa cases into one comparison workbook."""

from pathlib import Path
import pandas as pd


REPO_ROOT = Path(__file__).resolve().parents[1]

# node_source: column whose first 3 characters give the Node/country code (e.g. NL0).

#Specifications for the analysis files to be compared across cases. Add here more entries as needed.
FILE_SPECS = {
    "investment_capacity": {
        "filename": "investment_capacity.xlsx",
        "sheet": "Summary",
        "keys": ["asset"],
        "values": ["investment_in_year", "total"],
        "node_source": "asset",
    },
    "total_generation_mix": {
        "filename": "total_generation_mix.xlsx",
        "sheet": "All nodes",
        "keys": ["from_asset", "to_asset"],
        "values": ["Total_Flow"],
        "node_source": "Node",
    },
    "total_endogenous_flex_demand": {
        "filename": "total_endogenous_flex_demand.xlsx",
        "sheet": "All nodes",
        "keys": ["from_asset", "to_asset"],
        "values": ["Total_Flow"],
        "node_source": "Node",
    },
    "hydrogen_production": {
        "filename": "hydrogen_production.xlsx",
        "sheet": "Hydrogen_Production",
        "keys": ["technology"],
        "values": ["total_production"],
        "node_source": "country",
    },
    "hydrogen_consumption": {
        "filename": "hydrogen_consumption.xlsx",
        "sheet": "Hydrogen_Consumption",
        "keys": ["from_asset", "to_asset", "use_type"],
        "values": ["total_consumption"],
        "node_source": "country",
    },
}


def _case_path(folder: str | Path) -> Path:
    path = Path(folder)
    return path if path.is_absolute() else REPO_ROOT / path


def load_case_file(case_label: str, case_folder: str | Path, file_key: str) -> pd.DataFrame | None:
    """Read one analysis workbook for one case; return None if it is missing."""
    spec = FILE_SPECS[file_key]
    path = _case_path(case_folder) / "analysis" / spec["filename"]
    if not path.is_file():
        print(f"Warning: {path} not found; skipping case '{case_label}' for {file_key}.")
        return None

    df = pd.read_excel(path, sheet_name=spec["sheet"])
    required = set(spec["keys"]) | set(spec["values"]) | {spec["node_source"]}
    missing = required - set(df.columns)
    if missing:
        raise ValueError(f"{path} is missing columns: {sorted(missing)}")

    out = df[spec["keys"]].copy()
    for column in spec["values"]:
        out[column] = pd.to_numeric(df[column], errors="coerce").fillna(0.0)
    out.insert(0, "Node", df[spec["node_source"]].astype(str).str[:3])
    out.insert(0, "case", case_label)
    return out


def compare_file(cases: dict[str, str | Path], file_key: str) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Return (detailed, per-Node totals) long tables for one file across cases."""
    spec = FILE_SPECS[file_key]
    frames = [
        df for label, folder in cases.items()
        if (df := load_case_file(label, folder, file_key)) is not None
    ]
    columns = ["case", "Node", *spec["keys"], *spec["values"]]
    if not frames:
        empty = pd.DataFrame(columns=columns)
        return empty, pd.DataFrame(columns=["case", "Node", *spec["values"]])

    detailed = pd.concat(frames, ignore_index=True)[columns]
    # Categorical keeps cases in the configured order when sorting.
    detailed["case"] = pd.Categorical(detailed["case"], categories=list(cases), ordered=True)
    detailed = detailed.sort_values(["Node", *spec["keys"], "case"], ignore_index=True)

    by_node = (
        detailed.groupby(["case", "Node"], observed=True, as_index=False)[spec["values"]]
        .sum()
        .sort_values(["Node", "case"], ignore_index=True)
    )
    detailed["case"] = detailed["case"].astype(str)
    by_node["case"] = by_node["case"].astype(str)
    return detailed, by_node


def export_comparison(
    cases: dict[str, str | Path],
    files: list[str] | None = None,
    output_path: str | Path = "output/case_comparison.xlsx",
) -> dict[str, pd.DataFrame]:
    """Write one workbook with a detailed and a per-Node sheet per compared file."""
    files = list(FILE_SPECS) if files is None else files
    output = _case_path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)

    tables: dict[str, pd.DataFrame] = {}
    for file_key in files:
        detailed, by_node = compare_file(cases, file_key)
        tables[file_key[:31]] = detailed
        tables[f"{file_key}_by_node"[:31]] = by_node

    with pd.ExcelWriter(output, engine="xlsxwriter") as writer:
        for sheet_name, table in tables.items():
            table.to_excel(writer, sheet_name=sheet_name, index=False)

    print(f"Comparison written to {output}")
    return tables

# Define the cases for the comparison here, and which files should be compared across these cases.
def main() -> None:
    cases = {
        "fix_inv_2040": "tulipa_output/tulipa_output_prices_2040_fix_inv",
        "updated_2040": "tulipa_output/Updated_tulipa_version_2040/tulipa_output_prices_north_sea_2026_de_fixed_investment",
    }
    files = [
        "investment_capacity",
        "total_generation_mix",
        "total_endogenous_flex_demand",
        "hydrogen_production",
    ]
    export_comparison(cases, files, output_path="output/case_comparison.xlsx")


if __name__ == "__main__":
    main()
