"""Load the Tulipa output-contract templates from input-schemas.json.

input-schemas.json is THE contract: no column outside it. This mirrors the
2024 functions.load_templates so downstream transforms are reusable as-is.
"""
from __future__ import annotations
import json
import pandas as pd
import config

_TYPE_MAP = {
    "VARCHAR": "object",
    "DOUBLE": "float64",
    "INTEGER": "Int64",      # nullable int (milestone/commission years may be NA mid-build)
    "BOOLEAN": "object",     # keep nullable; Tulipa reads true/false strings fine
    "TIMESTAMP": "datetime64[ns]",
}


def load_templates(json_file=None) -> dict[str, pd.DataFrame]:
    path = json_file or config.TEMPLATE_JSON
    with open(path) as fh:
        spec = json.load(fh)
    templates: dict[str, pd.DataFrame] = {}
    for table, cols in spec.items():
        frame = pd.DataFrame({c: pd.Series(dtype=_TYPE_MAP.get(d.get("type"), "object"))
                              for c, d in cols.items()})
        templates[table] = frame
    return templates


def schema_columns(json_file=None) -> dict[str, list[str]]:
    path = json_file or config.TEMPLATE_JSON
    with open(path) as fh:
        spec = json.load(fh)
    return {t: list(cols.keys()) for t, cols in spec.items()}


def materialize_defaults(frames: dict[str, pd.DataFrame], json_file=None) -> None:
    """Apply every non-null schema default before CSV export."""
    path = json_file or config.TEMPLATE_JSON
    with open(path) as fh:
        spec = json.load(fh)

    def boolean(value, default, table, column):
        if pd.isna(value) or value == "":
            return bool(default)
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)) and value in (0, 1):
            return bool(value)
        normalized = str(value).strip().lower()
        if normalized in {"true", "1"}:
            return True
        if normalized in {"false", "0"}:
            return False
        raise ValueError(f"{table}.{column}: invalid Boolean value {value!r}")

    for table, frame in frames.items():
        if table not in spec:
            continue
        for column, column_spec in spec[table].items():
            if "default" not in column_spec or column_spec["default"] is None:
                continue
            default = column_spec["default"]
            if column not in frame:
                frame[column] = default
                continue
            if column_spec.get("type") == "BOOLEAN":
                frame[column] = frame[column].map(
                    lambda value: boolean(value, default, table, column))
            else:
                frame[column] = frame[column].replace("", pd.NA).fillna(default)


def align_to_template(df: pd.DataFrame, template: pd.DataFrame) -> pd.DataFrame:
    """Keep only contract columns, in contract order; warn on anything dropped."""
    extra = [c for c in df.columns if c not in template.columns]
    if extra:
        print(f"  [schema] WARNING dropping non-contract columns: {extra}")
    out = df.reindex(columns=template.columns)
    return out
