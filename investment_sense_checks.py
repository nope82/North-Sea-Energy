"""Country-level sense checks for assembled investment inputs.

These checks validate model inputs, not optimal investment outcomes. They expose the
investment menu, reconstruct source capacity ceilings, and flag incomplete or suspicious
cost relationships before a Tulipa solve.
"""
from __future__ import annotations

from pathlib import Path

import pandas as pd

import config
import investment_pipeline


COUNTRY = "NL"
LOW_HEADROOM_SHARE = 0.05


def _is_true(series: pd.Series) -> pd.Series:
	return series.astype(str).str.lower().eq("true")


def _technology(asset: str) -> str:
	suffix = asset.split("_", 1)[1] if "_" in asset else asset
	if suffix.startswith("Biofuel_"):
		return "Biofuel"
	if suffix.startswith("Wind_Offshore"):
		return "Wind_Offshore"
	if suffix.startswith("OtherNonRES"):
		return "OtherNonRES"
	return suffix


def _selected_stem(asset: str, stems: list[str]) -> str | None:
	if "Wind_Offshore" in stems and "_Wind_Offshore_" in asset:
		return "Wind_Offshore"
	return next((stem for stem in sorted(stems, key=len, reverse=True)
				 if asset.endswith(f"_{stem}")), None)


def build_report(frames: dict, country: str = COUNTRY) -> tuple[pd.DataFrame, list[dict]]:
	"""Return per-asset checks and country-level findings for one snapshot."""
	assets = frames["asset"].copy()
	milestone = frames["asset_milestone"].copy()
	commission = frames["asset_commission"].copy()
	both = frames["asset_both"].copy()
	selected_stems = list(getattr(config, "INVESTABLE_TECHS", []))
	for column in ("investment_cost_storage_energy", "investment_max_limit",
				   "investment_max_limit_storage_energy"):
		if column not in commission:
			commission[column] = pd.NA

	assets = assets[assets["asset"].astype(str).str.startswith(country)].copy()
	names = set(assets["asset"])
	milestone = milestone[milestone["asset"].isin(names)]
	commission = commission[commission["asset"].isin(names)]
	both = both[both["asset"].isin(names)]

	report = (assets.merge(
		milestone[["asset", "milestone_year", "investable"]], on="asset", how="left")
		.merge(commission[["asset", "commission_year", "investment_cost",
						   "investment_cost_storage_energy", "fixed_cost",
						   "investment_max_limit", "investment_max_limit_storage_energy"]],
			   on="asset", how="left")
		.merge(both[["asset", "milestone_year", "initial_units", "initial_storage_units"]],
			   on=["asset", "milestone_year"], how="left"))

	numeric = ["capacity", "capacity_storage_energy", "initial_units",
			   "initial_storage_units", "investment_cost", "investment_cost_storage_energy",
			   "fixed_cost", "investment_max_limit", "investment_max_limit_storage_energy"]
	for column in numeric:
		report[column] = pd.to_numeric(report.get(column), errors="coerce")
	report["installed_mw"] = report["capacity"].fillna(0) * report["initial_units"].fillna(0)
	report["installed_mwh"] = (report["capacity_storage_energy"].fillna(0)
							   * report["initial_storage_units"].fillna(0))
	report["technology"] = report["asset"].map(_technology)
	report["selected_stem"] = report["asset"].map(
		lambda asset: _selected_stem(asset, selected_stems))
	report["investable"] = _is_true(report["investable"])
	report["capacity_basis"] = "MW_e output"
	hydrogen_output = report["selected_stem"].isin(
		["Electrolyser", "Steam_methane_reformer", "Steam_methane_reformer_CCS",
		 "H2_Storage_Daily", "H2_Storage_Monthly"])
	report.loc[hydrogen_output, "capacity_basis"] = "MW_H2 output"
	report.loc[report["selected_stem"].eq("Battery_Storage_4h"),
			   "capacity_basis"] = "MW_e power"
	report["cost_basis"] = "EUR/MW"
	energy_cost = report["investment_cost_storage_energy"].fillna(0) > 0
	report.loc[energy_cost, "cost_basis"] = "EUR/MWh"
	report["applicable_capex"] = report["investment_cost"]
	report.loc[energy_cost, "applicable_capex"] = report.loc[
		energy_cost, "investment_cost_storage_energy"]

	# Source ceilings are MW. Utility batteries deliberately remain uncapped.
	report["cap_reference_installed"] = report["installed_mw"]
	report["cap_headroom"] = report["investment_max_limit"]
	report["cap_unit"] = "MW"
	report["cap_scope"] = "asset"
	battery_candidate = report["selected_stem"].eq("Battery_Storage_4h")
	existing_battery_mwh = report.loc[
		report["asset"].eq(f"{country}00_Battery_Storage"), "installed_mwh"].sum()
	report.loc[battery_candidate, "cap_reference_installed"] = existing_battery_mwh
	report.loc[battery_candidate, "cap_headroom"] = report.loc[
		battery_candidate, "investment_max_limit_storage_energy"]
	report.loc[battery_candidate, "cap_unit"] = "MWh"
	report["source_total_ceiling"] = (
		report["cap_reference_installed"] + report["cap_headroom"])
	commission_years = sorted(pd.to_numeric(
		report["commission_year"], errors="coerce").dropna().astype(int).unique())
	if commission_years:
		supply_limits = investment_pipeline._load_tyndp2024_supply_limits(commission_years)
		for index, row in report[report["selected_stem"].isin(
				investment_pipeline.TYNDP2024_SUPPLY_TECHS - {"Wind_Offshore"})].iterrows():
			year = int(row["commission_year"])
			node = row["asset"][:-len(row["selected_stem"]) - 1]
			ceiling = supply_limits.get((row["selected_stem"], node, year))
			if ceiling is not None:
				report.at[index, "source_total_ceiling"] = ceiling
		offshore = report[report["selected_stem"].eq("Wind_Offshore")]
		if not offshore.empty:
			offshore_limits = investment_pipeline._load_tyndp2024_offshore_limits(
				commission_years)
			for year, rows in offshore.groupby("commission_year"):
				ceiling = offshore_limits.get((country, int(year)))
				if ceiling is not None:
					report.loc[rows.index, "source_total_ceiling"] = ceiling
					report.loc[rows.index, "cap_reference_installed"] = rows["installed_mw"].sum()
					report.loc[rows.index, "cap_scope"] = "country_distributed"

	report["cap_status"] = "not_applicable"
	investable = report["investable"]
	finite_cap = investable & report["investment_max_limit"].notna()
	report.loc[investable & ~finite_cap, "cap_status"] = "uncapped"
	report.loc[finite_cap & report["investment_max_limit"].gt(0), "cap_status"] = "positive"
	report.loc[finite_cap & report["investment_max_limit"].eq(0), "cap_status"] = "no_headroom"

	flags: list[list[str]] = [[] for _ in range(len(report))]
	expected_capped = investment_pipeline.TYNDP2024_CAPPED_TECHS
	for position, (_, row) in enumerate(report.iterrows()):
		if not row["investable"]:
			continue
		if pd.isna(row["applicable_capex"]) or row["applicable_capex"] <= 0:
			flags[position].append("ERROR_MISSING_OR_NONPOSITIVE_CAPEX")
		if pd.isna(row["fixed_cost"]) or row["fixed_cost"] < 0:
			flags[position].append("ERROR_MISSING_OR_NEGATIVE_FOM")
		if row["selected_stem"] in expected_capped and pd.isna(row["investment_max_limit"]):
			flags[position].append("ERROR_EXPECTED_SUPPLY_CAP_MISSING")
		if pd.notna(row["investment_max_limit"]) and row["investment_max_limit"] < 0:
			flags[position].append("ERROR_NEGATIVE_INVESTMENT_LIMIT")
		if row["cap_status"] == "uncapped":
			flags[position].append("REVIEW_UNCAPPED")
		elif (pd.notna(row["source_total_ceiling"])
			  and row["cap_reference_installed"] > row["source_total_ceiling"] + 1e-6):
			flags[position].append("REVIEW_EXISTING_EXCEEDS_TOTAL_CEILING")
		elif row["cap_status"] == "no_headroom":
			flags[position].append("REVIEW_NO_HEADROOM")
		elif row["cap_status"] == "positive" and row["cap_reference_installed"] > 0:
			share = row["cap_headroom"] / row["cap_reference_installed"]
			if share < LOW_HEADROOM_SHARE:
				flags[position].append("REVIEW_LOW_HEADROOM_LT_5PCT_INSTALLED")
	report["flags"] = [";".join(values) for values in flags]
	report["status"] = report["flags"].map(
		lambda value: "ERROR" if "ERROR_" in value else ("REVIEW" if value else "PASS"))

	findings: list[dict] = []
	present_stems = set(report.loc[report["selected_stem"].notna(), "selected_stem"])
	for stem in selected_stems:
		if stem not in present_stems:
			findings.append({"status": "REVIEW", "check": "SELECTED_TECH_ABSENT",
							 "message": f"{stem} is selected globally but has no {country} asset."})

	costs = report[report["investable"] & report["selected_stem"].notna()].drop_duplicates(
		"selected_stem").set_index("selected_stem")
	comparators = [
		("Hydrogen_CCGT", "Gas_CCGT_new", 0.80, "CAPEX"),
		("Hydrogen_OCGT", "Gas_OCGT_new", 0.80, "CAPEX"),
		("Steam_methane_reformer_CCS", "Steam_methane_reformer", 1.10, "CAPEX"),
	]
	for technology, reference, minimum_ratio, metric in comparators:
		if technology not in costs.index or reference not in costs.index:
			continue
		ratio = costs.at[technology, "applicable_capex"] / costs.at[reference, "applicable_capex"]
		if ratio < minimum_ratio:
			findings.append({
				"status": "REVIEW", "check": f"LOW_{metric}_VERSUS_COMPARATOR",
				"message": (f"{technology} {metric} is {ratio:.1%} of {reference}; "
							f"review cross-source assumptions (threshold {minimum_ratio:.0%}).")})

	smr = "Steam_methane_reformer"
	smr_ccs = "Steam_methane_reformer_CCS"
	if smr in costs.index and smr_ccs in costs.index:
		if costs.at[smr_ccs, "fixed_cost"] <= costs.at[smr, "fixed_cost"]:
			findings.append({
				"status": "REVIEW", "check": "CCS_FOM_NO_PREMIUM",
				"message": "SMR-CCS fixed O&M is not above unabated SMR (known reused-FOM assumption)."})

	return report, findings


def _markdown_table(rows: list[list[str]], headers: list[str]) -> list[str]:
	lines = ["| " + " | ".join(headers) + " |",
			 "| " + " | ".join("---" for _ in headers) + " |"]
	lines.extend("| " + " | ".join(row) + " |" for row in rows)
	return lines


def write_report(frames: dict, output_dir: Path, country: str = COUNTRY) -> tuple[Path, Path]:
	"""Write detailed CSV and readable Markdown reports, and print the headline checks."""
	report, findings = build_report(frames, country)
	csv_path = output_dir / f"investment-sense-checks-{country}.csv"
	md_path = output_dir / f"investment-sense-checks-{country}.md"
	report.to_csv(csv_path, index=False)

	inv = report[report["investable"]].sort_values(["status", "technology", "asset"])
	rows = []
	for _, row in inv.iterrows():
		if row["cap_status"] == "uncapped":
			cap = "uncapped"
		elif row["cap_scope"] == "country_distributed":
			cap = (f"{row['cap_headroom']:,.0f} {row['cap_unit']} asset allocation "
				   f"({row['source_total_ceiling']:,.0f} country ceiling)")
		else:
			cap = (f"{row['cap_headroom']:,.0f} {row['cap_unit']} "
				   f"({row['source_total_ceiling']:,.0f} total ceiling)")
		rows.append([row["technology"], f"{row['installed_mw']:,.0f} {row['capacity_basis']}",
					 f"{row['applicable_capex']:,.0f} {row['cost_basis']}",
					 f"{row['fixed_cost']:,.0f}", cap, row["status"], row["flags"] or "-"])

	fixed = report[(~report["investable"]) & report["installed_mw"].gt(0)].groupby(
		"technology", as_index=False).agg(assets=("asset", "size"), installed_mw=("installed_mw", "sum"))
	fixed_rows = [[row["technology"], str(int(row["assets"])), f"{row['installed_mw']:,.0f}"]
				  for _, row in fixed.sort_values("technology").iterrows()]

	lines = [f"# {country} investment input sense checks", "",
			 "These are input plausibility checks, not validation against an investment optimum.", "",
			 "## Investable technologies", ""]
	lines += _markdown_table(rows, ["Technology", "Installed model capacity", "CAPEX", "FOM / year",
									  "Investment room", "Status", "Flags"])
	lines += ["", "## Country-level review findings", ""]
	lines += ([f"- **{item['status']} {item['check']}**: {item['message']}" for item in findings]
			  or ["- No country-level review findings."])
	lines += ["", "## Fixed/non-investable technologies", ""]
	lines += _markdown_table(fixed_rows, ["Technology", "Assets", "Installed MW"])
	md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

	print(f"\n--- INVESTMENT SENSE CHECKS: {country} ---")
	print(f"investable assets: {len(inv)} | errors: {(inv['status'] == 'ERROR').sum()} | "
		  f"review: {(inv['status'] == 'REVIEW').sum()}")
	for item in findings:
		print(f"  [{item['status']}] {item['check']} - {item['message']}")
	print(f"reports: {csv_path.name}, {md_path.name}")
	return csv_path, md_path