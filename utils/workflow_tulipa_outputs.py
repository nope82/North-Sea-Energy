"""File to analyse the outputs of Tulipa in a format to easily compare the outputs with COMPETES."""
import pandas as pd
import os
import numpy as np
from pathlib import Path
from typing import List
import matplotlib.pyplot as plt

# Make sure the default outputs folder and input folder are correlated (i.e. the inputs are the ones used to get the Tulipa results of the outputs folder analysed):
DEFAULT_OUTPUTS_FOLDER = os.getenv(
    "TULIPA_OUTPUTS_FOLDER",
    str(Path("tulipa_output") / "tulipa_output_prices_north_sea_2026_2050de_fixed_investment"),
)
DEFAULT_INPUT_FOLDER = os.getenv("TULIPA_INPUT_FOLDER", "tulipa_output/tulipa_output_prices_north_sea_2026_2050de_fixed_investment/tulipa_input_north_sea_2026_2050_de")

# Functions for reading Tulipa output files and resolving paths -----------------------------------------------------------------------------------------------------
def _resolve_outputs_folder(outputs_folder: str | os.PathLike[str]) -> Path:
    """Return an existing Tulipa output directory from an absolute or relative path."""
    folder = Path(outputs_folder)
    if not folder.is_absolute():
        folder = Path.cwd() / folder
    if not folder.is_dir():
        raise FileNotFoundError(f"Tulipa output directory does not exist: {folder}")
    return folder


def _resolve_input_path(
    outputs_folder: str | os.PathLike[str], input_filename: str | os.PathLike[str]
) -> Path:
    """Return a required CSV path inside the selected Tulipa output directory."""
    input_path = _resolve_outputs_folder(outputs_folder) / input_filename
    if not input_path.is_file():
        raise FileNotFoundError(f"Tulipa output CSV does not exist: {input_path}")
    return input_path


def _resolve_input_data_path(
    input_folder: str | os.PathLike[str], input_filename: str | os.PathLike[str]
) -> Path:
    """Return a required CSV path inside a Tulipa input directory."""
    folder = Path(input_folder)
    if not folder.is_absolute():
        folder = Path.cwd() / folder
    if not folder.is_dir():
        raise FileNotFoundError(f"Tulipa input directory does not exist: {folder}")

    input_path = folder / input_filename
    if not input_path.is_file():
        raise FileNotFoundError(f"Tulipa input CSV does not exist: {input_path}")
    return input_path


def _resolve_report_path(
    outputs_folder: str | os.PathLike[str], output_filename: str | os.PathLike[str]
) -> Path:
    """Place bare report names in the selected output directory's analysis folder."""
    report_path = Path(output_filename)
    if report_path.is_absolute():
        report_path.parent.mkdir(parents=True, exist_ok=True)
        return report_path

    report_folder = _resolve_outputs_folder(outputs_folder) / "analysis"
    report_folder.mkdir(parents=True, exist_ok=True)
    return report_folder / report_path

def expand_time_blocks(df: pd.DataFrame) -> pd.DataFrame:
    """Expand rows where time_block_start != time_block_end into one row per hour."""
    mask_multi = df["time_block_start"] != df["time_block_end"]
    df_single = df[~mask_multi].copy()
    df_multi = df[mask_multi].copy()

    if df_multi.empty:
        return df_single

    expanded = []
    for _, row in df_multi.iterrows():
        for hour in range(int(row["time_block_start"]), int(row["time_block_end"]) + 1):
            new_row = row.copy()
            new_row["time_block_start"] = hour
            new_row["time_block_end"] = hour
            expanded.append(new_row)

    df_expanded = pd.DataFrame(expanded)
    return pd.concat([df_single, df_expanded], ignore_index=True)

#E-Balance Supply-Demand flows:
def export_e_balance_to_excel(
    input_filename,
    output_filename,
    countries=None,
    outputs_folder=DEFAULT_OUTPUTS_FOLDER,
    drop_zero_flows = True,
):
    """
    Export selected countries from a long-format CSV into a multi-sheet Excel file.

    Parameters
    ----------
    input_filename : str
        Name of the input CSV file (located in outputs_folder).
    output_filename : str
        Name of the output Excel file to create.
    countries : list[str] or None, optional
        List of country codes to export (e.g. ["AUS", "NED"]).
        If None, all countries found in the file are exported.
    outputs_folder : str, optional
        Folder where the input CSV is located. Defaults to the configured Tulipa
        scenario directory; bare report names are written to its analysis folder.
    """

    input_path = _resolve_input_path(outputs_folder, input_filename)

    # Read data
    df = pd.read_csv(input_path)

    # Expand multi-hour blocks into hourly rows
    df = expand_time_blocks(df)

    # Electricity balance only:
    df =df[df["from_asset"].str.contains("_E_Demand", regex=False) | df["to_asset"].str.contains("_E_Demand", regex=False)]
  
    # Extract country code
    df["from_node"] = df["from_asset"].str[:3]
    df["to_node"] = df["to_asset"].str[:3]

    # Create asset-pair identifier
    df["Flow"] = df["from_asset"] + " → " + df["to_asset"]

    if drop_zero_flows:
        zero_flows = (df.groupby("Flow")["solution"].apply(lambda s: (s == 0).all()))
        flow_to_drop = zero_flows[zero_flows].index
        df =df[~df["Flow"].isin(flow_to_drop)]

    df = pd.concat([df.assign(Node=df["from_node"]),
                    df.assign(Node=df["to_node"])], ignore_index=True,)
    
    df = df.drop_duplicates(subset=["from_asset","to_asset","time_block_start","solution","Node"])
    # Filter countries if requested

    if countries is not None:
        df = df[df["Node"].isin(countries)]

    # Write output
    with pd.ExcelWriter(_resolve_report_path(outputs_folder, output_filename), engine="xlsxwriter") as writer:
        for country, df_c in df.groupby("Node"):

            # Pivot the data for a "wide" format:
            wide = (
                df_c.pivot(
                    index="time_block_start",          # rows = hours
                    columns="Flow",  # columns = asset pairs
                    values="solution",
                )
                .sort_index()
            )

    # Identify trade flows (E-demand to E-demand across nodes)
            trade_mask = (df_c["from_asset"].str.contains("_E_Demand", regex=False) & df_c["to_asset"].str.contains("_E_Demand", regex=False) & (df_c["from_node"] != df_c["to_node"]))
            df_trade = df_c[trade_mask].copy()

    # Import / Export contribution per row
            def trade_contribution(row, country):
                v = row["solution"]

                if row["to_node"] == country:
        # Flow INTO node
                    return (max(v, 0),max(-v, 0),)
                else:
        # Flow OUT of node
                    return (max(-v, 0),max(v, 0),)

            if not df_trade.empty:
                contrib = df_trade.apply(lambda r: trade_contribution(r, country), axis=1, result_type="expand",)
                contrib.columns = ["Import", "Export"]
                df_trade = pd.concat([df_trade, contrib], axis=1)

                trade_agg = (df_trade.groupby("time_block_start")[["Import", "Export"]].sum())
            else:
                trade_agg = pd.DataFrame(0, index=wide.index, columns=["Import", "Export"],)

    # Align indices and append
            wide = wide.join(trade_agg, how="left").fillna(0)
    # Prepare to excel        
            wide.to_excel(writer, sheet_name=country)

    print(f"Export completed: {_resolve_report_path(outputs_folder, output_filename)}")

#H-Balance Supply-Demand flows:
def export_h_balance_to_excel(
    input_filename,
    output_filename,
    countries=None,
    outputs_folder=DEFAULT_OUTPUTS_FOLDER,
    drop_zero_flows = True,
):
    """
    Export selected countries from a long-format CSV into a multi-sheet Excel file.

    Parameters
    ----------
    input_filename : str
        Name of the input CSV file (located in outputs_folder).
    output_filename : str
        Name of the output Excel file to create.
    countries : list[str] or None, optional
        List of country codes to export (e.g. ["AUS", "NED"]).
        If None, all countries found in the file are exported.
    outputs_folder : str, optional
        Folder where the input CSV is located. Defaults to the configured Tulipa
        scenario directory; bare report names are written to its analysis folder.
    """

    input_path = _resolve_input_path(outputs_folder, input_filename)

    # Read data
    df = pd.read_csv(input_path)

    # Expand multi-hour blocks into hourly rows
    df = expand_time_blocks(df)

    # Hydrogen balance only:
    df =df[df["from_asset"].str.contains("_H_Demand", regex=False) | df["to_asset"].str.contains("_H_Demand", regex=False)]
  
    # Extract country code
    df["from_node"] = df["from_asset"].str[:3]
    df["to_node"] = df["to_asset"].str[:3]

    # Create asset-pair identifier
    df["Flow"] = df["from_asset"] + " → " + df["to_asset"]

    if drop_zero_flows:
        zero_flows = (df.groupby("Flow")["solution"].apply(lambda s: (s == 0).all()))
        flow_to_drop = zero_flows[zero_flows].index
        df =df[~df["Flow"].isin(flow_to_drop)]

    df = pd.concat([df.assign(Node=df["from_node"]),
                    df.assign(Node=df["to_node"])], ignore_index=True,)
    
    df = df.drop_duplicates(subset=["from_asset","to_asset","time_block_start","solution","Node"])
    # Filter countries if requested

    if countries is not None:
        df = df[df["Node"].isin(countries)]

    # Write output
    with pd.ExcelWriter(_resolve_report_path(outputs_folder, output_filename), engine="xlsxwriter") as writer:
        for country, df_c in df.groupby("Node"):

            # Pivot the data for a "wide" format:
            wide = (
                df_c.pivot(
                    index="time_block_start",          # rows = hours
                    columns="Flow",  # columns = asset pairs
                    values="solution",
                )
                .sort_index()
            )

    # Identify trade flows (H-demand to H-demand across nodes)
            trade_mask = (df_c["from_asset"].str.contains("_H_Demand", regex=False) & df_c["to_asset"].str.contains("_H_Demand", regex=False) & (df_c["from_node"] != df_c["to_node"]))
            df_trade = df_c[trade_mask].copy()

    # Import / Export contribution per row
            def trade_contribution(row, country):
                v = row["solution"]

                if row["to_node"] == country:
        # Flow INTO node
                    return (max(v, 0),max(-v, 0),)
                else:
        # Flow OUT of node
                    return (max(-v, 0),max(v, 0),)

            if not df_trade.empty:
                contrib = df_trade.apply(lambda r: trade_contribution(r, country), axis=1, result_type="expand",)
                contrib.columns = ["Import", "Export"]
                df_trade = pd.concat([df_trade, contrib], axis=1)

                trade_agg = (df_trade.groupby("time_block_start")[["Import", "Export"]].sum())
            else:
                trade_agg = pd.DataFrame(0, index=wide.index, columns=["Import", "Export"],)

    # Align indices and append
            wide = wide.join(trade_agg, how="left").fillna(0)
    # Prepare to excel        
            wide.to_excel(writer, sheet_name=country)

    print(f"Export completed: {_resolve_report_path(outputs_folder, output_filename)}")

#Balance Supply-Demand flows:
def export_countries_to_excel(
    input_filename,
    output_filename,
    countries=None,
    outputs_folder=DEFAULT_OUTPUTS_FOLDER,
    drop_zero_flows = False,
):
    """
    Export selected countries from a long-format CSV into a multi-sheet Excel file.

    Parameters
    ----------
    input_filename : str
        Name of the input CSV file (located in outputs_folder).
    output_filename : str
        Name of the output Excel file to create.
    countries : list[str] or None, optional
        List of country codes to export (e.g. ["AUS", "NED"]).
        If None, all countries found in the file are exported.
    outputs_folder : str, optional
        Folder where the input CSV is located. Defaults to the configured Tulipa
        scenario directory; bare report names are written to its analysis folder.
    """

    input_path = _resolve_input_path(outputs_folder, input_filename)

    # Read data
    df = pd.read_csv(input_path)

    # Expand multi-hour blocks into hourly rows
    df = expand_time_blocks(df)

    # Extract country code
    df["from_node"] = df["from_asset"].str[:3]
    df["to_node"] = df["to_asset"].str[:3]

    # Create asset-pair identifier
    df["Flow"] = df["from_asset"] + " → " + df["to_asset"]

    if drop_zero_flows:
        zero_flows = (df.groupby("Flow")["solution"].apply(lambda s: (s == 0).all()))
        flow_to_drop = zero_flows[zero_flows].index
        df =df[~df["Flow"].isin(flow_to_drop)]

    df = pd.concat([df.assign(Node=df["from_node"]),
                    df.assign(Node=df["to_node"])], ignore_index=True,)
    
    df = df.drop_duplicates(subset=["from_asset","to_asset","time_block_start","solution","Node"])
    # Filter countries if requested

    if countries is not None:
        df = df[df["Node"].isin(countries)]

    # Write output
    with pd.ExcelWriter(_resolve_report_path(outputs_folder, output_filename), engine="xlsxwriter") as writer:
        for country, df_c in df.groupby("Node"):

            # Pivot the data for a "wide" format:
            wide = (
                df_c.pivot(
                    index="time_block_start",          # rows = hours
                    columns="Flow",  # columns = asset pairs
                    values="solution",
                )
                .sort_index()
            )

            wide.to_excel(writer, sheet_name=country)

    print(f"Export completed: {_resolve_report_path(outputs_folder, output_filename)}")

# Prices
def export_countries_prices(
    input_filename,
    output_filename,
    outputs_folder=DEFAULT_OUTPUTS_FOLDER,
):
    """
    Export selected countries from a long-format CSV into a multi-sheet Excel file.

    Parameters
    ----------
    input_filename : str
        Name of the input CSV file (located in outputs_folder).
    output_filename : str
        Name of the output Excel file to create.
    countries : list[str] or None, optional
        List of country codes to export (e.g. ["AUS", "NED"]).
        If None, all countries found in the file are exported.
    outputs_folder : str, optional
        Folder where the input CSV is located. Defaults to the configured Tulipa
        scenario directory; bare report names are written to its analysis folder.
    """

    input_path = _resolve_input_path(outputs_folder, input_filename)

    # Read data
    df = pd.read_csv(input_path)

    # Expand multi-hour blocks into hourly rows, dividing price by block duration
    mask_multi = df["time_block_start"] != df["time_block_end"]
    df.loc[mask_multi, "dual_balance_consumer"] = (
        df.loc[mask_multi, "dual_balance_consumer"] /
        (df.loc[mask_multi, "time_block_end"] - df.loc[mask_multi, "time_block_start"] + 1)
    )
    df = expand_time_blocks(df)  # expand rows (repeats already-divided value per hour)

    # Rename time_block_start to Hour for clarity 
    df = df.rename(columns={"time_block_start": "Hour"}) 
    # Pivot: rows = Hour, columns = asset, values = price 
    wide = df.pivot_table(index="Hour", columns="asset", values="dual_balance_consumer", aggfunc="first") # safe because each (Hour, asset) pair has one value ) 
    # Reset index so Hour becomes a column 
    wide = wide.reset_index() 
    # Export to CSV 
    report_path = _resolve_report_path(outputs_folder, output_filename)
    wide.to_excel(report_path, index=False) 
    print(f"Export completed: {report_path}")


def summarize_var_assets_investment(
    input_filename: str,
    output_filename: str | None = None,
    outputs_folder: str = DEFAULT_OUTPUTS_FOLDER,
    input_folder: str = DEFAULT_INPUT_FOLDER,
    assets_input_filename: str = "asset-both.csv",
    export_excel: bool = False,
) -> pd.DataFrame:
    """
    Load var_assets_investment.csv and summarize investment data per asset.

    Initial units are loaded from asset-both.csv. The returned dataframe contains
    [asset, capacity, initial_units, initial_capacity, solution,
    investment_in_year, total].
    """

    input_path = _resolve_input_path(outputs_folder, input_filename)

    df = pd.read_csv(input_path)

    required_columns = {'asset', 'capacity', 'solution'}
    missing = required_columns - set(df.columns)
    if missing:
        raise ValueError(
            f"Input file must contain columns: {sorted(required_columns)}. Missing: {sorted(missing)}"
        )

    asset_path = _resolve_input_data_path(input_folder, assets_input_filename)
    asset_df = pd.read_csv(asset_path)
    required_asset_columns = {'asset', 'initial_units'}
    missing_asset_columns = required_asset_columns - set(asset_df.columns)
    if missing_asset_columns:
        raise ValueError(
            "Asset input file must contain columns: "
            f"{sorted(required_asset_columns)}. Missing: {sorted(missing_asset_columns)}"
        )

    merge_columns = ['asset']
    if 'milestone_year' in df.columns and 'milestone_year' in asset_df.columns:
        merge_columns.append('milestone_year')

    summary_columns = merge_columns + ['capacity', 'solution']
    summary = df[summary_columns].copy()
    initial_units = asset_df[merge_columns + ['initial_units']].copy()
    summary = summary.merge(initial_units, on=merge_columns, how='left', validate='one_to_one')
    summary['capacity'] = pd.to_numeric(summary['capacity'], errors='coerce')
    summary['solution'] = pd.to_numeric(summary['solution'], errors='coerce')
    summary['initial_units'] = pd.to_numeric(summary['initial_units'], errors='coerce').fillna(0.0)

    summary['initial_capacity'] = summary['capacity'] * summary['initial_units']
    summary['investment_in_year'] = summary['capacity'] * summary['solution']
    summary['total'] = summary['initial_capacity'] + summary['investment_in_year']

    summary = summary[
        ['asset', 'capacity', 'initial_units', 'initial_capacity', 'solution',
         'investment_in_year', 'total']
    ]

    if export_excel:
        if output_filename is None:
            raise ValueError("output_filename must be provided when export_excel=True")
        with pd.ExcelWriter(_resolve_report_path(outputs_folder, output_filename), engine='xlsxwriter') as writer:
            summary.to_excel(writer, index=False, sheet_name='Summary')

    return summary


def summarize_var_assets_investment_energy(
    input_filename: str,
    output_filename: str | None = None,
    outputs_folder: str = DEFAULT_OUTPUTS_FOLDER,
    export_csv: bool = False,
    export_excel: bool = False,
) -> pd.DataFrame:
    """
    Load var_assets_investment_energy.csv and summarize investment energy data per asset.

    The returned dataframe contains the initial and calculated columns:
    [asset, capacity_storage_energy, solution, investment_in_year, total].
    """

    input_path = _resolve_input_path(outputs_folder, input_filename)

    df = pd.read_csv(input_path)

    required_columns = {'asset', 'capacity_storage_energy', 'solution'}
    missing = required_columns - set(df.columns)
    if missing:
        raise ValueError(
            f"Input file must contain columns: {sorted(required_columns)}. Missing: {sorted(missing)}"
        )

    summary = df[['asset', 'capacity_storage_energy', 'solution']].copy()
    summary['capacity_storage_energy'] = pd.to_numeric(summary['capacity_storage_energy'], errors='coerce')
    summary['solution'] = pd.to_numeric(summary['solution'], errors='coerce')

    summary['investment_in_year'] = summary['capacity_storage_energy'] * summary['solution']
    summary['total'] = summary['capacity_storage_energy'] + summary['investment_in_year']

    if export_csv:
        if output_filename is None:
            raise ValueError("output_filename must be provided when export_csv=True")
        summary.to_csv(_resolve_report_path(outputs_folder, output_filename), index=False)

    if export_excel:
        if output_filename is None:
            raise ValueError("output_filename must be provided when export_excel=True")
        with pd.ExcelWriter(_resolve_report_path(outputs_folder, output_filename), engine='xlsxwriter') as writer:
            summary.to_excel(writer, index=False, sheet_name='Summary')

    return summary


def summarize_obj_assets_fixed_cost(
    input_filename: str = 'obj_assets_fixed_cost.csv',
    output_filename: str | None = None,
    outputs_folder: str = DEFAULT_OUTPUTS_FOLDER,
    export_excel: bool = False,
) -> pd.DataFrame:
    """
    Load obj_assets_fixed_cost.csv, summarize fixed_cost by technology category, and optionally export to Excel.

    Categories are assigned by asset substring matching:
      - electric storage: BATTERY, CAES, HYDRO_PS
      - VRE: SUNPV, WINDON, WINDOFF
      - H2 storage: H2 CAVERN
      - P2H2: ALKALINE LARGE SCALE
      - G2H2: SMR CCS
      - Heat boilers: HEAT
      - Dispatchable: everything else
    """

    input_path = _resolve_input_path(outputs_folder, input_filename)

    df = pd.read_csv(input_path)

    required_columns = {'asset', 'fixed_cost'}
    missing = required_columns - set(df.columns)
    if missing:
        raise ValueError(
            f"Input file must contain columns: {sorted(required_columns)}. Missing: {sorted(missing)}"
        )

    df['asset'] = df['asset'].astype(str)
    df['fixed_cost'] = pd.to_numeric(df['fixed_cost'], errors='coerce')

    asset_upper = df['asset'].str.upper()
    df['category'] = 'Dispatchable'
    df.loc[asset_upper.str.contains('BATTERY|CAES|HYDRO_PS', regex=True), 'category'] = 'electric storage'
    df.loc[asset_upper.str.contains('SUNPV|WINDON|WINDOFF', regex=True), 'category'] = 'VRE'
    df.loc[asset_upper.str.contains('H2 CAVERN', regex=False), 'category'] = 'H2 storage'
    df.loc[asset_upper.str.contains('ALKALINE LARGE SCALE', regex=False), 'category'] = 'P2H2'
    df.loc[asset_upper.str.contains('SMR CCS', regex=False), 'category'] = 'G2H2'
    df.loc[asset_upper.str.contains('HEAT', regex=False), 'category'] = 'Heat boilers'

    categories = [
        'electric storage',
        'VRE',
        'H2 storage',
        'P2H2',
        'G2H2',
        'Heat boilers',
        'Dispatchable',
    ]
    df['category'] = pd.Categorical(df['category'], categories=categories, ordered=True)

    summary = (
        df.groupby('category', observed=False, dropna=False, sort=False)['fixed_cost']
        .sum()
        .reset_index()
    )

    if export_excel:
        if output_filename is None:
            raise ValueError("output_filename must be provided when export_excel=True")
        with pd.ExcelWriter(_resolve_report_path(outputs_folder, output_filename), engine='xlsxwriter') as writer:
            summary.to_excel(writer, index=False, sheet_name='Summary')

    return summary


def summarize_obj_assets_investment_cost(
    input_filename: str = 'obj_assets_investment_cost.csv',
    output_filename: str | None = None,
    outputs_folder: str = DEFAULT_OUTPUTS_FOLDER,
    export_excel: bool = False,
) -> pd.DataFrame:
    """
    Load obj_assets_investment_cost.csv, summarize investment_cost by technology category, and optionally export to Excel.

    Categories are assigned by asset substring matching:
      - electric storage: BATTERY, CAES, HYDRO_PS
      - VRE: SUNPV, WINDON, WINDOFF
      - H2 storage: H2 CAVERN
      - P2H2: ALKALINE LARGE SCALE
      - G2H2: SMR CCS
      - Heat boilers: HEAT
      - Dispatchable: everything else
    """

    input_path = _resolve_input_path(outputs_folder, input_filename)

    df = pd.read_csv(input_path)

    required_columns = {'asset', 'investment_cost'}
    missing = required_columns - set(df.columns)
    if missing:
        raise ValueError(
            f"Input file must contain columns: {sorted(required_columns)}. Missing: {sorted(missing)}"
        )

    df['asset'] = df['asset'].astype(str)
    df['investment_cost'] = pd.to_numeric(df['investment_cost'], errors='coerce')

    asset_upper = df['asset'].str.upper()
    df['category'] = 'Dispatchable'
    df.loc[asset_upper.str.contains('BATTERY|CAES|HYDRO_PS', regex=True), 'category'] = 'electric storage'
    df.loc[asset_upper.str.contains('SUNPV|WINDON|WINDOFF', regex=True), 'category'] = 'VRE'
    df.loc[asset_upper.str.contains('H2 CAVERN', regex=False), 'category'] = 'H2 storage'
    df.loc[asset_upper.str.contains('ALKALINE LARGE SCALE', regex=False), 'category'] = 'P2H2'
    df.loc[asset_upper.str.contains('SMR CCS', regex=False), 'category'] = 'G2H2'
    df.loc[asset_upper.str.contains('HEAT', regex=False), 'category'] = 'Heat boilers'

    categories = [
        'electric storage',
        'VRE',
        'H2 storage',
        'P2H2',
        'G2H2',
        'Heat boilers',
        'Dispatchable',
    ]
    df['category'] = pd.Categorical(df['category'], categories=categories, ordered=True)

    summary = (
        df.groupby('category', observed=False, dropna=False, sort=False)['investment_cost']
        .sum()
        .reset_index()
    )

    if export_excel:
        if output_filename is None:
            raise ValueError("output_filename must be provided when export_excel=True")
        with pd.ExcelWriter(_resolve_report_path(outputs_folder, output_filename), engine='xlsxwriter') as writer:
            summary.to_excel(writer, index=False, sheet_name='Summary')

    return summary


def summarize_var_storage_atmosphere(
    input_filename: str = 'var_storage_level_rep_period.csv',
    output_filename: str | None = None,
    outputs_folder: str = DEFAULT_OUTPUTS_FOLDER,
    export_excel: bool = False,
) -> pd.DataFrame:
    """
    Read `var_storage_level_rep_period.csv`, sum the `solution` values for assets
    that contain an atmosphere indicator (case-insensitive), and optionally export
    the summary to an Excel file.

    The function returns a dataframe with columns `asset` and `total_solution`.
    """

    input_path = _resolve_input_path(outputs_folder, input_filename)

    df = pd.read_csv(input_path)

    required_columns = {'asset', 'solution'}
    missing = required_columns - set(df.columns)
    if missing:
        raise ValueError(
            f"Input file must contain columns: {sorted(required_columns)}. Missing: {sorted(missing)}"
        )

    df['asset'] = df['asset'].astype(str)
    df['solution'] = pd.to_numeric(df['solution'], errors='coerce')

    asset_upper = df['asset'].str.upper()
    # Match assets that refer to atmosphere (be permissive: match 'ATMOS')
    mask = asset_upper.str.contains('ATMOS', regex=True)

    filtered = df.loc[mask].copy()

    if filtered.empty:
        summary = pd.DataFrame(columns=['asset', 'total_solution'])
    else:
        summary = (
            filtered.groupby('asset', observed=False, sort=False)['solution']
            .sum()
            .reset_index()
            .rename(columns={'solution': 'total_solution'})
        )

    if export_excel:
        if output_filename is None:
            raise ValueError("output_filename must be provided when export_excel=True")
        with pd.ExcelWriter(_resolve_report_path(outputs_folder, output_filename), engine='xlsxwriter') as writer:
            summary.to_excel(writer, index=False, sheet_name='Summary')

    return summary


def summarize_var_assets_decommission_capacity(
    input_filename: str = 'var_assets_decommission.csv',
    output_filename: str | None = None,
    outputs_folder: str = DEFAULT_OUTPUTS_FOLDER,
    assets_input_file: str = os.path.join('tulipa_input', 'asset.csv'),
    export_excel: bool = False,
    zero_tolerance: float = 1e-6,
) -> pd.DataFrame:
    """
    Calculate decommissioned capacity for assets and export the result to Excel.

    The function filters out assets with nearly-zero decommissioning ('solution'),
    maps asset capacities from the Tulipa input asset file, and computes:
    decomissioned_capacity = (initial_units - solution) * capacity.
    """

    input_path = _resolve_input_path(outputs_folder, input_filename)
    asset_path = Path(assets_input_file)
    if not asset_path.is_absolute():
        asset_path = Path.cwd() / asset_path

    df = pd.read_csv(input_path)
    required_columns = {'asset', 'initial_units', 'solution'}
    missing = required_columns - set(df.columns)
    if missing:
        raise ValueError(
            f"Input file must contain columns: {sorted(required_columns)}. Missing: {sorted(missing)}"
        )

    df['initial_units'] = pd.to_numeric(df['initial_units'], errors='coerce')
    df['solution'] = pd.to_numeric(df['solution'], errors='coerce')

    df = df[df['solution'].abs() > zero_tolerance].copy()

    asset_df = pd.read_csv(asset_path, usecols=['asset', 'capacity'])
    asset_df['capacity'] = pd.to_numeric(asset_df['capacity'], errors='coerce')

    merged = df.merge(asset_df, on='asset', how='left')
    merged['decomissioned_capacity'] = (
        (merged['solution']) * merged['capacity']
    )

    if export_excel:
        if output_filename is None:
            raise ValueError("output_filename must be provided when export_excel=True")
        with pd.ExcelWriter(_resolve_report_path(outputs_folder, output_filename), engine='xlsxwriter') as writer:
            merged.to_excel(writer, index=False, sheet_name='Decommissioned_Capacity')

    return merged


def summarize_hydrogen_production_by_country(
    input_filename: str | None = None,
    output_filename: str | None = None,
    outputs_folder: str = DEFAULT_OUTPUTS_FOLDER,
    export_excel: bool = False,
    zero_tolerance: float = 1e-9,
) -> pd.DataFrame:
    """
    Summarize total hydrogen production from Electrolyser and Steam methane
    reformer assets from the Tulipa var_flow output, aggregated by country and
    technology. The reformer match includes both standard and CCS assets.

    The calculation uses weighted flow values over the reported time blocks when
    time_block information is available, so the result is ready for comparison
    with the model's hourly or block-level production.
    """

    if input_filename is None:
        output_path = _resolve_outputs_folder(outputs_folder)
        candidates = [
            output_path / 'var_flow.csv',
            output_path / 'var_flows.csv',
            output_path / 'var_flows_investment.csv',
        ]
        input_path = next((path for path in candidates if path.is_file()), None)
        if input_path is None:
            raise FileNotFoundError(
                "Could not find a var_flow/var_flows CSV file. Tried: "
                + ", ".join(str(path) for path in candidates)
            )
    else:
        input_path = _resolve_input_path(outputs_folder, input_filename)

    df = pd.read_csv(input_path)

    required_columns = {'from_asset', 'solution'}
    missing = required_columns - set(df.columns)
    if missing:
        raise ValueError(
            f"Input file must contain columns: {sorted(required_columns)}. Missing: {sorted(missing)}"
        )

    df = df.copy()
    df['from_asset'] = df['from_asset'].astype(str)
    df['solution'] = pd.to_numeric(df['solution'], errors='coerce')

    if {'time_block_start', 'time_block_end'}.issubset(df.columns):
        df['duration'] = df['time_block_end'] - df['time_block_start'] + 1
        df['solution_weighted'] = df['solution'] * df['duration']
    else:
        df['solution_weighted'] = df['solution']

    asset_upper = df['from_asset'].str.upper()
    mask = (
        asset_upper.str.contains('ELECTROLYSER', regex=False) |
        asset_upper.str.contains('STEAM_METHANE_REFORMER', regex=False)
    )

    filtered = df.loc[mask, ['from_asset', 'solution_weighted']].copy()

    if filtered.empty:
        summary = pd.DataFrame(columns=['country', 'technology', 'total_production'])
    else:
        filtered['country'] = filtered['from_asset'].str[:3]
        filtered['technology'] = 'Steam methane reformer'
        filtered.loc[
            filtered['from_asset'].str.upper().str.contains('ELECTROLYSER', regex=False),
            'technology'
        ] = 'Electrolyser'

        summary = (
            filtered.groupby(['country', 'technology'], as_index=False)['solution_weighted']
            .sum()
            .rename(columns={'solution_weighted': 'total_production'})
        )
        summary = summary[summary['total_production'].abs() > zero_tolerance]
        summary = summary.sort_values(['country', 'technology'], ascending=[True, True]).reset_index(drop=True)

    if export_excel:
        if output_filename is None:
            raise ValueError("output_filename must be provided when export_excel=True")
        with pd.ExcelWriter(_resolve_report_path(outputs_folder, output_filename), engine='xlsxwriter') as writer:
            summary.to_excel(writer, index=False, sheet_name='Hydrogen_Production')

    return summary


def summarize_hydrogen_demand_flows_by_country(
    input_filename: str | None = None,
    output_filename: str | None = None,
    outputs_folder: str = DEFAULT_OUTPUTS_FOLDER,
    export_excel: bool = False,
    zero_tolerance: float = 1e-9,
) -> pd.DataFrame:
    """
    Summarize total flows from any from_asset to hydrogen-demand assets (to_asset
    containing '_H_Demand'), aggregated by country.

    The result is weighted by time-block duration when time_block information is
    present, making it suitable for export to Excel and comparison with demand.
    """

    if input_filename is None:
        output_path = _resolve_outputs_folder(outputs_folder)
        candidates = [
            output_path / 'var_flow.csv',
            output_path / 'var_flows.csv',
            output_path / 'var_flows_investment.csv',
        ]
        input_path = next((path for path in candidates if path.is_file()), None)
        if input_path is None:
            raise FileNotFoundError(
                "Could not find a var_flow/var_flows CSV file. Tried: "
                + ", ".join(str(path) for path in candidates)
            )
    else:
        input_path = _resolve_input_path(outputs_folder, input_filename)

    df = pd.read_csv(input_path)

    required_columns = {'from_asset', 'to_asset', 'solution'}
    missing = required_columns - set(df.columns)
    if missing:
        raise ValueError(
            f"Input file must contain columns: {sorted(required_columns)}. Missing: {sorted(missing)}"
        )

    df = df.copy()
    df['from_asset'] = df['from_asset'].astype(str)
    df['to_asset'] = df['to_asset'].astype(str)
    df['solution'] = pd.to_numeric(df['solution'], errors='coerce')

    if {'time_block_start', 'time_block_end'}.issubset(df.columns):
        df['duration'] = df['time_block_end'] - df['time_block_start'] + 1
        df['solution_weighted'] = df['solution'] * df['duration']
    else:
        df['solution_weighted'] = df['solution']

    demand_mask = df['to_asset'].str.contains('_H_Demand', regex=False)
    filtered = df.loc[demand_mask, ['from_asset', 'to_asset', 'solution_weighted']].copy()

    if filtered.empty:
        summary = pd.DataFrame(columns=['country', 'from_asset', 'to_asset', 'total_flow'])
    else:
        filtered['country'] = filtered['to_asset'].str[:3]
        summary = (
            filtered.groupby(['country', 'from_asset', 'to_asset'], as_index=False)['solution_weighted']
            .sum()
            .rename(columns={'solution_weighted': 'total_flow'})
        )
        summary = summary[summary['total_flow'].abs() > zero_tolerance]
        summary = summary.sort_values(['country', 'total_flow'], ascending=[True, False]).reset_index(drop=True)

    if export_excel:
        if output_filename is None:
            raise ValueError("output_filename must be provided when export_excel=True")
        with pd.ExcelWriter(_resolve_report_path(outputs_folder, output_filename), engine='xlsxwriter') as writer:
            summary.to_excel(writer, index=False, sheet_name='Hydrogen_Demand_Flows')

    return summary

# -------------------Totals ------------------------------------------------
# Apply flexible asset filters
def _apply_asset_filter(df, column, contains=None, not_contains=None):
    if contains is not None:
        if isinstance(contains, str):
            contains = [contains]
        mask = False
        for c in contains:
            mask |= df[column].str.contains(c, regex=False)
        df = df[mask]

    if not_contains is not None:
        if isinstance(not_contains, str):
            not_contains = [not_contains]
        for nc in not_contains:
            df = df[~df[column].str.contains(nc, regex=False)]

    return df

def total_var_flows_per_node(
    input_filename: str,
    outputs_folder: str = DEFAULT_OUTPUTS_FOLDER,
    export_excel: bool = False,
    output_filename: str | None = None,
    drop_zero: bool = True,
    zero_tolerance: float = 0.0,
    from_asset_contains: str | list[str] | None = None,
    from_asset_not_contains: str | list[str] | None = None,
    to_asset_contains: str | list[str] | None = None,
    to_asset_not_contains: str | list[str] | None = None,
    countries: list[str] | None =None,
    export_plots: bool = False,
    plots_folder: str = "total_var_flows_plots"
):
    """
    Compute total var flows per asset pair per node for production assets only.

    Criteria
    --------
    - from_asset does NOT contain "_E_Demand"
    - Production is attributed only to the from_asset node

    Parameters
    ----------
    input_filename : str
        Name of the var_flow CSV file.
    outputs_folder : str, optional
        Folder where the input CSV is located.
    export_excel : bool, optional
        Whether to export the results to Excel.
    output_filename : str, optional
        Excel filename (required if export_excel=True).
    drop_zero : bool, optional
        Drop rows with zero (or near-zero) total flow.
    zero_tolerance : float, optional
        Absolute tolerance below which values are considered zero
        (useful for numerical noise, e.g. 1e-6).

    Returns
    -------
    pd.DataFrame
        Columns:
        ["Node", "from_asset", "to_asset", "Total_Flow"]
    """

    input_path = _resolve_input_path(outputs_folder, input_filename)

    # Read data
    df = pd.read_csv(input_path)
    df = df.drop_duplicates(subset=["from_asset", "to_asset", "solution", "time_block_start"], keep="first")

    # Compute duration of each time block and weigthed solution
    df["duration"] = df["time_block_end"] - df["time_block_start"] + 1
    df["solution_weighted"] = df["solution"] * df["duration"]

    # Apply flexible asset filters
    df = _apply_asset_filter(
        df,
        column="from_asset",
        contains=from_asset_contains,
        not_contains=from_asset_not_contains,
    )

    df = _apply_asset_filter(
        df,
        column="to_asset",
        contains=to_asset_contains,
        not_contains=to_asset_not_contains,
    )


    # Extract node from producing asset
    df["Node"] = df["from_asset"].str[:3]

    # Aggregate total flow per pair asset per node
    result = (
        df.groupby(
            ["Node", "from_asset", "to_asset"],
            as_index=False
        )["solution_weighted"]
        .sum()
        .rename(columns={"solution_weighted": "Total_Flow"})
    )

    # Drop zero / near-zero values if requested
    if drop_zero:
        result = result[result["Total_Flow"].abs() > zero_tolerance]

    # Optional Excel export
    if export_excel:
        if output_filename is None:
            raise ValueError("output_filename must be provided when export_excel=True")

        with pd.ExcelWriter(_resolve_report_path(outputs_folder, output_filename), engine="xlsxwriter") as writer:
                    result.sort_values(["Node","Total_Flow"], ascending=[True,False]).to_excel(writer, sheet_name="All nodes", index=False)

    print(f"Export completed: {output_filename}")
    return result


def summarize_hydrogen_consumption_by_country(
    input_filename: str = "var_flow.csv",
    output_filename: str | None = None,
    outputs_folder: str = DEFAULT_OUTPUTS_FOLDER,
    export_excel: bool = False,
    zero_tolerance: float = 1e-6,
) -> pd.DataFrame:
    """
    Hydrogen use per hydrogen node (assets containing '_H_Demand'), in MWh.

    use_type:
      - 'asset': flows from the H2 node to consuming assets (H2 power plants, storage charge, boilers, synthesis)
      - 'export': flows from the H2 node to another country's H2 node (signed: negative means a net import)
      - 'zone transfer': flow from a country's H2 Zone 2 node to its H2 Zone 1 node (e.g. DEh2 -> DEh2Z1)
      - 'native demand': inflows minus outflows of the H2 node, i.e. the node's own (exogenous) demand
    """
    outflows = total_var_flows_per_node(
        input_filename, outputs_folder, drop_zero=False, from_asset_contains="_H_Demand",
    )
    inflows = total_var_flows_per_node(
        input_filename, outputs_folder, drop_zero=False, to_asset_contains="_H_Demand",
    )

    outflows = outflows[["from_asset", "to_asset", "Total_Flow"]].copy()
    outflows["use_type"] = "asset"
    outflows.loc[outflows["to_asset"].str.contains("_H_Demand", regex=False), "use_type"] = "export"

    from_zone = outflows["from_asset"].str.split("_").str[0]
    to_zone = outflows["to_asset"].str.split("_").str[0]
    same_country = (outflows["use_type"] == "export") & (from_zone.str[:2] == to_zone.str[:2])
    z1_to_z2 = same_country & from_zone.str.endswith("Z1") & ~to_zone.str.endswith("Z1")
    # Report every transfer from the Zone 2 side, flipping links that are stored Z1 -> Z2.
    outflows.loc[z1_to_z2, ["from_asset", "to_asset"]] = outflows.loc[z1_to_z2, ["to_asset", "from_asset"]].values
    outflows.loc[z1_to_z2, "Total_Flow"] *= -1
    outflows.loc[same_country & (from_zone.str.endswith("Z1") | to_zone.str.endswith("Z1")), "use_type"] = "zone transfer"

    hubs = pd.concat([outflows["from_asset"], inflows["to_asset"]]).unique()
    balance = (
        inflows.groupby("to_asset")["Total_Flow"].sum().reindex(hubs, fill_value=0.0)
        - outflows.groupby("from_asset")["Total_Flow"].sum().reindex(hubs, fill_value=0.0)
    )
    native = pd.DataFrame({
        "from_asset": balance.index,
        "to_asset": balance.index,
        "Total_Flow": balance.values,
        "use_type": "native demand",
    })

    summary = pd.concat([native, outflows], ignore_index=True).rename(columns={"Total_Flow": "total_consumption"})
    summary = summary[summary["total_consumption"].abs() > zero_tolerance]
    summary.insert(0, "country", summary["from_asset"].str.split("_").str[0])
    summary.insert(1, "h2_zone", summary["country"].str.endswith("Z1").map({True: "H2 Zone 1", False: "H2 Zone 2"}))
    summary = summary.sort_values(["country", "use_type", "total_consumption"], ascending=[True, False, False])
    summary = summary.reset_index(drop=True)

    if export_excel:
        if output_filename is None:
            raise ValueError("output_filename must be provided when export_excel=True")
        with pd.ExcelWriter(_resolve_report_path(outputs_folder, output_filename), engine="xlsxwriter") as writer:
            summary.to_excel(writer, index=False, sheet_name="Hydrogen_Consumption")

    return summary

# Demand validation function
def validate_demand_consistency(
    asset_milestone_file="tulipa_input/asset_milestone.csv",
    profiles_file="profiles_wide.csv",
    var_flow_file="var_flow.csv",
    outputs_folder=DEFAULT_OUTPUTS_FOLDER,
    output_summary_folder="demand_validation",
    demand_types=None,
):
    """
    Validate that the H_Demand and E_Demand totals are consistent between
    input data (asset_milestone peak_demand × profile) and solution flows (var_flow).

    Note: H_Demand assets do not have an entry in profiles_wide.csv. For these
    assets, the profile is treated as a constant 1 for every timestep, so
    total_demand = peak_demand * number_of_timesteps. E_Demand (and any other
    demand type) still uses the per-asset profile column as before.

    Parameters
    ----------
    asset_milestone_file : str
        Path to asset_milestone.csv with peak_demand values
    profiles_file : str
        Path to profiles_wide.csv with hourly profiles
    var_flow_file : str
        Path to var_flow.csv with solution flows
    outputs_folder : str
        Folder containing the var_flow.csv output
    output_summary_folder : str
        Folder to create summary validation files
    demand_types : list[str], optional
        List of demand types to validate (e.g., ["E_Demand", "H_Demand"]).
        If None, validates both E_Demand and H_Demand.

    Returns
    -------
    dict
        Dictionary with validation results per country and demand type
    """

    import os

    summary_folder = _resolve_report_path(outputs_folder, output_summary_folder)
    summary_folder.mkdir(parents=True, exist_ok=True)

    if demand_types is None:
        demand_types = ["E_Demand", "H_Demand"]

    # Load input files
    print("Loading asset_milestone.csv...")
    asset_milestone = pd.read_csv(asset_milestone_file)

    print("Loading profiles_wide.csv...")
    profiles = pd.read_csv(profiles_file)

    print("Loading var_flow.csv...")
    var_flow = pd.read_csv(_resolve_input_path(outputs_folder, var_flow_file))

    # Get unique milestone years from var_flow
    milestone_years = var_flow['milestone_year'].unique()

    validation_results = {}

    for demand_type in demand_types:
        print(f"\n--- Validating {demand_type} ---")

        # Demand types that don't have a profile column in profiles_wide.csv.
        # For these, treat the profile as a constant 1 per timestep.
        no_profile_demand_types = {"H_Demand"}
        uses_flat_profile = demand_type in no_profile_demand_types

        # Filter asset_milestone for this demand type (exclude ENS - Energy Not Supplied and Heat demand for boiler)
        demand_assets = asset_milestone[
            (asset_milestone['asset'].str.contains(f"_{demand_type}_", case=False, na=False)) &
            (~asset_milestone['asset'].str.contains("_ENS", case=False, na=False))&
            (~asset_milestone['asset'].str.contains("_Boiler", case=False, na=False))
        ].copy()

        if demand_assets.empty:
            print(f"No {demand_type} assets found in asset_milestone.csv (excluding ENS and boiler)")
            continue

        for milestone_year in milestone_years:
            print(f"\nProcessing {demand_type} for milestone year {milestone_year}...")

            # Filter for this milestone year
            demand_assets_year = demand_assets[
                demand_assets['milestone_year'] == milestone_year
            ].copy()

            if demand_assets_year.empty:
                continue

            # Extract country code and get peak demand
            demand_assets_year['country'] = demand_assets_year['asset'].str[:3]

            # Get profiles for this milestone year
            profiles_year = profiles[profiles['milestone_year'] == milestone_year].copy()

            if profiles_year.empty and not uses_flat_profile:
                print(f"No profiles found for milestone year {milestone_year}")
                continue

            # Number of timesteps for this milestone year, used when a flat
            # (constant 1) profile is assumed instead of a real profile column.
            n_timesteps = len(profiles_year)

            # Create summary per country
            summary_data = []

            for _, asset_row in demand_assets_year.iterrows():
                asset_name = asset_row['asset']
                country = asset_row['country']
                peak_demand = asset_row['peak_demand']

                if pd.isna(peak_demand):
                    peak_demand = 0

                if uses_flat_profile:
                    # No profile exists for this demand type (e.g. H_Demand):
                    # assume a constant profile of 1 for every timestep.
                    total_demand = peak_demand * n_timesteps
                else:
                    # Get the profile column for this asset
                    if asset_name in profiles_year.columns:
                        profile_col = profiles_year[asset_name].values

                        if len(profile_col) > 0:
                            # Calculate total demand: peak_demand * profile per timestep
                            total_demand_per_timestep = peak_demand * profile_col
                            total_demand = total_demand_per_timestep.sum()
                        else:
                            total_demand = 0
                    else:
                        print(f"Warning: Profile for {asset_name} not found in profiles_wide.csv")
                        total_demand = 0

                # Get flows TO this demand asset from var_flow
                flows_to_demand = var_flow[
                    (var_flow['to_asset'] == asset_name) &
                    (var_flow['milestone_year'] == milestone_year)
                ].copy()

                # Account for time_block duration and sum flows
                flows_to_demand['duration'] = flows_to_demand['time_block_end'] - flows_to_demand['time_block_start'] + 1
                flows_to_demand['weighted_solution'] = flows_to_demand['solution'] * flows_to_demand['duration']
                total_flow = flows_to_demand['weighted_solution'].sum()

                # Calculate difference and percentage error
                difference = total_demand - total_flow
                if total_demand > 0:
                    pct_error = (difference / total_demand) * 100
                else:
                    pct_error = 0 if total_flow == 0 else 100

                summary_data.append({
                    'Asset': asset_name,
                    'Country': country,
                    'Milestone_Year': milestone_year,
                    'Peak_Demand': peak_demand,
                    'Total_Demand_Input': total_demand,
                    'Total_Flow_Solution': total_flow,
                    'Difference': difference,
                    'Percentage_Error_%': pct_error
                })

                print(f"{asset_name}: Input={total_demand:.2f}, Flow={total_flow:.2f}, Diff={difference:.2f} ({pct_error:.2f}%)")

            # Save summary for this demand type and year
            if summary_data:
                summary_df = pd.DataFrame(summary_data)
                filename = summary_folder / f"demand_validation_{demand_type}_{milestone_year}.csv"
                summary_df.to_csv(filename, index=False)
                print(f"Summary saved to {filename}")

                # Store results
                key = f"{demand_type}_{milestone_year}"
                validation_results[key] = summary_df

    print(f"\nValidation complete. Summary files saved to {summary_folder}/")
    return validation_results


def main() -> None:
    """Export the configured scenario's consumer prices workbook."""
    export_countries_prices(
        input_filename="cons_balance_consumer.csv",
        output_filename="prices.xlsx",
        outputs_folder=DEFAULT_OUTPUTS_FOLDER,
    )
    # export_e_balance_to_excel(
    # input_filename="var_flow.csv",
    # output_filename="electricity_balance.xlsx",
    # countries=None,
    # outputs_folder=DEFAULT_OUTPUTS_FOLDER,
    # drop_zero_flows=True,
    # )

    # export_h_balance_to_excel(
    # input_filename="var_flow.csv",
    # output_filename="hydrogen_balance.xlsx",
    # countries=None,
    # outputs_folder=DEFAULT_OUTPUTS_FOLDER,
    # drop_zero_flows=True,
    # )

    summarize_var_assets_investment(
    input_filename="var_assets_investment.csv",
    output_filename="investment_capacity.xlsx",
    outputs_folder=DEFAULT_OUTPUTS_FOLDER,
    export_excel=True,
    )

    # summarize_obj_assets_fixed_cost(
    #     output_filename="fixed_cost_summary.xlsx",
    #     outputs_folder=DEFAULT_OUTPUTS_FOLDER,
    #     export_excel=True,
    # )

    # summarize_obj_assets_investment_cost(
    #     output_filename="investment_cost_summary.xlsx",
    #     outputs_folder=DEFAULT_OUTPUTS_FOLDER,
    #     export_excel=True,
    # )

    summarize_hydrogen_production_by_country(
        output_filename="hydrogen_production.xlsx",
        outputs_folder=DEFAULT_OUTPUTS_FOLDER,
        export_excel=True,
    )
    summarize_hydrogen_consumption_by_country(
        output_filename="hydrogen_consumption.xlsx",
        outputs_folder=DEFAULT_OUTPUTS_FOLDER,
        export_excel=True,
    )
    total_var_flows_per_node(
        input_filename="var_flow.csv",
        outputs_folder=DEFAULT_OUTPUTS_FOLDER,
        export_excel=True,
        output_filename="total_endogenous_flex_demand.xlsx",
        drop_zero=True,
        zero_tolerance=1e-6,
        from_asset_contains="E_Demand",
        to_asset_not_contains="E_Demand",
    )
    total_var_flows_per_node(
        input_filename="var_flow.csv",
        outputs_folder=DEFAULT_OUTPUTS_FOLDER,
        export_excel=True,
        output_filename="total_generation_mix.xlsx",
        drop_zero=True,
        zero_tolerance=1e-6,
        from_asset_not_contains="E_Demand",
        to_asset_contains="E_Demand",
    )
    total_var_flows_per_node(
        input_filename="var_flow.csv",
        outputs_folder=DEFAULT_OUTPUTS_FOLDER,
        export_excel=True,
        output_filename="total_electricity_trade.xlsx",
        drop_zero=True,
        zero_tolerance=1e-6,
        from_asset_contains="E_Demand",
        to_asset_contains="E_Demand",
    )


if __name__ == "__main__":
    main()