"""Capture the current pipeline outputs before changing schema handling."""
from __future__ import annotations

import argparse
import contextlib
import csv
import datetime
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import subprocess
import sys
import traceback


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def serializable(value):
    if isinstance(value, dict):
        return {str(key): serializable(item) for key, item in value.items()}
    if isinstance(value, (tuple, list, set)):
        return [serializable(item) for item in value]
    if isinstance(value, Path):
        return str(value)
    return value


def input_inventory(folder):
    inventory = []
    for path in sorted(folder.rglob("*")):
        if path.is_file():
            stat = path.stat()
            inventory.append(dict(path=path.relative_to(folder).as_posix(),
                                  bytes=stat.st_size, mtime_ns=stat.st_mtime_ns))
    return inventory


def main():
    repo = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=repo / "DATA_2026")
    parser.add_argument("--reference-dir", type=Path)
    parser.add_argument("--year", type=int, default=2040)
    parser.add_argument("--scenario", default="NT")
    parser.add_argument("--corrections", default="C3")
    args = parser.parse_args()
    data = args.data_dir.resolve()
    if not data.is_dir():
        parser.error(f"Data directory does not exist: {data}")
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    reference = (args.reference_dir or repo / "output" / f"migration_reference_{stamp}").resolve()
    if reference.exists():
        parser.error(f"Refusing to overwrite an existing reference: {reference}")
    os.environ.update(TYNDP_DATA_2026=str(data), TYNDP_YEAR=str(args.year),
                      TYNDP_SCENARIO=args.scenario, TYNDP_CORRECTIONS=args.corrections,
                      TULIPA_MODEL_MODE="investment_snapshot")
    import config
    import orchestrator
    import run

    reference.mkdir(parents=True)
    config.OUTPUT_DIR = reference / "csv"
    config.INTERMEDIATE_DIR = reference / "intermediate"
    manifest = dict(
        status="running", started=datetime.datetime.now().isoformat(),
        git_commit=subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip(),
        git_status=subprocess.check_output(["git", "status", "--porcelain"], cwd=repo, text=True),
        python=sys.version, executable=sys.executable,
        packages={dist.metadata["Name"]: dist.version for dist in importlib.metadata.distributions()
                  if dist.metadata["Name"]},
        settings={key: serializable(value) for key, value in vars(config).items() if key.isupper()},
        source_sha256={path.name: sha256(path) for path in sorted(repo.iterdir())
                       if path.is_file() and path.suffix in (".py", ".json", ".csv", ".jl")},
        input_inventory_kind="Relative path, size and mtime only; input contents are not hashed.",
        input_inventory=input_inventory(data),
        validation_scope="Full Python pipeline and guardrails; CSV columns checked against 0.23.2. No Julia solve.",
    )
    manifest_path = reference / "reference-manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2, default=str), encoding="utf-8")
    print(f"Reference: {reference}", flush=True)
    print(f"Running {args.scenario}/{args.year}, corrections={args.corrections}, schema=0.23.2.", flush=True)
    print(f"Pipeline output is recorded in {reference / 'run.log'}", flush=True)
    try:
        with (reference / "run.log").open("w", encoding="utf-8", buffering=1) as log:
            with contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
                try:
                    run.main()
                except BaseException:
                    traceback.print_exc()
                    raise
        spec = json.loads((repo / "input-schemas-0.23.2.json").read_text())
        outputs = {}
        for table, filename in orchestrator.FILENAME.items():
            path = config.OUTPUT_DIR / filename
            with path.open(newline="", encoding="utf-8-sig") as handle:
                reader = csv.reader(handle)
                columns = next(reader)
                if len(columns) != len(spec[table]) or set(columns) != set(spec[table]):
                    raise ValueError(f"0.23.2 column mismatch: {filename}")
                rows = sum(1 for row in reader)
            outputs[filename] = dict(rows=rows, columns=columns, bytes=path.stat().st_size,
                                     sha256=sha256(path))
        if input_inventory(data) != manifest["input_inventory"]:
            raise RuntimeError("Source-data inventory changed during the reference build")
        manifest.update(status="complete", outputs=outputs)
        print(f"PASS: {len(outputs)} CSV tables match the 0.23.2 column contract.", flush=True)
        print(f"Total CSV rows: {sum(item['rows'] for item in outputs.values()):,}", flush=True)
    except BaseException as error:
        manifest.update(status="failed", error=f"{type(error).__name__}: {error}")
        raise
    finally:
        manifest["finished"] = datetime.datetime.now().isoformat()
        manifest_path.write_text(json.dumps(manifest, indent=2, default=str), encoding="utf-8")
        print(f"Manifest: {manifest_path}", flush=True)


if __name__ == "__main__":
    main()