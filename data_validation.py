"""Concise, fail-fast validation for source data and assembled Tulipa inputs."""
from __future__ import annotations

from dataclasses import dataclass
import math
from pathlib import Path

import pandas as pd

import config


@dataclass
class Check:
    level: str
    message: str


def _print(stage: str, checks: list[Check], passed: str) -> None:
    failures = [check.message for check in checks if check.level == "FAIL"]
    flags = [check.message for check in checks if check.level == "FLAG"]
    print(f"  [{'FAIL' if failures else 'PASS'}] {stage}: {passed}")
    for message in failures + flags:
        level = "FAIL" if message in failures else "FLAG"
        print(f"    [{level}] {message}")
    if failures:
        raise SystemExit(f"DATA VALIDATION STOPPED: {stage} failed ({len(failures)} issue(s)).")


def _workbook_sheet(path: Path, sheet: str, checks: list[Check]) -> None:
    if not path.is_file():
        checks.append(Check("FAIL", f"missing file: {path}"))
        return
    try:
        sheets = pd.ExcelFile(path).sheet_names
    except Exception as exc:
        checks.append(Check("FAIL", f"cannot open {path.name}: {exc}"))
        return
    if sheet not in sheets:
        checks.append(Check("FAIL", f"{path.name}: missing sheet {sheet!r}"))


def check_sources() -> list[Check]:
    """Validate required paths, workbook sheets, and selected-year node coverage."""
    checks: list[Check] = []
    required_dirs = [config.DATA_2026, config.PEMMDB_DIR, config.DEMAND_DIR,
                     config.PECD_DIR, config.LINE_DIR, config.HYDROGEN_DIR]
    required_files = [config.TEMPLATE_JSON, config.NODES_XLSX, config.COMMON_DATA,
                      config.CO2_FACTORS, config.FUEL_PRICES]
    for path in required_dirs:
        if not path.is_dir():
            checks.append(Check("FAIL", f"missing directory: {path}"))
    for path in required_files:
        if not path.is_file():
            checks.append(Check("FAIL", f"missing file: {path}"))

    year = config.SELECTED_YEAR
    demand_dir = config.DEMAND_DIR / str(year)
    demand_patterns = [f"ELECTRICITY_MARKET {year}*.xlsx",
                       f"ELECTRICITY_PROSUMER {year}*.xlsx"]
    for pattern in demand_patterns:
        matches = list(demand_dir.glob(pattern)) if demand_dir.is_dir() else []
        if len(matches) != 1:
            checks.append(Check("FAIL", f"demand pattern {pattern!r}: found {len(matches)} files"))
    demand_files = [demand_dir / f"Hydrogen_Zone 1_{year}.xlsx",
                    demand_dir / f"Hydrogen_Zone 2_{year}.xlsx"]
    if getattr(config, "ENABLE_EV_AS_LOAD", False):
        demand_files.extend([
            demand_dir / f"EV_FIXED_LOAD_PROFILES_ELECTRICITY_MARKET {year}.xlsx",
            demand_dir / f"EV_FIXED_LOAD_PROFILES_ELECTRICITY_PROSUMER {year}.xlsx",
            config.EV_FLEX_SHARE,
        ])
    for path in demand_files:
        if not path.is_file():
            checks.append(Check("FAIL", f"missing selected-year input: {path.name}"))

    pemmdb_dir = config.PEMMDB_DIR / str(year)
    missing_nodes = [node for node in config.ONSHORE_NODES
                     if not (pemmdb_dir / f"PEMMDB_{node}_{config.SCENARIO}_{year}.xlsx").is_file()]
    if missing_nodes:
        checks.append(Check("FAIL", f"PEMMDB missing for nodes: {missing_nodes}"))

    sheet_requirements = [
        (config.COMMON_DATA, "Common Data"),
        (config.CO2_FACTORS, "CO2 emission factor"),
        (config.FUEL_PRICES, config.SCENARIO_PRICE_KEY),
        (config.LINE_DIR / "ReferenceGrid_Electricity.xlsx", f"Year_{year}"),
        (config.LINE_DIR / "ReferenceGrid_Hydrogen.xlsx", f"Year_{year}"),
        (config.HYDROGEN_DIR / "H2 STORAGES.xlsx", "TEMPLATE"),
        (config.HYDROGEN_DIR / "SMR.xlsx", "TEMPLATE"),
    ]
    if getattr(config, "ENABLE_TYNDP2024_SUPPLY_LIMITS", False):
        for sheet in ("1.1.", "1.2.", "1.3.", "1.4."):
            sheet_requirements.append((config.TYNDP2024_SUPPLY_INPUTS, sheet))
    for path, sheet in sheet_requirements:
        _workbook_sheet(path, sheet, checks)

    if not list(config.PECD_DIR.rglob("*.csv")):
        checks.append(Check("FAIL", "PECD contains no CSV profiles"))
    _print("source data", checks,
           f"required files/sheets readable; {len(config.ONSHORE_NODES)} PEMMDB nodes checked")
    return checks


def check_transformations(frames: dict[str, pd.DataFrame], ctx: dict) -> list[Check]:
    """Reconcile key source-to-model transformations retained in assembly context."""
    checks: list[Check] = []
    year = config.SELECTED_YEAR
    expected_hours = 8760
    for carrier, wide in (("electricity", ctx["elec_wide"]), ("hydrogen", ctx["h2_wide"])):
        if len(wide) != expected_hours:
            checks.append(Check("FAIL", f"{carrier} demand has {len(wide)} hours, expected 8760"))
        values = wide.drop(columns="hour", errors="ignore").apply(pd.to_numeric, errors="coerce")
        if values.isna().any().any():
            checks.append(Check("FAIL", f"{carrier} demand contains non-numeric/missing values"))
        if (values < 0).any().any():
            checks.append(Check("FLAG", f"{carrier} demand contains negative values"))

    assets = frames["asset"].set_index("asset")
    profiles = frames["profiles_rep_periods"]
    profile_links = frames["assets_profiles"]
    for asset, peak in ctx["peaks"].items():
        if asset not in assets.index:
            checks.append(Check("FAIL", f"demand transformation lost asset {asset}"))
            continue
        model_peak = pd.to_numeric(
            frames["asset_milestone"].loc[
                frames["asset_milestone"]["asset"].eq(asset), "peak_demand"], errors="coerce")
        if model_peak.empty or abs(float(model_peak.iloc[0]) - float(peak)) > 1e-6:
            checks.append(Check("FAIL", f"{asset}: peak demand not preserved"))
        links = profile_links[(profile_links["asset"] == asset)
                              & (profile_links["profile_type"] == "demand")]
        if len(links) != 1:
            checks.append(Check("FAIL", f"{asset}: expected one demand profile link, found {len(links)}"))
            continue
        values = pd.to_numeric(profiles.loc[
            (profiles["profile_name"] == links.iloc[0]["profile_name"])
            & (profiles["milestone_year"] == year), "value"], errors="coerce")
        if len(values) != expected_hours or values.isna().any():
            checks.append(Check("FAIL", f"{asset}: demand profile is not 8760 numeric values"))
        elif peak > 0 and abs(float(values.max()) - 1.0) > 1e-6:
            checks.append(Check("FAIL", f"{asset}: normalized demand profile maximum is {values.max():.6g}"))

    source_assets = set(ctx["supply"]["asset"])
    missing_supply = sorted(source_assets - set(assets.index))
    if missing_supply:
        checks.append(Check("FAIL", f"assembly lost {len(missing_supply)} supply assets: {missing_supply[:5]}"))
    source_capacity = pd.to_numeric(ctx["supply"]["capacity_mw"], errors="coerce")
    if source_capacity.isna().any() or (source_capacity < 0).any():
        checks.append(Check("FAIL", "source-to-asset capacity contains missing or negative MW"))

    _print("transformations", checks,
           f"{len(ctx['peaks'])} demand series and {len(source_assets)} supply assets reconciled")
    return checks


def check_assembled(frames: dict[str, pd.DataFrame]) -> list[Check]:
    """Validate natural keys, references, years, ranges, and profile coverage."""
    checks: list[Check] = []
    boolean_columns = {
        "asset": [
            "investment_integer",
            "investment_integer_storage_energy",
            "use_inter_period_constraints",
            "ramping",
            "unit_commitment_integer",
        ],
        "flow": ["investment_integer", "is_transport"],
    }
    for table, columns in boolean_columns.items():
        for column in columns:
            if column not in frames[table]:
                checks.append(Check("FAIL", f"{table}.{column}: required Boolean column missing"))
                continue
            values = frames[table][column]
            if values.isna().any() or not values.map(lambda value: isinstance(value, bool)).all():
                checks.append(Check(
                    "FAIL", f"{table}.{column}: must contain explicit Boolean values"))

    cost_inputs = {
        "asset_commission": [
            "fixed_cost",
            "fixed_cost_storage_energy",
            "investment_cost",
            "investment_cost_storage_energy",
        ],
        "flow_milestone": ["operational_cost", "commodity_price"],
        "flow_commission": [
            "capacity_coefficient",
            "conversion_coefficient",
            "producer_efficiency",
        ],
    }
    for table, columns in cost_inputs.items():
        for column in columns:
            if column not in frames[table]:
                checks.append(Check("FAIL", f"{table}.{column}: required cost column missing"))
                continue
            values = pd.to_numeric(frames[table][column], errors="coerce")
            if values.isna().any() or not values.map(math.isfinite).all():
                checks.append(Check(
                    "FAIL", f"{table}.{column}: must contain finite numeric values"))
    efficiencies = pd.to_numeric(
        frames["flow_commission"].get("producer_efficiency"), errors="coerce")
    if efficiencies.notna().any() and (efficiencies <= 0).any():
        checks.append(Check(
            "FAIL", "flow_commission.producer_efficiency: must be greater than zero"))

    keys = {
        "asset": ["asset"],
        "asset_both": ["asset", "commission_year", "milestone_year"],
        "asset_commission": ["asset", "commission_year"],
        "asset_milestone": ["asset", "milestone_year"],
        "flow": ["from_asset", "to_asset"],
        "flow_both": ["from_asset", "to_asset", "commission_year", "milestone_year"],
        "flow_commission": ["from_asset", "to_asset", "commission_year"],
        "flow_milestone": ["from_asset", "to_asset", "milestone_year"],
        "assets_profiles": ["asset", "profile_type", "commission_year"],
        "profiles_rep_periods": ["profile_name", "milestone_year", "rep_period", "timestep"],
    }
    for table, columns in keys.items():
        frame = frames[table]
        if frame[columns].isna().any().any():
            checks.append(Check("FAIL", f"{table}: missing value in key {columns}"))
        duplicates = int(frame.duplicated(columns, keep=False).sum())
        if duplicates:
            checks.append(Check("FAIL", f"{table}: {duplicates} rows have duplicate key {columns}"))

    asset_names = set(frames["asset"]["asset"])
    for table in ("asset_both", "asset_commission", "asset_milestone", "assets_profiles"):
        unknown = set(frames[table]["asset"]) - asset_names
        if unknown:
            checks.append(Check("FAIL", f"{table}: {len(unknown)} unknown assets: {sorted(unknown)[:5]}"))
    flow = frames["flow"]
    unknown_endpoints = (set(flow["from_asset"]) | set(flow["to_asset"])) - asset_names
    if unknown_endpoints:
        checks.append(Check("FAIL", f"flow: {len(unknown_endpoints)} unknown endpoints: "
                                    f"{sorted(unknown_endpoints)[:5]}"))
    flow_pairs = set(zip(flow["from_asset"], flow["to_asset"]))
    for table in ("flow_both", "flow_commission", "flow_milestone"):
        pairs = set(zip(frames[table]["from_asset"], frames[table]["to_asset"]))
        unknown = pairs - flow_pairs
        if unknown:
            checks.append(Check("FAIL", f"{table}: {len(unknown)} pairs absent from flow"))

    flow_commission_years = set(zip(
        frames["flow_commission"]["from_asset"],
        frames["flow_commission"]["to_asset"],
        frames["flow_commission"]["commission_year"],
    ))
    flow_milestone_years = set(zip(
        frames["flow_milestone"]["from_asset"],
        frames["flow_milestone"]["to_asset"],
        frames["flow_milestone"]["milestone_year"],
    ))
    transport_pairs = set(zip(
        flow.loc[flow["is_transport"], "from_asset"],
        flow.loc[flow["is_transport"], "to_asset"],
    ))
    flow_both_pairs = set(zip(
        frames["flow_both"]["from_asset"], frames["flow_both"]["to_asset"]
    ))
    unexpected_flow_both = flow_both_pairs - transport_pairs
    if unexpected_flow_both:
        checks.append(Check(
            "FAIL", f"flow_both: {len(unexpected_flow_both)} non-transport flow pairs"))

    required_flow_both = {
        row for row in flow_commission_years & flow_milestone_years
        if row[:2] in transport_pairs
    }
    actual_flow_both = set(zip(
        frames["flow_both"]["from_asset"],
        frames["flow_both"]["to_asset"],
        frames["flow_both"]["commission_year"],
    ))
    missing_flow_both = required_flow_both - actual_flow_both
    if missing_flow_both:
        checks.append(Check(
            "FAIL", f"flow_both: missing {len(missing_flow_both)} same-year flow rows"))

    profile_names = set(frames["profiles_rep_periods"]["profile_name"])
    missing_profiles = set(frames["assets_profiles"]["profile_name"]) - profile_names
    if missing_profiles:
        checks.append(Check("FAIL", f"assets_profiles: {len(missing_profiles)} profiles have no values"))

    year = config.SELECTED_YEAR
    electricity_countries = {
        asset[:2] for asset in asset_names if asset.endswith(f"_E_Demand_{year}")}
    hydrogen_countries = {
        asset[:2] for asset in asset_names if asset.endswith(f"_H_Demand_{year}")}
    no_hydrogen = sorted(electricity_countries - hydrogen_countries)
    if no_hydrogen:
        checks.append(Check(
            "FLAG", f"electricity countries without an H2 balance: {no_hydrogen}"))

    allowed_years = set(int(year) for year in config.MILESTONE_YEARS)
    for table, column in (("asset_both", "milestone_year"),
                          ("asset_commission", "commission_year"),
                          ("asset_milestone", "milestone_year"),
                          ("flow_both", "milestone_year"),
                          ("flow_commission", "commission_year"),
                          ("flow_milestone", "milestone_year"),
                          ("profiles_rep_periods", "milestone_year")):
        years = set(pd.to_numeric(frames[table][column], errors="coerce").dropna().astype(int))
        if not years <= allowed_years:
            checks.append(Check("FAIL", f"{table}.{column}: unexpected years {sorted(years - allowed_years)}"))

    nonnegative = {
        "asset": ["capacity", "capacity_storage_energy", "discount_rate",
                  "economic_lifetime", "technical_lifetime"],
        "asset_both": ["initial_units", "initial_storage_units"],
        "asset_commission": ["investment_cost", "fixed_cost", "investment_max_limit",
                     "investment_max_limit_storage_energy", "investment_min_limit",
                     "investment_min_limit_storage_energy"],
        "flow_commission": ["investment_max_limit", "investment_min_limit"],
        "asset_milestone": ["peak_demand", "storage_inflows"],
    }
    for table, columns in nonnegative.items():
        for column in columns:
            if column not in frames[table]:
                continue
            values = pd.to_numeric(frames[table][column], errors="coerce").dropna()
            if (values < 0).any():
                checks.append(Check("FAIL", f"{table}.{column}: contains negative values"))

    commission = frames["asset_commission"]
    conversion = pd.to_numeric(commission["conversion_efficiency"], errors="coerce")
    heat_pump = commission["asset"].astype(str).str.contains("heatpump", case=False)
    invalid_conversion = conversion.notna() & (
        (conversion <= 0) | (~heat_pump & (conversion > 1))
        | (heat_pump & ((conversion <= 1) | (conversion > 10))))
    if invalid_conversion.any():
        assets = commission.loc[invalid_conversion, "asset"].tolist()
        checks.append(Check("FAIL", "asset_commission.conversion_efficiency: implausible for "
                            f"{assets[:5]}"))
    for column in ("storage_charging_efficiency", "storage_discharging_efficiency"):
        values = pd.to_numeric(commission[column], errors="coerce").dropna()
        if ((values <= 0) | (values > 1)).any():
            checks.append(Check("FAIL", f"asset_commission.{column}: values outside (0, 1]"))
    profile_values = pd.to_numeric(frames["profiles_rep_periods"]["value"], errors="coerce")
    if profile_values.isna().any():
        checks.append(Check("FAIL", "profiles_rep_periods.value: non-numeric/missing values"))

    scenarios = pd.to_numeric(
        frames["rep_periods_mapping"].get("scenario"), errors="coerce")
    if scenarios.isna().any() or (scenarios < 1).any():
        checks.append(Check(
            "FAIL", "rep_periods_mapping.scenario: deterministic runs require a positive "
            "integer scenario identifier (use 1)"))

    if len(frames.get("model_parameters", ())) != 1:
        checks.append(Check("FAIL", "model_parameters: exactly one row is required"))

    enum_values = {
        "consumer_balance_sense": {"==", ">=", "<="},
        "storage_method_energy": {
            "none", "optimize_storage_capacity", "use_fixed_energy_to_power_ratio"},
        "unit_commitment": {"none", "basic", "3var"},
        "vintage_method": {"aggregated", "compact_efficiencies", "compact_profiles"},
    }
    for column, allowed in enum_values.items():
        values = frames["asset"].get(column, pd.Series(dtype="object"))
        if len(values) != len(frames["asset"]) or (~values.isin(allowed)).any():
            checks.append(Check(
                "FAIL", f"asset.{column}: every asset requires a valid explicit value"))

    _print("assembled inputs", checks,
           f"{len(asset_names)} assets, {len(flow_pairs)} flows, keys/references/ranges valid")
    return checks