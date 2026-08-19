"""One-click runner for the TYNDP 2026 -> Tulipa pipeline.

Press the green Run button on THIS file (with Spyder's run directory set to
'the directory of the file being executed'). It builds every Tulipa CSV, writes
them to the output folder, runs a few sanity checks, and prints the audit lists.
"""
import config
import orchestrator
import guardrails
import investment_sense_checks
import data_validation


def main():
    print("=" * 70)
    print("TYNDP 2026 -> Tulipa  |  scenario:", getattr(config, "TYNDP_SCENARIO", "NT"),
            "| capacities:", config.SCENARIO, "| year:", config.SELECTED_YEAR,
            "| existing capacity year:", config.EXISTING_CAPACITY_YEAR,
            "| TYNDP2024 pathway:", config.TYNDP2024_PATHWAY,
            "| mode:", config.MODEL_MODE)
    print("Output folder:", config.OUTPUT_DIR.name)
    print("Data folder:", config.DATA_2026)
    print("=" * 70)

    print("\n--- DATA INPUT CHECKS ---")
    data_validation.check_sources()

    # ---- build everything -------------------------------------------------
    frames, ctx = orchestrator.assemble()

    data_validation.check_transformations(frames, ctx)
    data_validation.check_assembled(frames)

    # ---- input guardrails (stop the build on a CRITICAL/HIGH failure) -----
    guardrails.gate(frames)

    out = orchestrator.export(frames)

    # ---- investment input plausibility report ----------------------------
    if getattr(config, "ENABLE_INVESTMENT", False):
        investment_sense_checks.write_report(frames, out, country="NL")

    # ---- sanity checks ----------------------------------------------------
    print("\n--- SANITY CHECKS ---")
    asset_df = frames["asset"]
    flow_df = frames["flow"]
    n_assets = len(asset_df)
    n_flows = len(flow_df)
    n_consumers = int((asset_df["type"] == "consumer").sum()) if "type" in asset_df else 0
    peak_total = sum(ctx["peaks"].values()) if ctx.get("peaks") else 0.0

    print(f"assets written        : {n_assets}")
    print(f"  of which consumers  : {n_consumers}")
    print(f"flows written         : {n_flows}")
    print(f"e-demand nodes        : {ctx.get('e_nodes')}")
    print(f"h2-demand nodes       : {ctx.get('h2_nodes')}")
    print(f"total demand peak (MW): {peak_total:,.0f}")
    if ctx.get("missing_vre"):
        print(f"VRE assets w/o profile: {len(ctx['missing_vre'])}")

    # empty-table warnings (the silent failure mode)
    empties = [name for name, df in frames.items() if len(df) == 0]
    if empties:
        print("\n  ** WARNING - these tables came back EMPTY:", empties)
        print("  ** Usually means the data folder path, scenario token, or node")
        print("  ** codes don't match the files. Check config.py.")
    if n_assets == 0:
        print("\n  ** No assets at all - capacity extraction found nothing.")
        print("  ** Check DATA_2026 in config.py points at the real data folder.")

    # ---- audit lists ------------------------------------------------------
    print("\n--- INHERITED ASSUMPTIONS ---")
    for a in config.INHERITED_ASSUMPTIONS:
        print(" -", a)
    print("\n--- APPROXIMATIONS / DEVIATIONS ---")
    for a in config.APPROXIMATIONS:
        print(" -", a)

    print("\n" + "=" * 70)
    print("DONE. CSVs written to:", out)
    print("Weather note:", config.WEATHER_TAG)
    print("=" * 70)


if __name__ == "__main__":
    main()
