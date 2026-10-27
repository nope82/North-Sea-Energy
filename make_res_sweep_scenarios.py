"""RES value sweep — Phase 2 scenario generator (sweep spec §2, §6).

Builds scenario input folders from a freshly built base year folder by scaling the
capacity of the NL VRE assets (Gate A decisions: NL-only perturbation; RES = the four
VRE categories) with the sweep formula:

    cap(asset, level) = cap_2030(asset) + level x (cap_year(asset) - cap_2030(asset))

Everything else stays BYTE-IDENTICAL: asset.csv is edited textually (only the capacity
field of matched rows is replaced), all other files are copied verbatim. This satisfies
the spec's Gate C requirement that a scenario diff touches only RES capacity rows.

Assets missing from the 2030 folder (e.g. hub folds that only exist later) take
cap_2030 = 0, so level=0 removes them entirely and level=1 reproduces the base.

Usage:
    python make_res_sweep_scenarios.py <year> <level> [<level> ...]
e.g.
    python make_res_sweep_scenarios.py 2050 0.00        # feasibility probe 1
    python make_res_sweep_scenarios.py 2035 1.25        # feasibility probe 2

Outputs scenarios/y<year>_l<level*100>/ + an appended scenarios/manifest.csv row.
Level 1.00 is the base itself — this script refuses to regenerate it (spec §2).
"""
from __future__ import annotations
import hashlib
import os
import re
import shutil
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent
# Optional relocation (defaults = the original layout): SWEEP_BASE_ROOT holds the base builds
# tulipa_input_north_sea_2026[_<year>], SWEEP_SCEN_DIR receives the level folders.
BASE_ROOT = Path(os.environ.get("SWEEP_BASE_ROOT", REPO))
SCEN_DIR = Path(os.environ.get("SWEEP_SCEN_DIR", REPO / "scenarios"))
# cap_2030 reference: the 2030 build in THIS repo (older copies kept it under
# "Inputs must run/"; that path is still honoured as a fallback so previously
# generated scenarios stay reproducible).
_CAP2030_CANDIDATES = [
    BASE_ROOT / "tulipa_input_north_sea_2026_2030" / "asset.csv",     # fresh build (relocatable)
    REPO / "Inputs Base Runs" / "2030" / "asset.csv",            # packaged delivery layout
    REPO / "Inputs must run" / "tulipa_input_north_sea_2026_2030" / "asset.csv",   # legacy copy
]
CAP2030_ASSET_CSV = next((p for p in _CAP2030_CANDIDATES if p.exists()),
                         _CAP2030_CANDIDATES[0])
if not CAP2030_ASSET_CSV.exists():
    raise SystemExit(
        "cap_2030 anchor not found — the sweep formula needs a 2030 build. Looked in:\n  "
        + "\n  ".join(str(p) for p in _CAP2030_CANDIDATES)
        + "\nBuild 2030 first (TYNDP_YEAR=2030 python run.py) — do NOT proceed without it, "
          "every level would silently anchor on the wrong capacities.")

# Gate A: NL-only, four VRE categories. Offshore pattern covers the zone asset AND the
# radial hub folds (NL00_Wind_Offshore_NL0*) — model_facts.md Cluster F trap #1.
RES_PATTERNS = [
    re.compile(r"^NL00_Wind_Onshore$"),
    re.compile(r"^NL00_Wind_Offshore(_[A-Z0-9]+)?$"),
    # hub mode (OFFSHORE_HUB_MODE="hub", correction sets C2-C4): Dutch hub wind sits on its own bus as
    # NL0x_Wind_Offshore / NLLL_Wind_Offshore — same Dutch offshore fleet, so it is scaled too
    re.compile(r"^NL[0-9A-Z]{2}_Wind_Offshore$"),
    re.compile(r"^NL00_Solar_Photovoltaic$"),
    re.compile(r"^NL00_Solar_Rooftop$"),
]


def is_res(asset: str) -> bool:
    return any(p.match(asset) for p in RES_PATTERNS)


def read_caps(asset_csv: Path) -> dict[str, float]:
    caps = {}
    lines = asset_csv.read_text().splitlines()
    header = lines[0].split(",")
    i_asset, i_cap = header.index("asset"), header.index("capacity")
    for ln in lines[1:]:
        f = ln.split(",")
        if len(f) > i_cap and is_res(f[i_asset]):
            caps[f[i_asset]] = float(f[i_cap] or 0.0)
    return caps


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


def generate(year: int, level: float) -> Path:
    if abs(level - 1.0) < 1e-9:
        sys.exit("level=1.00 is the existing base run — do not regenerate it (spec §2)")
    base = BASE_ROOT / f"tulipa_input_north_sea_2026{'' if year == 2040 else f'_{year}'}"
    if not base.is_dir():
        sys.exit(f"base folder {base.name} not found — rebuild the base first (run.py)")
    caps_y = read_caps(base / "asset.csv")
    caps_30 = read_caps(CAP2030_ASSET_CSV)
    if not caps_y:
        sys.exit("no NL VRE assets matched in the base — check RES_PATTERNS")

    scen_id = f"y{year}_l{round(level * 100):03d}"
    out = SCEN_DIR / scen_id
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)

    # copy everything verbatim except asset.csv
    for f in sorted(base.iterdir()):
        if f.name != "asset.csv":
            shutil.copy2(f, out / f.name)

    # textual edit of asset.csv: replace ONLY the capacity field of matched rows
    lines = (base / "asset.csv").read_text().splitlines(keepends=True)
    header = lines[0].rstrip("\n").split(",")
    i_asset, i_cap = header.index("asset"), header.index("capacity")
    n_changed, target_mw = 0, 0.0
    new_lines = [lines[0]]
    for ln in lines[1:]:
        eol = "\n" if ln.endswith("\n") else ""
        f = ln.rstrip("\n").split(",")
        a = f[i_asset]
        if is_res(a):
            c30 = caps_30.get(a, 0.0)          # absent in 2030 -> greenfield-by-TYNDP
            new_cap = c30 + level * (caps_y[a] - c30)
            if new_cap < 0:
                sys.exit(f"negative capacity for {a} at level {level} — formula misuse")
            f[i_cap] = f"{new_cap:.6g}"
            n_changed += 1
            target_mw += new_cap
            new_lines.append(",".join(f) + eol)
        else:
            new_lines.append(ln)
    (out / "asset.csv").write_text("".join(new_lines))

    # provenance + manifest
    (out / "provenance.txt").write_text(
        (base / "provenance.txt").read_text()
        + f"sweep_scenario: {scen_id} (level={level}, NL-only VRE, formula "
        f"cap_2030+level*(cap_{year}-cap_2030); {n_changed} rows changed)\n")
    manifest = SCEN_DIR / "manifest.csv"
    if not manifest.exists():
        manifest.write_text("scenario_id,year,level,cap_res_target_mw,n_rows_changed,"
                            "input_hash,base_hash\n")
    with open(manifest, "a") as fh:
        fh.write(f"{scen_id},{year},{level},{target_mw:.1f},{n_changed},"
                 f"{sha(out / 'asset.csv')},{sha(base / 'asset.csv')}\n")
    print(f"{scen_id}: {n_changed} NL VRE rows -> {target_mw / 1000:.2f} GW "
          f"(base {sum(caps_y.values()) / 1000:.2f} GW, 2030 floor "
          f"{sum(caps_30.get(a, 0.0) for a in caps_y) / 1000:.2f} GW)")
    return out


if __name__ == "__main__":
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    yr = int(sys.argv[1])
    for lv in sys.argv[2:]:
        generate(yr, float(lv))
