"""Plot processed Tulipa output workbooks.

The functions in this module read the Excel reports created by
``workflow_tulipa_outputs.py`` and ``compare_cases.py`` and return both the matplotlib figure(s) and the
aggregated plotting data. Selectors use literal string matching so users can
change the node, asset, and flow scope without changing the chart code.
"""
from __future__ import annotations

import re
import zlib
from pathlib import Path
from typing import Iterable

import matplotlib.colors as mcolors
import matplotlib.pyplot as plt
from matplotlib.ticker import StrMethodFormatter
import pandas as pd
from capacity_inventory import BUCKET, category

# Constants for default paths and repository location. Modify to select the desired results to be plotted
REPO = Path(__file__).resolve().parent.parent
DEFAULT_ANALYSIS_DIR = (
    REPO / "tulipa_output" / "tulipa_output_prices_2040_fix_inv" / "analysis"
)
DEFAULT_COMPARISON_FILE = REPO / "output" / "case_comparison.xlsx"

# Stable colors keyed to the plotted component labels. Grouped plots use the
# BUCKET labels from capacity_inventory.py; individual-asset plots fall back to
# deterministic colors so a technology keeps the same color across figures.
TECHNOLOGY_COLORS = {
    "Wind_offshore": "#2F80ED",
    "Wind_onshore": "#6BAED6",
    "Solar": "#F2C94C",
    "Other_res": "#27AE60",
    "Hydro": "#56CCF2",
    "Hydro_storage": "#2D9CDB",
    "Nuclear": "#9B51E0",
    "Gas": "#F2994A",
    "Hydrogen": "#00A6A6",
    "Hydrogen supply (import)": "#1B998B",
    "Hydrogen storage": "#76C7C0",
    "Electrolyser": "#8BD3DD",
    "Battery": "#EB5757",
    "Coal": "#4F4F4F",
    "Other_nonres": "#828282",
    "Steam MR": "#B08968",
    "Synfuels": "#C77DFF",
    "Demand flexibility": "#A3A380",
    "Input E_Demand": "#6B7280",
    "Demand": "#6B7280",
    "Heat_pump": "#FF9F1C",
    "Heat sector": "#D4A373",
    "Other": "#BDBDBD",
    "Import": "#4E79A7",
    "Export": "#E15759",
    "(demand)": "#7F7F7F",
    "(fuel supply)": "#C9ADA7",
}
TECHNOLOGY_COLOR_ALIASES = {
    "Wind Offshore": "Wind_offshore",
    "Wind Onshore": "Wind_onshore",
    "Solar Photovoltaic": "Solar",
    "Solar Rooftop": "Solar",
    "Hydro Run of River": "Hydro",
    "Hydro Reservoir": "Hydro_storage",
    "Hydro Pumped Storage": "Hydro_storage",
    "Demand Side Response": "Demand flexibility",
}
FALLBACK_CMAPS = ("tab20", "tab20b", "tab20c")
MIN_COLOR_DISTANCE = 0.2  # RGB Euclidean distance, range 0..sqrt(3)
DEFAULT_LABEL_THRESHOLD = 0.5
MIN_LABEL_FRACTION = 0.035

# ---------Multiple helper functions for filtering, cleaning, and plotting Tulipa data.---------
def _as_list(value: str | Iterable[str] | None) -> list[str] | None:
    if value is None:
        return None
    if isinstance(value, str):
        return [value]
    return list(value)


def _matches(series: pd.Series, values: str | Iterable[str] | None,
             contains: bool = False, exclude: bool = False) -> pd.Series:
    values = _as_list(values)
    if not values:
        return pd.Series(True, index=series.index)
    text = series.fillna("").astype(str)
    if contains:
        result = pd.Series(False, index=series.index)
        for value in values:
            result |= text.str.contains(str(value), regex=False, na=False)
    else:
        result = text.isin([str(value) for value in values])
    return ~result if exclude else result


def _filter_column(df: pd.DataFrame, column: str, selected=None,
                   contains=None, exclude=None) -> pd.DataFrame:
    mask = _matches(df[column], selected)
    mask &= _matches(df[column], contains, contains=True)
    mask &= _matches(df[column], exclude, contains=True, exclude=True)
    return df.loc[mask].copy()


def _clean_asset_label(value: str) -> str:
    """Remove the node prefix and a trailing demand year from an asset label."""
    label = str(value).strip()
    label = label.split("_", 1)[1] if "_" in label else label
    label = re.sub(r"_?(?:E|H)_Demand_\d{4}$", "", label)
    return label.replace("_", " ").strip() or "Unknown"


def _clean_flow_label(value: str) -> str:
    parts = re.split(r"\s*→\s*|\s*->\s*", str(value), maxsplit=1)
    if len(parts) != 2:
        return _clean_asset_label(value)
    return " → ".join(_clean_asset_label(part) for part in parts)


def _component_label(value: str, group_technologies: bool = False) -> str:
    if group_technologies:
        return BUCKET.get(category(str(value)), "Other")
    return _clean_asset_label(value)


def _node_key(value: str) -> str:
    return str(value).split("_", 1)[0][:3]


def _require_columns(df: pd.DataFrame, columns: Iterable[str], source: str) -> None:
    missing = [column for column in columns if column not in df.columns]
    if missing:
        raise ValueError(f"{source} is missing required columns: {missing}")


def _analysis_path(analysis_dir: str | Path, filename: str) -> Path:
    path = Path(analysis_dir) / filename
    if not path.exists():
        raise FileNotFoundError(f"Processed workbook not found: {path}")
    return path


def _input_data_path(analysis_dir: str | Path,
                     input_data_dir: str | Path | None = None) -> Path:
    path = Path(input_data_dir) if input_data_dir is not None else Path(analysis_dir).parent / "input_data"
    if not path.exists():
        raise FileNotFoundError(f"Tulipa input_data folder not found: {path}")
    return path


def _save(fig, output_dir: str | Path | None, filename: str) -> None:
    if output_dir is not None:
        output_path = Path(output_dir)
        output_path.mkdir(parents=True, exist_ok=True)
        fig.savefig(output_path / filename, dpi=150, bbox_inches="tight")


def _component_colors(columns: Iterable[str]) -> list[str]:
    """Return one distinct color per plotted component, stable for a given label set."""
    labels = [str(column) for column in columns]
    pool = [mcolors.to_hex(color) for name in FALLBACK_CMAPS
            for color in plt.get_cmap(name).colors]
    # Extend with golden-ratio hues when a plot has more components than the colormaps.
    step = 0
    while len(pool) < len(labels) + len(TECHNOLOGY_COLORS):
        hsv = ((step * 0.618034) % 1.0, 0.55 + 0.3 * (step // 7 % 2), 0.6 + 0.3 * (step // 3 % 2))
        color = mcolors.to_hex(mcolors.hsv_to_rgb(hsv))
        if color not in pool:
            pool.append(color)
        step += 1
    colors: list[str | None] = [None] * len(labels)
    used: set[str] = set()
    # Reserved colors go first so fallback labels never take a known technology's color.
    for index, label in enumerate(labels):
        color_key = TECHNOLOGY_COLOR_ALIASES.get(label, label)
        color = TECHNOLOGY_COLORS.get(color_key)
        if color is not None and mcolors.to_hex(color) not in used:
            colors[index] = mcolors.to_hex(color)
            used.add(colors[index])
    for index, label in enumerate(labels):
        if colors[index] is not None:
            continue
        start = zlib.crc32(label.encode("utf-8")) % len(pool)
        candidates = [pool[(start + step) % len(pool)] for step in range(len(pool))]
        unused = [color for color in candidates if color not in used]
        # Prefer colors that are also visually distinct from those already assigned.
        distinct = [color for color in unused
                    if all(_color_distance(color, other) >= MIN_COLOR_DISTANCE for other in used)]
        colors[index] = (distinct or unused or [pool[start]])[0]
        used.add(colors[index])
    return colors


def _color_distance(first: str, second: str) -> float:
    return sum((a - b) ** 2 for a, b in zip(mcolors.to_rgb(first), mcolors.to_rgb(second))) ** 0.5


def _exclude_components(data: pd.DataFrame, exclude_components=None) -> pd.DataFrame:
    """Remove exact plotted component labels after aggregation."""
    components = _as_list(exclude_components)
    if not components:
        return data
    return data.drop(columns=[str(component) for component in components], errors="ignore")


def _require_plotly():
    try:
        import plotly.graph_objects as go
    except ImportError as exc:
        raise ImportError(
            "Interactive plots require Plotly. Install it with: python -m pip install plotly"
        ) from exc
    return go


def _html_filename(filename: str | None, default: str) -> str | None:
    if filename is None:
        return None
    path = Path(filename)
    if path.name:
        return str(path.with_suffix(".html"))
    return default


def _unit_from_ylabel(ylabel: str) -> str:
    match = re.search(r"\(([^)]+)\)", ylabel)
    return match.group(1) if match else ylabel


def _label_text_color(color) -> str:
    red, green, blue = mcolors.to_rgb(color)
    luminance = 0.2126 * red + 0.7152 * green + 0.0722 * blue
    return "#1F2933" if luminance > 0.62 else "white"


def _format_value_label(value: float) -> str:
    abs_value = abs(value)
    if abs_value >= 100:
        return f"{value:.0f}"
    if abs_value >= 10:
        return f"{value:.1f}".rstrip("0").rstrip(".")
    return f"{value:.2f}".rstrip("0").rstrip(".")


def _annotate_stacked_bars(ax, data: pd.DataFrame, colors: list,
                           label_threshold: float) -> None:
    if data.empty:
        return
    positive_totals = data.clip(lower=0).sum(axis=1)
    negative_totals = data.clip(upper=0).sum(axis=1)
    plot_span = float(positive_totals.max() - negative_totals.min())
    effective_threshold = max(label_threshold, plot_span * MIN_LABEL_FRACTION)
    positive_base = [0.0] * len(data.index)
    negative_base = [0.0] * len(data.index)
    x_positions = range(len(data.index))
    show_segment_labels = len(data.columns) > 1
    for column, color in zip(data.columns, colors):
        values = pd.to_numeric(data[column], errors="coerce").fillna(0.0)
        for row_number, value in enumerate(values.tolist()):
            if value >= 0:
                label_y = positive_base[row_number] + value / 2
                positive_base[row_number] += value
            else:
                label_y = negative_base[row_number] + value / 2
                negative_base[row_number] += value
            if not show_segment_labels or abs(value) < effective_threshold:
                continue
            ax.text(
                x_positions[row_number], label_y, _format_value_label(value),
                ha="center", va="center", fontsize=8, fontweight="semibold",
                color=_label_text_color(color), clip_on=True,
            )
    offset = plot_span * 0.018 if plot_span else 0.0
    for row_number, total in enumerate(positive_totals.tolist()):
        if abs(total) >= label_threshold:
            ax.text(
                x_positions[row_number], total + offset, _format_value_label(total),
                ha="center", va="bottom", fontsize=8, fontweight="bold",
                color="#263238", clip_on=False,
            )
    for row_number, total in enumerate(negative_totals.tolist()):
        if abs(total) >= label_threshold:
            ax.text(
                x_positions[row_number], total - offset, _format_value_label(total),
                ha="center", va="top", fontsize=8, fontweight="bold",
                color="#263238", clip_on=False,
            )


def _stacked_bar(data: pd.DataFrame, title: str, ylabel: str,
                 output_dir: str | Path | None = None, filename: str | None = None,
                 legend_title: str = "", show_labels: bool = True,
                 label_threshold: float = DEFAULT_LABEL_THRESHOLD):
    fig, ax = plt.subplots(figsize=(max(8, 1.1 * len(data.index)), 6))
    colors = _component_colors(data.columns)
    data.plot(kind="bar", stacked=True, ax=ax, width=0.82, color=colors)
    fig.patch.set_facecolor("white")
    ax.set_facecolor("#FBFCFE")
    ax.set_title(title, fontsize=14, fontweight="bold", pad=14)
    ax.set_xlabel("")
    ax.set_ylabel(ylabel, fontsize=10, fontweight="semibold")
    ax.axhline(0, color="#263238", linewidth=0.9)
    ax.grid(axis="y", color="#D8DEE9", linewidth=0.8, alpha=0.75)
    ax.grid(axis="x", visible=False)
    ax.set_axisbelow(True)
    ax.yaxis.set_major_formatter(StrMethodFormatter("{x:g}"))
    ax.tick_params(axis="x", labelrotation=0, labelsize=9, colors="#263238")
    ax.tick_params(axis="y", labelsize=9, colors="#263238")
    for spine in ("top", "right", "left"):
        ax.spines[spine].set_visible(False)
    ax.spines["bottom"].set_color("#B0BEC5")
    if show_labels:
        _annotate_stacked_bars(ax, data, colors, label_threshold)
    legend = ax.legend(title=legend_title, bbox_to_anchor=(1.02, 1), loc="upper left",
                       frameon=True, facecolor="white", edgecolor="#D8DEE9",
                       fontsize=9, title_fontsize=10)
    legend.get_frame().set_linewidth(0.8)
    ax.margins(y=0.08)
    fig.tight_layout()
    if filename:
        _save(fig, output_dir, filename)
    return fig, ax


def _interactive_stacked_bar(data: pd.DataFrame, title: str, ylabel: str,
                             output_dir: str | Path | None = None,
                             filename: str | None = None,
                             legend_title: str = ""):
    go = _require_plotly()
    fig = go.Figure()
    x_values = [str(value) for value in data.index]
    unit = _unit_from_ylabel(ylabel)
    for component, color in zip(data.columns, _component_colors(data.columns)):
        values = pd.to_numeric(data[component], errors="coerce").fillna(0.0)
        fig.add_trace(
            go.Bar(
                x=x_values,
                y=values.tolist(),
                name=str(component),
                marker_color=color,
                hovertemplate=(
                    "<b>%{x}</b><br>"
                    f"{component}: %{{y:.2f}} {unit}"
                    "<extra></extra>"
                ),
            )
        )
    fig.update_layout(
        title={"text": title, "x": 0.02, "xanchor": "left"},
        template="plotly_white",
        barmode="relative",
        bargap=0.18,
        xaxis_title="",
        yaxis_title=ylabel,
        legend_title_text=legend_title,
        hovermode="closest",
        margin={"l": 70, "r": 220, "t": 80, "b": 70},
        paper_bgcolor="white",
        plot_bgcolor="#FBFCFE",
        font={"family": "Arial, sans-serif", "size": 13, "color": "#263238"},
    )
    fig.update_xaxes(showgrid=False, zeroline=False)
    fig.update_yaxes(gridcolor="#D8DEE9", zeroline=True, zerolinecolor="#263238")
    if output_dir is not None and filename:
        output_path = Path(output_dir)
        output_path.mkdir(parents=True, exist_ok=True)
        fig.write_html(output_path / filename, include_plotlyjs="cdn")
    return fig

# Generation mix plots and data loading functions.
def load_generation_mix(analysis_dir: str | Path = DEFAULT_ANALYSIS_DIR) -> pd.DataFrame:
    path = _analysis_path(analysis_dir, "total_generation_mix.xlsx")
    df = pd.read_excel(path, sheet_name="All nodes")
    _require_columns(df, ["Node", "from_asset", "to_asset", "Total_Flow"], str(path))
    return df[["Node", "from_asset", "to_asset", "Total_Flow"]].copy()


def plot_generation_mix(
    analysis_dir: str | Path = DEFAULT_ANALYSIS_DIR,
    nodes: str | Iterable[str] | None = None,
    total: bool = False,
    from_asset=None,
    from_asset_contains=None,
    from_asset_exclude=None,
    to_asset=None,
    to_asset_contains=None,
    to_asset_exclude=None,
    group_technologies: bool = False,
    exclude_components=None,
    output_dir: str | Path | None = None,
    filename: str = "generation_mix.png",
    interactive: bool = False,
):
    """Plot generation by node or as one combined total, in TWh."""
    df = load_generation_mix(analysis_dir)
    df = _filter_column(df, "Node", selected=nodes)
    df = _filter_column(df, "from_asset", selected=from_asset,
                        contains=from_asset_contains, exclude=from_asset_exclude)
    df = _filter_column(df, "to_asset", selected=to_asset,
                        contains=to_asset_contains, exclude=to_asset_exclude)
    df["Total_Flow"] = pd.to_numeric(df["Total_Flow"], errors="coerce").fillna(0.0) / 1e6
    df["component"] = df["from_asset"].map(
        lambda value: _component_label(value, group_technologies))
    group_column = "scope" if total else "Node"
    df[group_column] = "Total" if total else df["Node"]
    data = df.groupby([group_column, "component"])["Total_Flow"].sum().unstack(fill_value=0.0)
    data = _exclude_components(data, exclude_components)
    data = data.sort_index()
    if interactive:
        fig = _interactive_stacked_bar(data, "Generation mix", "Generation (TWh)",
                                       output_dir, _html_filename(filename, "generation_mix.html"),
                                       "Source asset")
    else:
        fig, _ = _stacked_bar(data, "Generation mix", "Generation (TWh)",
                              output_dir, filename, "Source asset")
    return fig, data

# Investment capacity plots and data loading functions.
def load_investment_capacity(analysis_dir: str | Path = DEFAULT_ANALYSIS_DIR) -> pd.DataFrame:
    path = _analysis_path(analysis_dir, "investment_capacity.xlsx")
    df = pd.read_excel(path, sheet_name="Summary")
    _require_columns(df, ["asset", "investment_in_year", "total"], str(path))
    return df[["asset", "investment_in_year", "total"]].copy()


def load_initial_installed_capacity(
    analysis_dir: str | Path = DEFAULT_ANALYSIS_DIR,
    input_data_dir: str | Path | None = None,
) -> pd.DataFrame:
    """Load initial installed power capacity from input_data, in MW."""
    input_dir = _input_data_path(analysis_dir, input_data_dir)
    asset_path = input_dir / "asset.csv"
    both_path = input_dir / "asset-both.csv"
    for path in (asset_path, both_path):
        if not path.exists():
            raise FileNotFoundError(f"Required input_data file not found: {path}")

    assets = pd.read_csv(asset_path, usecols=lambda column: column in {"asset", "capacity", "type"})
    both = pd.read_csv(both_path, usecols=lambda column: column in {"asset", "initial_units"})
    _require_columns(assets, ["asset", "capacity"], str(asset_path))
    _require_columns(both, ["asset", "initial_units"], str(both_path))

    initial_units = (
        both.assign(initial_units=pd.to_numeric(both["initial_units"], errors="coerce").fillna(0.0))
        .groupby("asset", as_index=False)["initial_units"].sum()
    )
    installed = assets.merge(initial_units, on="asset", how="left")
    installed["initial_units"] = installed["initial_units"].fillna(0.0)
    installed["capacity"] = pd.to_numeric(installed["capacity"], errors="coerce").fillna(0.0)
    installed["initial_capacity"] = installed["capacity"] * installed["initial_units"]
    installed["Node"] = installed["asset"].map(_node_key)
    return installed[["Node", "asset", "capacity", "initial_units", "initial_capacity"]].copy()


def _installed_capacity_source(
    initial: pd.DataFrame,
    investments: pd.DataFrame,
) -> pd.DataFrame:
    """Compose full input capacity with incremental solver investments, in MW."""
    investment_by_asset = (
        investments[["asset", "investment_in_year"]]
        .assign(investment_in_year=lambda frame: pd.to_numeric(
            frame["investment_in_year"], errors="coerce").fillna(0.0))
        .groupby("asset", as_index=False)["investment_in_year"].sum()
    )
    source = initial[["asset", "initial_capacity"]].merge(
        investment_by_asset, on="asset", how="outer")
    source["initial_capacity"] = pd.to_numeric(
        source["initial_capacity"], errors="coerce").fillna(0.0)
    source["investment_in_year"] = pd.to_numeric(
        source["investment_in_year"], errors="coerce").fillna(0.0)
    source["installed_capacity"] = source["initial_capacity"] + source["investment_in_year"]
    return source[["asset", "initial_capacity", "investment_in_year", "installed_capacity"]]


def _installed_capacity_from_inputs(
    investments: pd.DataFrame,
    analysis_dir: str | Path = DEFAULT_ANALYSIS_DIR,
    input_data_dir: str | Path | None = None,
) -> pd.DataFrame:
    """Return installed capacity as input initial fleet plus new investments."""
    initial = load_initial_installed_capacity(analysis_dir, input_data_dir)
    return _installed_capacity_source(initial, investments)


def _investment_data(df: pd.DataFrame, nodes=None, assets=None,
                     asset_contains=None, asset_exclude=None, total=False,
                     group_technologies: bool = False,
                     value_column: str = "total", exclude_components=None) -> pd.DataFrame:
    df = _filter_column(df, "asset", selected=assets,
                        contains=asset_contains, exclude=asset_exclude)
    df["Node"] = df["asset"].map(_node_key)
    df = _filter_column(df, "Node", selected=nodes)
    df[value_column] = pd.to_numeric(df[value_column], errors="coerce").fillna(0.0) / 1e3
    df["component"] = df["asset"].map(
        lambda value: _component_label(value, group_technologies))
    group_column = "scope" if total else "Node"
    df[group_column] = "Total" if total else df["Node"]
    data = df.groupby([group_column, "component"])[value_column].sum().unstack(fill_value=0.0)
    return _exclude_components(data, exclude_components).sort_index()


def plot_investment_capacity(
    analysis_dir: str | Path = DEFAULT_ANALYSIS_DIR,
    input_data_dir: str | Path | None = None,
    nodes: str | Iterable[str] | None = None,
    total: bool = False,
    assets=None,
    asset_contains=None,
    asset_exclude=None,
    group_technologies: bool = False,
    exclude_components=None,
    include_initial_capacity: bool = True,
    output_dir: str | Path | None = None,
    investment_filename: str = "new_investments.png",
    capacity_filename: str = "installed_capacity.png",
    interactive: bool = False,
):
    """Create stacked GW plots for new investment and installed capacity."""
    source = load_investment_capacity(analysis_dir)
    capacity_source = (_installed_capacity_from_inputs(source, analysis_dir, input_data_dir)
                       if include_initial_capacity else source.copy())
    investment = _investment_data(source.copy(), nodes, assets, asset_contains,
                                                                    asset_exclude, total, group_technologies,
                                                                    "investment_in_year", exclude_components)
    capacity_value_column = "installed_capacity" if include_initial_capacity else "total"
    capacity = _investment_data(capacity_source, nodes, assets, asset_contains,
                                asset_exclude, total, group_technologies, capacity_value_column,
                                exclude_components)
    if interactive:
        investment_fig = _interactive_stacked_bar(
            investment, "New investments", "New investment (GW)", output_dir,
            _html_filename(investment_filename, "new_investments.html"), "Asset")
        capacity_fig = _interactive_stacked_bar(
            capacity, "Total installed capacity", "Installed capacity (GW)", output_dir,
            _html_filename(capacity_filename, "installed_capacity.html"), "Asset")
    else:
        investment_fig, _ = _stacked_bar(
            investment, "New investments", "New investment (GW)", output_dir,
            investment_filename, "Asset")
        capacity_fig, _ = _stacked_bar(
            capacity, "Total installed capacity", "Installed capacity (GW)", output_dir,
            capacity_filename, "Asset")
    return {"investment": (investment_fig, investment), "capacity": (capacity_fig, capacity)}


# Input electricity demand plots and data loading functions.
def load_input_electricity_demand(
    analysis_dir: str | Path = DEFAULT_ANALYSIS_DIR,
    input_data_dir: str | Path | None = None,
    demand_type: str = "E_Demand",
) -> pd.DataFrame:
    """Load input electricity demand totals by asset, in TWh."""
    input_dir = _input_data_path(analysis_dir, input_data_dir)
    milestone_path = input_dir / "asset-milestone.csv"
    links_path = input_dir / "assets-profiles.csv"
    profiles_path = input_dir / "profiles-rep-periods.csv"
    for path in (milestone_path, links_path, profiles_path):
        if not path.exists():
            raise FileNotFoundError(f"Required input_data file not found: {path}")

    milestones = pd.read_csv(milestone_path, usecols=["asset", "milestone_year", "peak_demand"])
    _require_columns(milestones, ["asset", "milestone_year", "peak_demand"], str(milestone_path))
    demand_assets = milestones[
        milestones["asset"].astype(str).str.contains(f"_{demand_type}_", case=False, na=False)
        & ~milestones["asset"].astype(str).str.contains("_ENS", case=False, na=False)
        & ~milestones["asset"].astype(str).str.contains("_Boiler", case=False, na=False)
    ].copy()
    if demand_assets.empty:
        return pd.DataFrame(columns=[
            "Node", "asset", "demand_type", "milestone_year", "Total_Demand_TWh"])

    links = pd.read_csv(links_path, usecols=["asset", "profile_name", "profile_type"])
    _require_columns(links, ["asset", "profile_name", "profile_type"], str(links_path))
    links = links[links["profile_type"].astype(str).str.lower().eq("demand")].copy()
    demand_assets = demand_assets.merge(links[["asset", "profile_name"]], on="asset", how="inner")
    if demand_assets.empty:
        return pd.DataFrame(columns=[
            "Node", "asset", "demand_type", "milestone_year", "Total_Demand_TWh"])

    needed_profiles = set(demand_assets["profile_name"].dropna().astype(str))
    profile_sums = []
    for chunk in pd.read_csv(
        profiles_path,
        usecols=["profile_name", "milestone_year", "value"],
        chunksize=2_000_000,
    ):
        chunk = chunk[chunk["profile_name"].astype(str).isin(needed_profiles)]
        if chunk.empty:
            continue
        chunk["value"] = pd.to_numeric(chunk["value"], errors="coerce").fillna(0.0)
        profile_sums.append(
            chunk.groupby(["profile_name", "milestone_year"], as_index=False)["value"].sum()
        )
    if not profile_sums:
        demand_assets["profile_sum"] = 0.0
    else:
        profile_totals = (
            pd.concat(profile_sums, ignore_index=True)
            .groupby(["profile_name", "milestone_year"], as_index=False)["value"].sum()
            .rename(columns={"value": "profile_sum"})
        )
        demand_assets = demand_assets.merge(
            profile_totals, on=["profile_name", "milestone_year"], how="left")
    demand_assets["profile_sum"] = pd.to_numeric(
        demand_assets["profile_sum"], errors="coerce").fillna(0.0)
    demand_assets["peak_demand"] = pd.to_numeric(
        demand_assets["peak_demand"], errors="coerce").fillna(0.0)
    demand_assets["Total_Demand_TWh"] = demand_assets["peak_demand"] * demand_assets["profile_sum"] / 1e6
    demand_assets["Node"] = demand_assets["asset"].map(_node_key)
    demand_assets["demand_type"] = demand_type
    return demand_assets[["Node", "asset", "demand_type", "milestone_year", "Total_Demand_TWh"]].copy()


def plot_input_electricity_demand(
    analysis_dir: str | Path = DEFAULT_ANALYSIS_DIR,
    input_data_dir: str | Path | None = None,
    nodes: str | Iterable[str] | None = None,
    total: bool = False,
    assets=None,
    asset_contains=None,
    asset_exclude=None,
    exclude_components=None,
    output_dir: str | Path | None = None,
    filename: str = "input_electricity_demand.png",
    interactive: bool = False,
):
    """Plot input electricity demand by node or as one combined total, in TWh."""
    df = load_input_electricity_demand(analysis_dir, input_data_dir)
    df = _filter_column(df, "Node", selected=nodes)
    df = _filter_column(df, "asset", selected=assets,
                        contains=asset_contains, exclude=asset_exclude)
    group_column = "scope" if total else "Node"
    df[group_column] = "Total" if total else df["Node"]
    df["component"] = "Input E_Demand"
    data = df.groupby([group_column, "component"])["Total_Demand_TWh"].sum().unstack(fill_value=0.0)
    data = _exclude_components(data, exclude_components)
    data = data.sort_index()
    if interactive:
        fig = _interactive_stacked_bar(
            data, "Input electricity demand", "Demand (TWh)", output_dir,
            _html_filename(filename, "input_electricity_demand.html"), "Demand")
    else:
        fig, _ = _stacked_bar(
            data, "Input electricity demand", "Demand (TWh)", output_dir,
            filename, "Demand")
    return fig, data


# Electricity balance plots and data loading functions.
def load_electricity_balance(analysis_dir: str | Path = DEFAULT_ANALYSIS_DIR,
                             sheet_name: str | None = None) -> dict[str, pd.DataFrame] | pd.DataFrame:
    path = _analysis_path(analysis_dir, "electricity_balance.xlsx")
    if sheet_name is None:
        return {name: pd.read_excel(path, sheet_name=name) for name in pd.ExcelFile(path).sheet_names}
    return pd.read_excel(path, sheet_name=sheet_name)


def _balance_component(flow: str, node: str,
                       group_technologies: bool = False) -> tuple[str, float] | None:
    if flow in {"Import", "Export"}:
        return flow, 1.0 if flow == "Import" else -1.0
    parts = re.split(r"\s*→\s*|\s*->\s*", str(flow), maxsplit=1)
    if len(parts) != 2:
        return None
    source, target = parts
    source_node = _node_key(source)
    target_node = _node_key(target)
    if source_node != node and target_node != node:
        return None
    source_is_demand = "_E_Demand" in source
    target_is_demand = "_E_Demand" in target
    if source_node != target_node:
        return None
    if target_is_demand and not source_is_demand:
        return _component_label(source, group_technologies), 1.0
    if source_is_demand and not target_is_demand:
        return _component_label(target, group_technologies), -1.0
    return None


def plot_electricity_balance(
    analysis_dir: str | Path = DEFAULT_ANALYSIS_DIR,
    node: str | None = None,
    input_data_dir: str | Path | None = None,
    flows=None,
    flow_contains=None,
    flow_exclude=None,
    group_technologies: bool = False,
    exclude_components=None,
    include_input_demand: bool = True,
    output_dir: str | Path | None = None,
    filename: str | None = None,
    interactive: bool = False,
):
    """Plot one electricity-balance sheet, with production positive and demand negative."""
    workbook = _analysis_path(analysis_dir, "electricity_balance.xlsx")
    sheets = pd.ExcelFile(workbook).sheet_names
    if node is None:
        if len(sheets) != 1:
            raise ValueError(f"Select one balance sheet with node=; available sheets: {sheets}")
        node = sheets[0]
    if node not in sheets:
        raise ValueError(f"Balance sheet {node!r} not found; available sheets: {sheets}")
    df = pd.read_excel(workbook, sheet_name=node)
    value_columns = [column for column in df.columns if column != "time_block_start"]
    selected = pd.Series(value_columns)
    selected = selected[_matches(selected, flows).to_numpy()]
    selected = selected[_matches(selected, flow_contains, contains=True).to_numpy()]
    selected = selected[_matches(selected, flow_exclude, contains=True, exclude=True).to_numpy()]
    components: dict[str, float] = {}
    for flow in selected.tolist():
        classified = _balance_component(flow, node, group_technologies)
        if classified is None:
            continue
        label, sign = classified
        values = pd.to_numeric(df[flow], errors="coerce").fillna(0.0)
        components[label] = components.get(label, 0.0) + sign * float(values.sum()) / 1e6
    data = pd.DataFrame([components], index=[node]).fillna(0.0)
    if include_input_demand:
        demand = load_input_electricity_demand(analysis_dir, input_data_dir)
        node_demand = demand.loc[demand["Node"].eq(node), "Total_Demand_TWh"].sum()
        if node_demand:
            data["Input E_Demand"] = -float(node_demand)
    data = _exclude_components(data, exclude_components)
    if filename is None:
        filename = f"electricity_balance_{node}.png"
    if interactive:
        fig = _interactive_stacked_bar(
            data, f"Electricity balance: {node}", "Energy (TWh)", output_dir,
            _html_filename(filename, f"electricity_balance_{node}.html"), "Flow contribution")
    else:
        fig, _ = _stacked_bar(data, f"Electricity balance: {node}", "Energy (TWh)",
                              output_dir, filename, "Flow contribution")
    return fig, data


# Case comparison plots reading the workbook written by compare_cases.py.
def load_comparison_sheet(comparison_file: str | Path, sheet_name: str,
                          required_columns: Iterable[str]) -> pd.DataFrame:
    path = Path(comparison_file)
    if not path.exists():
        raise FileNotFoundError(f"Comparison workbook not found: {path}")
    df = pd.read_excel(path, sheet_name=sheet_name)
    _require_columns(df, required_columns, f"{path} [{sheet_name}]")
    return df


def _comparison_data(df: pd.DataFrame, asset_column: str, value_column: str, scale: float,
                     nodes=None, cases=None, total: bool = False,
                     group_technologies: bool = False,
                     exclude_components=None) -> pd.DataFrame:
    """Pivot a long comparison sheet to one bar per (node, case) and one column per component."""
    df = df.copy()
    df["case"] = df["case"].astype(str)
    df["Node"] = df["Node"].astype(str)
    df = _filter_column(df, "Node", selected=nodes)
    df = _filter_column(df, "case", selected=cases)
    case_order = [str(c) for c in _as_list(cases)] if cases else list(dict.fromkeys(df["case"]))
    if total:
        df["Node"] = "Total"
        node_order = ["Total"]
    else:
        node_order = [str(n) for n in _as_list(nodes)] if nodes else sorted(df["Node"].unique())
    df[value_column] = pd.to_numeric(df[value_column], errors="coerce").fillna(0.0) / scale
    df["component"] = df[asset_column].map(
        lambda value: _component_label(value, group_technologies))
    data = (df.groupby(["Node", "case", "component"])[value_column].sum()
            .unstack(fill_value=0.0))
    order = [(node, case) for node in node_order for case in case_order if (node, case) in data.index]
    data = data.reindex(order)
    data.index = [case if total else f"{node}\n{case}" for node, case in order]
    return _exclude_components(data, exclude_components)


def _plot_comparison(data: pd.DataFrame, title: str, ylabel: str, legend_title: str,
                     output_dir, filename: str, interactive: bool):
    if interactive:
        # Plotly tick labels need <br> instead of newlines.
        html_data = data.rename(index=lambda label: str(label).replace("\n", "<br>"))
        return _interactive_stacked_bar(html_data, title, ylabel, output_dir,
                                        _html_filename(filename, "comparison.html"), legend_title)
    fig, _ = _stacked_bar(data, title, ylabel, output_dir, filename, legend_title)
    return fig


def plot_investment_comparison(
    comparison_file: str | Path = DEFAULT_COMPARISON_FILE,
    value_column: str = "total",
    nodes: str | Iterable[str] | None = None,
    cases: str | Iterable[str] | None = None,
    total: bool = False,
    assets=None,
    asset_contains=None,
    asset_exclude=None,
    group_technologies: bool = False,
    exclude_components=None,
    merge_offshore_hubs: bool = True,
    output_dir: str | Path | None = None,
    filename: str | None = None,
    interactive: bool = False,
):
    """Stacked GW comparison of installed capacity or new investment across cases."""
    labels = {"total": ("Installed capacity", "Installed capacity (GW)"),
              "investment_in_year": ("New investments", "New investment (GW)")}
    if value_column not in labels:
        raise ValueError(f"value_column must be one of {sorted(labels)}")
    df = load_comparison_sheet(comparison_file, "investment_capacity",
                               ["case", "Node", "asset", value_column])
    df = _filter_column(df, "asset", selected=assets,
                        contains=asset_contains, exclude=asset_exclude)
    if merge_offshore_hubs:
        # Hub assets like NL00_Wind_Offshore_NLLL already carry their node in the prefix.
        df["asset"] = df["asset"].astype(str).str.replace(
            r"(_Wind_Offshore)_[A-Za-z0-9]+$", r"\1", regex=True)
    data = _comparison_data(df, "asset", value_column, 1e3, nodes, cases, total,
                            group_technologies, exclude_components)
    title, ylabel = labels[value_column]
    filename = filename or f"investment_comparison_{value_column}.png"
    fig = _plot_comparison(data, f"{title}: case comparison", ylabel, "Asset",
                           output_dir, filename, interactive)
    return fig, data


def plot_generation_mix_comparison(
    comparison_file: str | Path = DEFAULT_COMPARISON_FILE,
    nodes: str | Iterable[str] | None = None,
    cases: str | Iterable[str] | None = None,
    total: bool = False,
    from_asset=None,
    from_asset_contains=None,
    from_asset_exclude=None,
    to_asset=None,
    to_asset_contains=None,
    to_asset_exclude=None,
    group_technologies: bool = False,
    exclude_components=None,
    output_dir: str | Path | None = None,
    filename: str = "generation_mix_comparison.png",
    interactive: bool = False,
):
    """Stacked TWh comparison of the generation mix across cases."""
    df = load_comparison_sheet(comparison_file, "total_generation_mix",
                               ["case", "Node", "from_asset", "to_asset", "Total_Flow"])
    df = _filter_column(df, "from_asset", selected=from_asset,
                        contains=from_asset_contains, exclude=from_asset_exclude)
    df = _filter_column(df, "to_asset", selected=to_asset,
                        contains=to_asset_contains, exclude=to_asset_exclude)
    data = _comparison_data(df, "from_asset", "Total_Flow", 1e6, nodes, cases, total,
                            group_technologies, exclude_components)
    fig = _plot_comparison(data, "Generation mix: case comparison", "Generation (TWh)",
                           "Source asset", output_dir, filename, interactive)
    return fig, data


def plot_flex_demand_comparison(
    comparison_file: str | Path = DEFAULT_COMPARISON_FILE,
    nodes: str | Iterable[str] | None = None,
    cases: str | Iterable[str] | None = None,
    total: bool = False,
    from_asset=None,
    from_asset_contains=None,
    from_asset_exclude=None,
    to_asset=None,
    to_asset_contains=None,
    to_asset_exclude=None,
    group_technologies: bool = False,
    exclude_components=None,
    output_dir: str | Path | None = None,
    filename: str = "flex_demand_comparison.png",
    interactive: bool = False,
):
    """Stacked TWh comparison of endogenous flexible electricity demand across cases."""
    df = load_comparison_sheet(comparison_file, "total_endogenous_flex_demand",
                               ["case", "Node", "from_asset", "to_asset", "Total_Flow"])
    df = _filter_column(df, "from_asset", selected=from_asset,
                        contains=from_asset_contains, exclude=from_asset_exclude)
    df = _filter_column(df, "to_asset", selected=to_asset,
                        contains=to_asset_contains, exclude=to_asset_exclude)
    # from_asset is always the node's E_Demand hub, so the consumer is in to_asset.
    data = _comparison_data(df, "to_asset", "Total_Flow", 1e6, nodes, cases, total,
                            group_technologies, exclude_components)
    fig = _plot_comparison(data, "Endogenous flexible demand: case comparison", "Demand (TWh)",
                           "Flexible demand asset", output_dir, filename, interactive)
    return fig, data


def main() -> None:
    # Edit this block to select the data scope before running this file.
    analysis_dir = DEFAULT_ANALYSIS_DIR
    output_dir = REPO / "output" / "plots"
    nodes = None   # List of nodes to include in the plots; None = all nodes, OR ["NL0","BE0","DE0"]
    total = True   # True/False: Whether to plot the total of all nodes.
    balance_node = "NL0"  #Select the node to use as the balance node in the electricity balance plot. Only one Node can be selected.
    group_technologies = True # If group technology by type
    output_format = "both"  # "static", "interactive", or "both" for the output plots

    # Select with True which plots to produce:
    run_generation_mix = True
    run_investment_capacity = True
    run_input_electricity_demand = True
    run_electricity_balance = True
    run_investment_comparison = True
    run_generation_mix_comparison = True
    run_flex_demand_comparison = True

    # Case comparison settings (workbook from compare_cases.py)
    comparison_file = DEFAULT_COMPARISON_FILE
    comparison_cases = None  # None = all cases in the workbook
    comparison_nodes = nodes
    comparison_value_column = "total"  # "total" or "investment_in_year"

    # Select (if applicable) filters for the plots
    generation_filters = {
        "from_asset_contains": None,
        "from_asset_exclude": None,
        "to_asset_contains": None,
        "to_asset_exclude": None,
        "exclude_components": None,
    }
    investment_filters = {
        "asset_contains": None,
        "asset_exclude": ["_E_Demand",
        "_H2_Demand",
        "_Import",
        "Demand_Side_Response",
        "_heat",
        "heatpump",
        "H2_Storage",
        "Steam_methane_reformer",
        "Synfuel",
        "Synthesis",
        "ELiq",],
        "exclude_components": None,
    }
    flex_demand_filters = {
        "from_asset_contains": None,
        "from_asset_exclude": None,
        "to_asset_contains": None,
        "to_asset_exclude": None,
        "exclude_components": None,
    }
    demand_filters = {
        "asset_contains": None,
        "asset_exclude": None,
        "exclude_components": None,
    }
    balance_filters = {
        "flow_contains": None,
        "flow_exclude": None,
        "exclude_components": None,
        "include_input_demand": True,
    }

    if output_format not in {"static", "interactive", "both"}:
        raise ValueError("output_format must be 'static', 'interactive', or 'both'")
    output_modes = [False, True] if output_format == "both" else [output_format == "interactive"]

    for interactive in output_modes:
        if run_generation_mix:
            plot_generation_mix(
                analysis_dir=analysis_dir,
                nodes=nodes,
                total=total,
                group_technologies=group_technologies,
                output_dir=output_dir,
                interactive=interactive,
                **generation_filters,
            )
        if run_investment_capacity:
            plot_investment_capacity(
                analysis_dir=analysis_dir,
                nodes=nodes,
                total=total,
                group_technologies=group_technologies,
                output_dir=output_dir,
                interactive=interactive,
                **investment_filters,
            )
        if run_input_electricity_demand:
            plot_input_electricity_demand(
                analysis_dir=analysis_dir,
                nodes=nodes,
                total=total,
                output_dir=output_dir,
                interactive=interactive,
                **demand_filters,
            )
        if run_electricity_balance:
            plot_electricity_balance(
                analysis_dir=analysis_dir,
                node=balance_node,
                group_technologies=group_technologies,
                output_dir=output_dir,
                interactive=interactive,
                **balance_filters,
            )
        if run_investment_comparison:
            plot_investment_comparison(
                comparison_file=comparison_file,
                value_column=comparison_value_column,
                nodes=comparison_nodes,
                cases=comparison_cases,
                total=total,
                group_technologies=group_technologies,
                output_dir=output_dir,
                interactive=interactive,
                **investment_filters,
            )
        if run_generation_mix_comparison:
            plot_generation_mix_comparison(
                comparison_file=comparison_file,
                nodes=comparison_nodes,
                cases=comparison_cases,
                total=total,
                group_technologies=group_technologies,
                output_dir=output_dir,
                interactive=interactive,
                **generation_filters,
            )
        if run_flex_demand_comparison:
            plot_flex_demand_comparison(
                comparison_file=comparison_file,
                nodes=comparison_nodes,
                cases=comparison_cases,
                total=total,
                group_technologies=group_technologies,
                output_dir=output_dir,
                interactive=interactive,
                **flex_demand_filters,
            )


if __name__ == "__main__":
    main()
