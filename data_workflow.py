import argparse
from pathlib import Path
from capacity_pipeline import process_installed_capacity, build_template_frames

# -----------------------------------
# CONFIGURATION
# -----------------------------------
YEAR = 2030
WEATHER_SCENARIO = "003"
DEFAULT_TEMPLATE_JSON = "input-schemas-v0.22.0.json"  # Table Schemas for Tulipa templates
DEFAULT_OUTPUT_DIR = "output"                         # Make sure there is an output directory for generating the Tulipa CSVs

# -----------------------------------
# MAIN WORKFLOW
# -----------------------------------

def export_frames_to_csv(frames: dict, output_dir: Path) -> None:
    """Export Tulipa template frames to CSV files in the output directory."""
    output_dir.mkdir(parents=True, exist_ok=True)

    for table_name, df in frames.items():
        csv_path = output_dir / f"{table_name}.csv"
        df.to_csv(csv_path, index=False)
        print(f"Exported {table_name} to {csv_path}")

# Installed capacity pipeline workflow
def run_capacity_pipeline(year: int, weather_scenario: str, template_json: str, output_dir: Path) -> dict:
    """Run the installed-capacity pipeline and return generated Tulipa frames."""
    print(f"Running pipeline for year={year}, weather_scenario={weather_scenario}")

    installed_capacities = process_installed_capacity(year=year, weather_scenario=weather_scenario)
    installed_csv = output_dir / f"installed_capacities_{year}_{str(weather_scenario).zfill(3)}.csv"
    output_dir.mkdir(parents=True, exist_ok=True)
    installed_capacities.to_csv(installed_csv, index=False)
    print(f"Saved installed capacity source file to {installed_csv}")

    template_frames = build_template_frames(installed_capacities, template_json)
    export_frames_to_csv(template_frames, output_dir)

    return template_frames


if __name__ == "__main__":
    output_dir = Path(DEFAULT_OUTPUT_DIR)
    run_capacity_pipeline(
        year=YEAR,
        weather_scenario=WEATHER_SCENARIO,
        template_json=DEFAULT_TEMPLATE_JSON,
        output_dir=output_dir,
    )
