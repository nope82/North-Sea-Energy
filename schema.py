"""Load and align frames to the configured Tulipa output contract.

The configured schema is canonical: no column outside it, and declared non-null
defaults are materialized during alignment.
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
        frame.attrs["schema_defaults"] = {
            column: definition["default"]
            for column, definition in cols.items()
            if definition.get("default") is not None
        }
        templates[table] = frame
    return templates


def schema_columns(json_file=None) -> dict[str, list[str]]:
    path = json_file or config.TEMPLATE_JSON
    with open(path) as fh:
        spec = json.load(fh)
    return {t: list(cols.keys()) for t, cols in spec.items()}


def align_to_template(df: pd.DataFrame, template: pd.DataFrame) -> pd.DataFrame:
    """Keep only contract columns, in contract order; warn on anything dropped."""
    extra = [c for c in df.columns if c not in template.columns]
    if extra:
        print(f"  [schema] WARNING dropping non-contract columns: {extra}")
    out = df.reindex(columns=template.columns)
    for column, default in template.attrs.get("schema_defaults", {}).items():
        dtype = template[column].dtype
        if pd.api.types.is_object_dtype(dtype):
            values = out[column].astype(object)
            out[column] = values.where(values.notna(), default)
        else:
            values = pd.to_numeric(out[column], errors="coerce").astype(dtype)
            out[column] = values.fillna(default).astype(dtype)
    return out
