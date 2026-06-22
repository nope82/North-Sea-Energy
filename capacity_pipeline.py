import pandas as pd
import openpyxl
from pathlib import Path
import re
from typing import List, Tuple, Optional
from functions import load_templates

# UNITS FROM TYNDP-26 SOURCE INSTALLED CAP are in in GW_e, need to consider if to transform to MW_e or keep in GW_e for Tulipa. For now, keep in GW_e.
# ============================================================================
# PHASE 1: Data Discovery & Parsing
# ============================================================================

def validate_data_path(year: int, weather_scenario: str) -> Path:
    """
    Validate that the required data folder structure exists.
    
    Args:
        year: Year (2030, 2035, 2040, 2050)
        weather_scenario: Weather scenario code (e.g., "003", "021"" , etc.)
    
    Returns:
        Path to the weather scenario folder if valid
    
    Raises:
        FileNotFoundError: If the path doesn't exist
        ValueError: If the input is invalid
    """
    # Validate year
    valid_years = [2030, 2035, 2040, 2050]
    if year not in valid_years:
        raise ValueError(f"Year must be one of {valid_years}, got {year}")
    
    # Build path of the data folder structure
    base_data_path = Path(__file__).parent / "data" / "NT+_TimeSeriesDashboard" / "NT+_TimeSeriesDashboard"
    year_path = base_data_path / str(year)
    
    if not year_path.exists():
        raise FileNotFoundError(f"Year folder not found: {year_path}")
    
    # Handle weather scenario formatting (e.g., 3 -> "003", "003" -> "003")
    if isinstance(weather_scenario, int):
        scenario_formatted = f"{weather_scenario:03d}"
    else:
        scenario_formatted = str(weather_scenario).zfill(3)
    
    scenario_folder_name = f"Weather scenario {scenario_formatted}"
    scenario_path = year_path / scenario_folder_name
    
    if not scenario_path.exists():
        raise FileNotFoundError(
            f"Weather scenario folder not found: {scenario_path}\n"
            f"Available scenarios in {year_path.name}:\n"
            f"{get_available_weather_scenarios(year)}"
        )
    
    return scenario_path


def get_available_years() -> List[int]:
    """
    Get list of available years in the data folder.
    
    Returns:
        List of available years
    """
    base_data_path = Path(__file__).parent / "data" / "NT+_TimeSeriesDashboard" / "NT+_TimeSeriesDashboard"
    
    if not base_data_path.exists():
        return []
    
    years = []
    for folder in base_data_path.iterdir():
        if folder.is_dir() and folder.name.isdigit():
            years.append(int(folder.name))
    
    return sorted(years)


def get_available_weather_scenarios(year: int) -> List[str]:
    """
    Get list of available weather scenarios for a given year.
    
    Args:
        year: Year (2030, 2040, 2050)
    
    Returns:
        List of available weather scenario codes (e.g., ["003", "004", "005"])
    """
    year_path = Path(__file__).parent / "data" / "NT+_TimeSeriesDashboard" / "NT+_TimeSeriesDashboard" / str(year)
    
    if not year_path.exists():
        return []
    
    scenarios = []
    for folder in year_path.iterdir():
        if folder.is_dir() and folder.name.startswith("Weather scenario"):
            # Extract scenario code from folder name
            match = re.search(r"(\d{3})", folder.name)
            if match:
                scenarios.append(match.group(1))
    
    return sorted(scenarios)


def find_xlsx_files(year: int, weather_scenario: str) -> List[Tuple[Path, str]]:
    """
    Find all .xlsx files in the weather scenario folder and extract country codes.
    
    Args:
        year: Year (2030, 2035,2040, 2050)
        weather_scenario: Weather scenario code (e.g., "003")
    
    Returns:
        List of tuples: (filepath, country_code)
        Example: (Path("...AT_TimeSeriesDashboard...xlsx"), "AT")
    
    Raises:
        FileNotFoundError: If the folder doesn't exist
    """
    scenario_path = validate_data_path(year, weather_scenario)
    
    xlsx_files = []
    for filepath in scenario_path.glob("*.xlsx"):
        # Extract country code from filename
        # Expected pattern: {COUNTRY_CODE}_TimeSeriesDashboard_...
        country_code = filepath.stem.split("_")[0]
        xlsx_files.append((filepath, country_code))
    
    if not xlsx_files:
        raise FileNotFoundError(
            f"No .xlsx files found in: {scenario_path}"
        )
    
    return sorted(xlsx_files, key=lambda x: x[1])  # Sort by country code


# ============================================================================
# PHASE 2: Data Extraction & Transformation
# ============================================================================

def extract_installed_capacity(filepath: Path) -> pd.DataFrame:
    """
    Extract the "Installed Capacity" sheet from an .xlsx file.
    
    Args:
        filepath: Path to the .xlsx file
    
    Returns:
        DataFrame with technologies as rows and capacity columns
    
    Raises:
        FileNotFoundError: If file doesn't exist
        KeyError: If "Installed Capacity" sheet doesn't exist
    """
    if not filepath.exists():
        raise FileNotFoundError(f"File not found: {filepath}")
    
    # Read the "Installed Capacity" sheet
    try:
        df = pd.read_excel(filepath, sheet_name="Installed Capacity", engine="openpyxl")
    except ValueError as e:
        raise KeyError(
            f"Sheet 'Installed Capacity' not found in {filepath.name}\n"
            f"Available sheets: {pd.ExcelFile(filepath).sheet_names}"
        )
    
    # Validate that at least one of the required columns exists
    electricity_capacity_columns = ["E-Market", "Prosumer", "Offshore"]
    available_capacity_cols = [col for col in electricity_capacity_columns if col in df.columns]
    
    if not available_capacity_cols:
        raise ValueError(
            f"No electricity capacity columns found in {filepath.name}\n"
            f"Expected at least one of: {electricity_capacity_columns}\n"
            f"Available columns: {list(df.columns)}"
        )
    
    return df


def clean_technology_name(tech_name: str) -> str:
    """
    Clean technology name by removing units in brackets.
    
    Args:
        tech_name: Raw technology name (e.g., "Wind Offshore [GW_e]")
    
    Returns:
        Cleaned technology name (e.g., "Wind Offshore")
    """
    # Remove text in brackets (units, etc.)
    cleaned = re.sub(r'\s*\[.*?\]\s*', '', str(tech_name))
    # Remove extra whitespace
    cleaned = cleaned.strip()
    return cleaned


def aggregate_capacity(df_installed: pd.DataFrame, country_code: str) -> pd.DataFrame:
    """
    Aggregate capacity across columns and create asset names.
    
    The function:
    1. Identifies electricity capacity columns (E-Market, Prosumer, Offshore)
    2. Sums capacity across these columns (excludes H2 zones)
    3. Extracts technology names and cleans them (removes units)
    4. Creates asset names as {country}_{technology}
    
    Args:
        df_installed: DataFrame from extract_installed_capacity()
        country_code: Country code (e.g., "AT", "DE")
    
    Returns:
        DataFrame with columns: asset, capacity
    """
    df = df_installed.copy()
    
    # Define electricity capacity columns to sum
    electricity_cols = ["E-Market", "Prosumer", "Offshore"]
    
    # Find which electricity columns actually exist in this data
    cols_to_sum = [col for col in electricity_cols if col in df.columns]
    
    if not cols_to_sum:
        raise ValueError(f"No electricity capacity columns found in DataFrame")
    
    # Extract the Name column (first column) which contains technology names
    if "Name" not in df.columns:
        raise ValueError("'Name' column not found in DataFrame")
    
    result_data = []
    battery_volume_energy = None
    h2f_storage_energy = None
    
    for idx, row in df.iterrows():
        tech_name = str(row["Name"])
        
        # Skip header rows (containing zone names)
        if tech_name.lower() == "zone":
            continue
        if pd.isna(tech_name) or tech_name.strip() == "":
            continue
        
        tech_lower = tech_name.lower()
        
        # Capture storage energy values and skip volume/storage-only rows
        if "li-ion battery volume" in tech_lower:
            battery_volume_energy = sum(
                float(val)
                for col, val in row.items()
                if col != "Name" and pd.notna(val)
                for _ in [1]
                if isinstance(val, (int, float)) or str(val).replace('.', '', 1).isdigit()
            )
            continue
        if tech_lower == "h2f storage" or tech_lower.startswith("h2f storage ["):
            h2f_storage_energy = sum(
                float(val)
                for col, val in row.items()
                if col != "Name" and pd.notna(val)
                for _ in [1]
                if isinstance(val, (int, float)) or str(val).replace('.', '', 1).isdigit()
            )
            continue
        
        # Sum capacity across electricity columns
        total_capacity = 0.0
        for col in cols_to_sum:
            val = row[col]
            if pd.notna(val):
                try:
                    total_capacity += float(val)
                except (ValueError, TypeError):
                    pass
        
        # Clean technology name (remove units in brackets)
        clean_tech = clean_technology_name(tech_name)
        
        # Create asset name
        asset_name = f"{country_code}_{clean_tech}"
        
        result_data.append({
            "asset": asset_name,
            "capacity": total_capacity,
            "capacity_storage_energy": None
        })
    
    # Assign storage energy to matching capacity rows
    for row in result_data:
        if battery_volume_energy is not None and row["asset"].endswith("Li-Ion Battery Capacity"):
            row["capacity_storage_energy"] = battery_volume_energy
        if h2f_storage_energy is not None and (
            row["asset"].endswith("H2f Storage Injection Capacity") or
            row["asset"].endswith("H2f Storage Withdrawal Capacity")
        ):
            row["capacity_storage_energy"] = h2f_storage_energy
    
    result_df = pd.DataFrame(result_data)
    return result_df


# ============================================================================
# PHASE 3: Main Pipeline
# ============================================================================

def process_installed_capacity(year: int, weather_scenario: str) -> pd.DataFrame:
    """
    Main pipeline function: extract and aggregate installed capacity data.
    
    Args:
        year: Year (2030, 2040, 2050)
        weather_scenario: Weather scenario code (e.g., "003" or 3)
    
    Returns:
        DataFrame with columns: asset, capacity, year, weather_scenario
    """
    # Normalize weather_scenario to 3-digit string
    if isinstance(weather_scenario, int):
        scenario_str = f"{weather_scenario:03d}"
    else:
        scenario_str = str(weather_scenario).zfill(3)
    
    print(f"\nProcessing installed capacity for year {year}, weather scenario {scenario_str}...")
    
    # Get list of .xlsx files for this year/scenario combination
    xlsx_files = find_xlsx_files(year, scenario_str)
    print(f"Found {len(xlsx_files)} country files")
    
    # Process each file and aggregate results
    all_results = []
    
    for filepath, country_code in xlsx_files:
        try:
            print(f"  Processing {country_code}: {filepath.name}")
            
            # Extract installed capacity sheet
            df_capacity = extract_installed_capacity(filepath)
            
            # Aggregate capacity for this country
            df_aggregated = aggregate_capacity(df_capacity, country_code)
            
            # Add year and weather scenario columns
            df_aggregated["year"] = year
            df_aggregated["weather_scenario"] = scenario_str

            # Add inferred type column (based on technology part of asset)
            def _infer_from_asset(asset_name):
                parts = str(asset_name).split("_", 1)
                tech = parts[1] if len(parts) > 1 else parts[0]
                return infer_capacity_asset_type(tech)

            df_aggregated["type"] = df_aggregated["asset"].apply(_infer_from_asset)

            all_results.append(df_aggregated)
            
        except Exception as e:
            print(f"    WARNING: Error processing {filepath.name}: {str(e)}")
            continue
    
    # Combine all results
    if not all_results:
        raise RuntimeError(
            f"No data could be extracted from any files for year {year}, "
            f"scenario {scenario_str}"
        )
    
    df_final = pd.concat(all_results, ignore_index=True)
    
    # Ensure correct column order (include inferred type and storage energy)
    df_final = df_final[["asset", "capacity", "capacity_storage_energy", "year", "weather_scenario", "type"]]
    
    print(f"\nCompleted: {len(df_final)} assets extracted")
    print(f"DataFrame shape: {df_final.shape}")
    
    return df_final


def build_template_frames(df_final: pd.DataFrame, template_json: str = "input-schemas-v0.22.0.json") -> dict:
    """
    Build Tulipa template frames from df_final using schema templates.

    Args:
        df_final: DataFrame returned by process_installed_capacity()
        template_json: Path to the template JSON schema file

    Returns:
        Dict with keys 'asset', 'asset_both', 'asset_commission'
    """
    templates = load_templates(template_json)

    required_tables = ["asset", "asset_both", "asset_commission"]
    missing = [table for table in required_tables if table not in templates]
    if missing:
        raise KeyError(f"Missing required template tables: {missing}")

    df_asset = df_final[["asset", "type", "capacity", "capacity_storage_energy"]].copy()
    df_asset = df_asset.drop_duplicates().reset_index(drop=True)

    df_asset_both = df_final[["asset", "year", "capacity", "type"]].copy().drop_duplicates().reset_index(drop=True)
    df_asset_both = df_asset_both.rename(columns={"year": "commission_year"})
    df_asset_both["milestone_year"] = df_asset_both["commission_year"]
    df_asset_both["initial_units"] = (df_asset_both["capacity"] > 0).astype(int)
    df_asset_both["initial_storage_units"] = (df_asset_both["type"] == "storage").astype(int)

    df_asset_commission = df_final[["asset", "year"]].copy().drop_duplicates().reset_index(drop=True)
    df_asset_commission = df_asset_commission.rename(columns={"year": "commission_year"})

    def _align_to_template(source: pd.DataFrame, template: pd.DataFrame) -> pd.DataFrame:
        result = pd.DataFrame(index=range(len(source)), columns=template.columns)
        for col in template.columns:
            if col in source.columns:
                result[col] = source[col].astype(template[col].dtype, errors="ignore")
            else:
                result[col] = pd.NA
        return result

    return {
        "asset": _align_to_template(df_asset, templates["asset"]),
        "asset_both": _align_to_template(df_asset_both, templates["asset_both"]),
        "asset_commission": _align_to_template(df_asset_commission, templates["asset_commission"]),
    }


# ============================================================================
# Utility Functions
# ============================================================================

def get_pipeline_info():
    """Print available years and scenarios for the pipeline."""
    print("\n" + "=" * 70)
    print("INSTALLED CAPACITY PIPELINE - Available Data")
    print("=" * 70)
    
    available_years = get_available_years()
    
    if not available_years:
        print("No data found in the data folder.")
        return
    
    for year in available_years:
        scenarios = get_available_weather_scenarios(year)
        print(f"\nYear {year}:")
        if scenarios:
            print(f"  Weather scenarios: {', '.join(scenarios)}")
        else:
            print(f"  No weather scenarios found")


def infer_capacity_asset_type(asset_name: str) -> str:
    """
    Infer Tulipa asset type from asset identifier text.
    Rules:
      - contains Battery/Batteries or Pump Storage or Storage -> storage
      - contains Electrolyser -> conversion
      - otherwise -> producer
    """
    name = str(asset_name).upper()
    if ("BATTERY" in name) or ("BATTERIES" in name) or ("PUMP STORAGE" in name) or ("PUMP_STORAGE" in name) or ("H2_STORAGE" in name) or ("STORAGE" in name) or ("RESERVOIR" in name):
        return "storage"
    if ("ELECTROLYSER" in name) or ("ELECTROLYZER" in name) or ("HYDROGEN_CCGT" in name) or ("HYDROGEN_FUEL_CELL" in name):
        return "conversion"
    return "producer"


if __name__ == "__main__":
    # Example usage:
    # df = process_installed_capacity(2030, "003")
    # print(df.head(10))
    
    get_pipeline_info()
