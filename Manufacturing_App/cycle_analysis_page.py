"""
cycle_analysis_page.py

Cycle Analysis page for the Dash app.

Allows free-form scatter plot exploration of cycle and stage time data.
Each point is one cycle. Axes, color coding, and filters are all
user-selectable.

Import in app.py and call register_callbacks(app).
"""

import datetime as dt
import io
import tempfile
import os

import numpy as np
import pandas as pd
import plotly.graph_objects as go

import dash
from dash import dcc, html, dash_table, Input, Output, State, ctx
import dash_bootstrap_components as dbc

from analytics import get_connection, get_cycles_for_explorer, get_operators_by_shift
import fit_tools as ft

import yaml
from nav import navbar

# DB_PATH = "C:/Users/Ryan.Larson/Documents/Rockwell Manufacturing Database/manufacturing.db"
CONFIG_FILE = 'config_vars.yaml'

with open(CONFIG_FILE, 'r') as file:
    config_data = yaml.safe_load(file)
    DB_PATH = config_data['db_path']
MOLDS   = ["Brown", "Purple", "Red", "Pink", "Orange", "Green"]

# ---------------------------------------------------------------------------
# Axis options
# ---------------------------------------------------------------------------

Y_AXIS_OPTIONS = [
    {"label": "Cycle Time (min)",  "value": "cycle_time"},
    {"label": "Layup Time (min)",  "value": "layup_time"},
    {"label": "Close Time (min)",  "value": "close_time"},
    {"label": "Resin Time (min)",  "value": "resin_time"},
]

X_AXIS_OPTIONS = [
    {"label": "Date / Time",          "value": "cycle_timestamp"},
    {"label": "Time of Day (hour)",   "value": "hour_of_day"},
    {"label": "Day of Week",          "value": "day_name"},
    {"label": "Cycle Time (min)",     "value": "cycle_time"},
    {"label": "Layup Time (min)",     "value": "layup_time"},
    {"label": "Close Time (min)",     "value": "close_time"},
    {"label": "Resin Time (min)",     "value": "resin_time"},
    {"label": "Bag Lifetime Cycles",  "value": "bag_cycles"},
    {"label": "Bag Days in Service",  "value": "bag_days"},
    {"label": "Operator Experience (years)",
                                       "value": "operator_experience_years"},
]

COLOR_OPTIONS = [
    {"label": "None",        "value": "none"},
    {"label": "Mold",        "value": "mold_name"},
    {"label": "Operator",    "value": "operator_name"},
    {"label": "Shift",       "value": "shift"},
    {"label": "Day of Week", "value": "day_name"},
    {"label": "Bag",         "value": "bag_label"},
]

# Ordered categories for day-of-week axis/color
DAY_ORDER = ["Monday", "Tuesday", "Wednesday",
             "Thursday", "Friday", "Saturday", "Sunday"]

# Color palette for categorical traces
PALETTE = [
    "#2563eb", "#dc2626", "#16a34a", "#d97706",
    "#7c3aed", "#0891b2", "#be185d", "#65a30d",
    "#f59e0b", "#6366f1", "#14b8a6", "#f43f5e",
]

# Bags can number up to 99, so they get a larger palette than other
# categories (colors still repeat if more than 24 bags are shown at once --
# use the Bag filter to narrow the view).
try:
    from plotly.colors import qualitative as _q
    BAG_PALETTE = list(_q.Dark24)
except Exception:
    BAG_PALETTE = PALETTE


def _category_color(color_col, cat, j):
    """Color for the j-th category when coloring by color_col."""
    if color_col == "bag_label":
        return "#94a3b8" if cat == "No bag" else BAG_PALETTE[j % len(BAG_PALETTE)]
    return PALETTE[j % len(PALETTE)]


# Mold colors match the physical mold color names
MOLD_COLORS = {
    "Brown":  "#92400e",
    "Purple": "#7c3aed",
    "Red":    "#dc2626",
    "Pink":   "#db2777",
    "Orange": "#ea580c",
    "Green":  "#16a34a",
}

# ---------------------------------------------------------------------------
# Shared styles
# ---------------------------------------------------------------------------

LABEL = {
    "fontSize": "11px", "fontWeight": "600", "color": "#475569",
    "letterSpacing": "0.06em", "textTransform": "uppercase",
    "marginBottom": "6px", "display": "block",
}

PANEL = {
    "backgroundColor": "#ffffff",
    "border": "1px solid #e2e8f0",
    "borderRadius": "8px",
    "padding": "16px",
    "marginBottom": "12px",
}

INPUT_STYLE = {
    "width": "100%", "padding": "7px 10px",
    "fontFamily": "Inter, sans-serif", "fontSize": "13px",
    "color": "#1e293b", "backgroundColor": "#ffffff",
    "border": "1px solid #cbd5e1", "borderRadius": "6px",
    "outline": "none",
}


# ---------------------------------------------------------------------------
# Plot builder
# ---------------------------------------------------------------------------

def build_scatter(df: pd.DataFrame, x_col: str, y_col: str,
                  color_col: str) -> go.Figure:
    """
    Build an interactive Plotly scatter plot from the explorer DataFrame.

    Points have lowered opacity (0.35) so dense regions show their
    density naturally through overlapping colour rather than a solid block.
    When coloring by mold, uses the actual mold colors.
    When x-axis is cycle_timestamp, Plotly renders a proper time axis.
    """
    fig = go.Figure()

    if df is None or df.empty:
        fig.update_layout(
            title=dict(text="Set filters and click Run",
                       font=dict(size=14, color="#64748b")),
            paper_bgcolor="#ffffff", plot_bgcolor="#f8fafc", height=520,
        )
        return fig

    # Drop rows missing either axis value
    plot_df = df.dropna(subset=[x_col, y_col]).copy()

    if plot_df.empty:
        fig.update_layout(
            title=dict(text="No data for the selected axes and filters.",
                       font=dict(size=14, color="#64748b")),
            paper_bgcolor="#ffffff", plot_bgcolor="#f8fafc", height=520,
        )
        return fig

    x_label = next((o["label"] for o in X_AXIS_OPTIONS if o["value"] == x_col),
                   x_col)
    y_label = next((o["label"] for o in Y_AXIS_OPTIONS if o["value"] == y_col),
                   y_col)

    def make_trace(subset, name, color):
        return go.Scatter(
            x=subset[x_col],
            y=subset[y_col],
            mode="markers",
            name=name,
            marker=dict(color=color, size=5, opacity=0.35),
            hovertemplate=(
                f"{x_label}: %{{x}}<br>"
                f"{y_label}: %{{y:.2f}} min<br>"
                "Mold: %{customdata[1]}<br>"
                "Operator: %{customdata[2]}<br>"
                "Shift: %{customdata[3]}<br>"
                "Bag: %{customdata[5]}<br>"
                "Time: %{customdata[4]}"
                "<extra></extra>"
            ),
            # customdata[0] = cycle_id, used to match selected points back
            # to the stored DataFrame without re-querying the database.
            customdata=subset[["cycle_id", "mold_name", "operator_name",
                                "shift", "cycle_timestamp",
                                "bag_label"]].values,
        )

    if color_col == "none" or color_col not in plot_df.columns:
        fig.add_trace(make_trace(plot_df, "All cycles", "#2563eb"))

    elif color_col == "mold_name":
        # Use actual mold colors
        for mold_name in sorted(plot_df["mold_name"].dropna().unique()):
            color  = MOLD_COLORS.get(mold_name, "#64748b")
            subset = plot_df[plot_df["mold_name"] == mold_name]
            fig.add_trace(make_trace(subset, mold_name, color))

    else:
        # Generic categorical coloring
        if color_col == "day_name":
            categories = [d for d in DAY_ORDER
                          if d in plot_df[color_col].unique()]
        else:
            categories = sorted(plot_df[color_col].dropna().unique())

        for j, cat in enumerate(categories):
            color  = _category_color(color_col, cat, j)
            subset = plot_df[plot_df[color_col] == cat]
            fig.add_trace(make_trace(subset, str(cat), color))

    # Axis type overrides
    xaxis_kwargs = dict(
        title=x_label, gridcolor="#e2e8f0",
        color="#475569", zeroline=False,
    )
    if x_col == "cycle_timestamp":
        xaxis_kwargs["type"] = "date"
    elif x_col == "day_name":
        xaxis_kwargs["categoryorder"] = "array"
        xaxis_kwargs["categoryarray"] = DAY_ORDER

    fig.update_layout(
        title=dict(
            text=f"{y_label} vs {x_label}",
            font=dict(size=15, color="#1e293b"),
            x=0,
        ),
        xaxis=xaxis_kwargs,
        yaxis=dict(title=y_label, gridcolor="#e2e8f0",
                   color="#475569", zeroline=False),
        paper_bgcolor="#ffffff",
        plot_bgcolor="#f8fafc",
        font=dict(color="#1e293b", family="Inter, sans-serif"),
        legend=dict(bgcolor="#ffffff", bordercolor="#e2e8f0",
                    borderwidth=1, font=dict(size=12)),
        margin=dict(l=60, r=20, t=60, b=40),
        height=520,
        hovermode="closest",
    )
    return fig


# ---------------------------------------------------------------------------
# Fits (regression / moving average) -- computation lives in fit_tools.py
# ---------------------------------------------------------------------------

FIT_TYPE_OPTIONS = [
    {"label": "None",       "value": "none"},
    {"label": "Linear",     "value": "linear"},
    {"label": "Polynomial", "value": "poly"},
]
FIT_FACTOR_OPTIONS = [{"label": f" {v[0]}", "value": k}
                      for k, v in ft.FACTORS.items()]
MA_MODE_OPTIONS = [
    {"label": "points",                          "value": "points"},
    {"label": "X units (days on a date axis)",   "value": "x"},
]
FIT_METHOD_OPTIONS = [
    {"label": "Least squares (standard)",              "value": "ols"},
    {"label": "Robust (down-weights extreme points)",  "value": "huber"},
]
FIT_SE_OPTIONS = [
    {"label": "Classic (treats every cycle as independent)",
     "value": "classic"},
    {"label": "Grouped by bag (recommended with Bag/lifetime X)",
     "value": "bag"},
]
FIT_TABLE_COLUMNS = ["Group", "Fit", "SE", "N", "Bags", "R²", "Adj R²",
                     "Term", "Coefficient", "CI low", "CI high",
                     "Std Err", "p-value"]
BIN_TABLE_COLUMNS = ["Group", "Bin start", "Bin end", "N", "Median",
                     "Q1 (25%)", "Q3 (75%)"]
MA_TABLE_COLUMNS  = ["Group", "Window", "X", "Moving Avg", "N in window"]
MA_TABLE_MAX_ROWS = 20000     # rows shown on screen; the CSV has all of them

OVERALL_REG_COLOR = "#0f172a"
OVERALL_MA_COLOR  = "#475569"
OVERALL_BIN_COLOR = "#b45309"


def _label_of(options, value):
    return next((o["label"] for o in options if o["value"] == value), value)


def _fit_cfg(fit_type, degree, extras, ma_on, ma_window, ma_mode, scopes,
             method="ols", se="classic", bins_on=None, bin_width=None,
             x_col=None, y_col=None):
    """Collect the fit controls into the dict fit_tools expects."""
    try:
        degree = max(2, min(int(degree or 2), 6))
    except (TypeError, ValueError):
        degree = 2
    try:
        window = float(ma_window) if ma_window else 50.0
        if window <= 0:
            window = 50.0
    except (TypeError, ValueError):
        window = 50.0
    try:
        bw = float(bin_width) if bin_width else None
        if bw is not None and bw <= 0:
            bw = None
    except (TypeError, ValueError):
        bw = None
    return {
        "regression": fit_type or "none",
        "degree":     degree,
        "extras":     list(extras or []),
        "ma":         "ma" in (ma_on or []),
        "ma_window":  window,
        "ma_mode":    ma_mode or "points",
        "scopes":     list(scopes or ["overall"]) or ["overall"],
        "method":     method or "ols",
        "se":         se or "classic",
        "bins":       "bins" in (bins_on or []),
        "bin_width":  bw,
        "x_label":    _label_of(X_AXIS_OPTIONS, x_col) if x_col else None,
        "y_label":    _label_of(Y_AXIS_OPTIONS, y_col) if y_col else None,
    }


def _color_map(df: pd.DataFrame, x_col: str, y_col: str,
               color_col: str) -> dict:
    """category -> color, matching the colors build_scatter gave the points."""
    if df is None or df.empty or color_col in (None, "none") \
            or color_col not in df.columns:
        return {}
    plot_df = df.dropna(subset=[x_col, y_col])
    if color_col == "mold_name":
        return {m: MOLD_COLORS.get(m, "#64748b")
                for m in plot_df["mold_name"].dropna().unique()}
    if color_col == "day_name":
        cats = [d for d in DAY_ORDER if d in plot_df[color_col].unique()]
    else:
        cats = sorted(plot_df[color_col].dropna().unique())
    return {str(c): _category_color(color_col, c, j)
            for j, c in enumerate(cats)}


def _fit_style(fit, cmap):
    """(color, dash, width) for one fit line."""
    if fit["group"] is None:
        color = {"reg": OVERALL_REG_COLOR,
                 "bin": OVERALL_BIN_COLOR}.get(fit["kind"], OVERALL_MA_COLOR)
    else:
        color = cmap.get(fit["group"], "#334155")
    if fit["kind"] == "reg":
        return color, "solid", 3.5
    return color, "solid", 2


def _fit_legend_name(fit):
    if fit["kind"] == "reg" and fit.get("r2") is not None \
            and np.isfinite(fit["r2"]):
        return f"{fit['label']}  (R²={fit['r2']:.3f})"
    return fit["label"]


def add_fit_traces(fig: go.Figure, fits: list, cmap: dict) -> None:
    for fit in fits:
        color, dash_, width = _fit_style(fit, cmap)
        name = _fit_legend_name(fit)
        if fit["kind"] == "bin":
            err = None
            if fit["group"] is None:     # quartile bars on the overall one
                err = dict(type="data", symmetric=False, color=color,
                           thickness=1.2, width=3,
                           array=fit["q3"] - fit["y"],
                           arrayminus=fit["y"] - fit["q1"])
            fig.add_trace(go.Scatter(
                x=fit["x"], y=fit["y"], mode="lines+markers", name=name,
                line=dict(color=color, width=1.5),
                marker=dict(color=color, size=9, symbol="diamond",
                            line=dict(color="#ffffff", width=1)),
                error_y=err, customdata=fit["n"],
                hovertemplate=(f"{name}<br>%{{x}}<br>median %{{y:.2f}}"
                               "<br>n=%{customdata}<extra></extra>"),
            ))
            continue
        fig.add_trace(go.Scatter(
            x=fit["x"], y=fit["y"], mode="lines", name=name,
            line=dict(color=color, width=width, dash=dash_),
            hovertemplate=f"{name}<br>%{{x}}<br>%{{y:.2f}}<extra></extra>",
        ))


def _fit_table_rows(rows: list) -> list:
    """Round for display / CSV; NaN -> None."""
    out = []
    for r in rows:
        row = {}
        for c in FIT_TABLE_COLUMNS:
            v = r.get(c)
            if isinstance(v, (float, np.floating)):
                v = float(f"{v:.6g}") if np.isfinite(v) else None
            elif isinstance(v, (np.integer,)):
                v = int(v)
            row[c] = v
        out.append(row)
    return out


def build_figure(df, x_col, y_col, color_col, cfg):
    """
    Scatter plus any requested fits.
    Returns (fig, fit_rows, ma_rows, ma_note, notes, bin_rows, summaries).
    ma_rows is capped at MA_TABLE_MAX_ROWS for display; ma_note says so
    when it was.
    """
    fig = build_scatter(df, x_col, y_col, color_col)
    if df is None or df.empty:
        return fig, [], [], "", [], [], []
    extras = {}
    fits, rows, notes = ft.compute_fits(df, x_col, y_col, color_col, cfg,
                                        extras=extras)
    ma_all = extras.get("ma_rows", [])
    if fits:
        add_fit_traces(fig, fits, _color_map(df, x_col, y_col, color_col))
    ma_note = ""
    if ma_all:
        ma_note = f"{len(ma_all):,} values."
        if len(ma_all) > MA_TABLE_MAX_ROWS:
            ma_note = (f"Showing the first {MA_TABLE_MAX_ROWS:,} of "
                       f"{len(ma_all):,} values -- the CSV has all of them.")
            ma_all = ma_all[:MA_TABLE_MAX_ROWS]
    return (fig, _fit_table_rows(rows), ma_all, ma_note, notes,
            extras.get("bin_rows", []), extras.get("summaries", []))


def _summary_children(summaries, notes):
    """Effect-size box contents."""
    kids = [html.Div(sm, style={"marginBottom": "4px"}) for sm in summaries]
    if notes:
        kids.append(html.Div(" ".join(notes), style={
            "color": "#64748b", "marginTop": "6px"}))
    return kids


def _load_df(df_json: str) -> pd.DataFrame:
    """Rebuild the explorer DataFrame from the stored JSON."""
    df = pd.read_json(io.StringIO(df_json), orient="split",
                      convert_dates=False)
    if "cycle_timestamp" in df.columns:
        df["cycle_timestamp"] = pd.to_datetime(df["cycle_timestamp"],
                                               format="ISO8601")
    return df


_HELP_STYLE = {"fontSize": "12px", "color": "#475569", "lineHeight": "1.55",
               "margin": "6px 0"}

HELP_DETAILS = html.Details(
    style={"marginBottom": "10px", "border": "1px solid #e2e8f0",
           "borderRadius": "6px", "padding": "6px 10px",
           "backgroundColor": "#f8fafc"},
    children=[
        html.Summary("How to read these results", style={
            "cursor": "pointer", "fontSize": "12px", "fontWeight": "600",
            "color": "#2563eb"}),
        html.P([html.B("Slope and its 95% interval. "),
                "The slope is how much Y changes per unit of X. The interval "
                "is the range of slopes the data can't rule out. If it "
                "includes zero, the data don't establish that there is any "
                "relationship; if it is narrow and away from zero, the "
                "effect is real and well measured, even when R² is tiny. "
                "Judge size by the interval, not by R²."],
               style=_HELP_STYLE),
        html.P([html.B("Why R² is low. "),
                "R² is the share of all the scatter in Y that X explains. "
                "Cycle times vary for many reasons, so a real but small "
                "effect, such as a few minutes over a bag's life, can "
                "still give R² near zero. Low R² does not mean the "
                "effect is unimportant."], style=_HELP_STYLE),
        html.P([html.B("Standard errors: classic vs. grouped by bag. "),
                "Classic treats all cycles as independent. But cycles from "
                "the same bag share that bag's quirks (a stiffer or "
                "leakier bag runs slower on all its cycles), so you have "
                "effectively far fewer independent observations than "
                "cycles. Grouped-by-bag standard errors account for that. "
                "They are usually larger, which makes intervals wider and "
                "p-values larger. That is the honest answer when X is a "
                "bag property such as lifetime cycles. The 'Bags' column "
                "shows how many bags the estimate rests on; with fewer than "
                "about 20, treat the intervals as rough."],
               style=_HELP_STYLE),
        html.P([html.B("Robust fitting. "),
                "Ordinary least squares is pulled hard by extreme points, "
                "such as times that hit a ceiling or a stuck cycle. "
                "Robust (Huber) fitting down-weights points far from the "
                "trend so the line follows the bulk of the data. The notes "
                "say what share of points were down-weighted. R² isn't "
                "reported for robust fits. If robust and standard fits "
                "disagree, the extreme points are driving the standard one."],
               style=_HELP_STYLE),
        html.P([html.B("Binned medians. "),
                "Cycles are grouped into X bins; each diamond is the median "
                "of that bin (bars on the all-data series show the middle "
                "50%). Medians ignore extreme values, so slow drifts that "
                "are invisible in a dense cloud show up as a trend of "
                "diamonds. Compare against the regression line to check "
                "that a straight line is the right shape."],
               style=_HELP_STYLE),
        html.P([html.B("Adjust for. "),
                "Adding factors (mold, shift, operator experience, etc.) "
                "shows the X effect with those held constant. Only adjust "
                "for things that could confuse the relationship, not for "
                "things X itself causes."], style=_HELP_STYLE),
    ])


_EXPORT_BTN = {
    "padding": "5px 14px", "backgroundColor": "#ffffff",
    "color": "#2563eb", "border": "1px solid #2563eb",
    "borderRadius": "5px", "fontFamily": "Inter, sans-serif",
    "fontSize": "12px", "fontWeight": "600", "cursor": "pointer",
}


# ---------------------------------------------------------------------------
# Layout
# ---------------------------------------------------------------------------

def layout():
    conn       = get_connection(DB_PATH)
    by_shift   = get_operators_by_shift(conn)
    try:
        bag_rows = conn.execute("""
            SELECT bag_number, MAX(cycle_timestamp)
            FROM cycles WHERE bag_number IS NOT NULL
            GROUP BY bag_number ORDER BY bag_number
        """).fetchall()
    except Exception:
        bag_rows = []
    conn.close()

    # Show when each bag number was last seen, so a number that has come
    # around again (a different physical bag) is easy to tell apart.
    bag_options = [
        {"label": f"Bag {int(b):02d}  (last cycle {str(ts)[:10]})",
         "value": int(b)}
        for b, ts in bag_rows
    ]

    # Build operator options grouped by shift
    op_options = []
    for shift in ["Day", "Swing", "Graveyard"]:
        ops = by_shift.get(shift, [])
        for op in ops:
            op_options.append({
                "label": f"{op['name']} ({op['employee_number']}) — {shift}",
                "value": op["employee_number"],
            })

    date_start = (dt.date.today() - dt.timedelta(days=90)).isoformat()
    date_end   = dt.date.today().isoformat()

    return html.Div(
        style={"backgroundColor": "#f1f5f9", "minHeight": "100vh",
               "fontFamily": "Inter, sans-serif"},
        children=[

            navbar("Cycle Analysis"),

            html.Div(style={"padding": "20px 28px"}, children=[
                dbc.Row([

                    # Sidebar
                    dbc.Col(width=3, children=[

                        # Axes
                        html.Div(className="panel", children=[
                            html.Label("Y Axis", style=LABEL),
                            dcc.Dropdown(
                                id="explorer-y",
                                options=Y_AXIS_OPTIONS,
                                value="cycle_time",
                                clearable=False,
                            ),
                            html.Label("X Axis", style={**LABEL,
                                       "marginTop": "12px"}),
                            dcc.Dropdown(
                                id="explorer-x",
                                options=X_AXIS_OPTIONS,
                                value="hour_of_day",
                                clearable=False,
                            ),
                            html.Label("Color By", style={**LABEL,
                                       "marginTop": "12px"}),
                            dcc.Dropdown(
                                id="explorer-color",
                                options=COLOR_OPTIONS,
                                value="none",
                                clearable=False,
                            ),
                        ]),

                        # Trend lines (regression / moving average)
                        html.Div(className="panel", children=[
                            html.Label("Regression", style=LABEL),
                            dcc.Dropdown(
                                id="explorer-fit-type",
                                options=FIT_TYPE_OPTIONS,
                                value="none",
                                clearable=False,
                            ),
                            html.Label("Polynomial degree", style={
                                **LABEL, "marginTop": "10px"}),
                            dcc.Input(
                                id="explorer-fit-degree", type="number",
                                min=2, max=6, step=1, value=2,
                                debounce=True, style=INPUT_STYLE,
                            ),
                            html.Label("Adjust for (multiple regression)",
                                       style={**LABEL, "marginTop": "10px"}),
                            html.Div("Optional. Each box ticked is added to "
                                     "the model; the line shows the X effect "
                                     "with the others held at their average.",
                                     style={"fontSize": "11px",
                                            "color": "#94a3b8",
                                            "marginBottom": "4px"}),
                            dcc.Checklist(
                                id="explorer-fit-extras",
                                options=FIT_FACTOR_OPTIONS,
                                value=[],
                                inputStyle={"marginRight": "4px"},
                                labelStyle={
                                    "display": "block", "fontSize": "12px",
                                    "color": "#334155", "lineHeight": "1.8",
                                    "cursor": "pointer",
                                },
                            ),

                            html.Label("Fitting method", style={
                                **LABEL, "marginTop": "10px"}),
                            dcc.Dropdown(
                                id="explorer-fit-method",
                                options=FIT_METHOD_OPTIONS,
                                value="ols", clearable=False,
                            ),
                            html.Label("Standard errors", style={
                                **LABEL, "marginTop": "10px"}),
                            dcc.Dropdown(
                                id="explorer-fit-se",
                                options=FIT_SE_OPTIONS,
                                value="classic", clearable=False,
                            ),

                            html.Label("Moving Average", style={
                                **LABEL, "marginTop": "12px"}),
                            dcc.Checklist(
                                id="explorer-ma-on",
                                options=[{"label": " Show moving average",
                                          "value": "ma"}],
                                value=[],
                                inputStyle={"marginRight": "6px"},
                                labelStyle={"fontSize": "13px",
                                            "color": "#334155",
                                            "cursor": "pointer"},
                            ),
                            html.Div(style={"display": "flex", "gap": "6px",
                                            "marginTop": "6px"}, children=[
                                dcc.Input(
                                    id="explorer-ma-window", type="number",
                                    min=1, step=1, value=50, debounce=True,
                                    style={**INPUT_STYLE, "width": "70px"},
                                ),
                                html.Div(style={"flex": "1"}, children=[
                                    dcc.Dropdown(
                                        id="explorer-ma-mode",
                                        options=MA_MODE_OPTIONS,
                                        value="points", clearable=False,
                                    ),
                                ]),
                            ]),

                            html.Label("Binned Medians", style={
                                **LABEL, "marginTop": "12px"}),
                            dcc.Checklist(
                                id="explorer-bins-on",
                                options=[{"label": " Show binned medians",
                                          "value": "bins"}],
                                value=[],
                                inputStyle={"marginRight": "6px"},
                                labelStyle={"fontSize": "13px",
                                            "color": "#334155",
                                            "cursor": "pointer"},
                            ),
                            html.Div("Bin width in X units (days on a date "
                                     "axis). Blank = automatic.",
                                     style={"fontSize": "11px",
                                            "color": "#94a3b8",
                                            "margin": "4px 0"}),
                            dcc.Input(
                                id="explorer-bin-width", type="number",
                                min=0, value=None, debounce=True,
                                placeholder="auto", style=INPUT_STYLE,
                            ),

                            html.Label("Adjusted Plot", style={
                                **LABEL, "marginTop": "12px"}),
                            dcc.Checklist(
                                id="explorer-adj-on",
                                options=[{"label": " Show adjusted plot "
                                          "(needs Linear + Adjust for)",
                                          "value": "adj"}],
                                value=[],
                                inputStyle={"marginRight": "6px"},
                                labelStyle={"fontSize": "13px",
                                            "color": "#334155",
                                            "cursor": "pointer"},
                            ),

                            html.Label("Fit To", style={
                                **LABEL, "marginTop": "12px"}),
                            dcc.Checklist(
                                id="explorer-fit-scope",
                                options=[
                                    {"label": " All data (one fit)",
                                     "value": "overall"},
                                    {"label": " Each Color By group",
                                     "value": "group"},
                                ],
                                value=["overall"],
                                inputStyle={"marginRight": "6px"},
                                labelStyle={"display": "block",
                                            "fontSize": "13px",
                                            "color": "#334155",
                                            "lineHeight": "1.9",
                                            "cursor": "pointer"},
                            ),
                        ]),

                        # Filters
                        html.Div(className="panel", children=[
                            html.Label("Mold", style=LABEL),
                            dcc.Dropdown(
                                id="explorer-mold",
                                options=[{"label": "All Molds", "value": ""}]
                                        + [{"label": m, "value": m}
                                           for m in MOLDS],
                                value="",
                                clearable=False,
                            ),

                            html.Label("Operators", style={**LABEL,
                                       "marginTop": "12px"}),
                            html.Div(style={"fontSize": "11px",
                                           "color": "#94a3b8",
                                           "marginBottom": "6px"}, children=[
                                "Leave blank to include all operators."
                            ]),
                            dcc.Dropdown(
                                id="explorer-operators",
                                options=op_options,
                                multi=True,
                                placeholder="Filter by operator(s)...",
                            ),

                            html.Label("Bags", style={**LABEL,
                                       "marginTop": "12px"}),
                            html.Div(style={"fontSize": "11px",
                                           "color": "#94a3b8",
                                           "marginBottom": "6px"}, children=[
                                "Leave blank to include all bags."
                            ]),
                            dcc.Dropdown(
                                id="explorer-bags",
                                options=bag_options,
                                multi=True,
                                placeholder="Filter by bag(s)...",
                            ),

                            html.Label("Date Range", style={**LABEL,
                                       "marginTop": "12px"}),
                            dcc.Dropdown(
                                id="explorer-date-quick",
                                options=[
                                    {"label": "Last 90 days",  "value": "90d"},
                                    {"label": "This month",    "value": "this_month"},
                                    {"label": "Last month",    "value": "last_month"},
                                    {"label": "This week",     "value": "this_week"},
                                    {"label": "Last week",     "value": "last_week"},
                                    {"label": "This year",     "value": "this_year"},
                                ],
                                placeholder="Quick select...",
                                clearable=True,
                                style={"marginBottom": "6px"},
                            ),
                            html.Div("From", style={"fontSize": "12px",
                                     "color": "#64748b",
                                     "marginBottom": "4px"}),
                            dcc.DatePickerSingle(
                                id="explorer-date-start",
                                date=date_start,
                                display_format="YYYY-MM-DD",
                                style={"width": "100%"},
                            ),
                            html.Div("To", style={"fontSize": "12px",
                                     "color": "#64748b",
                                     "marginBottom": "4px",
                                     "marginTop": "6px"}),
                            dcc.DatePickerSingle(
                                id="explorer-date-end",
                                date=date_end,
                                display_format="YYYY-MM-DD",
                                style={"width": "100%"},
                            ),

                            html.Label("Options", style={**LABEL,
                                       "marginTop": "12px"}),
                            dcc.Checklist(
                                id="explorer-options",
                                options=[{
                                    "label": " Include flagged cycles",
                                    "value": "include_flagged",
                                }],
                                value=[],
                                inputStyle={"marginRight": "6px"},
                                labelStyle={
                                    "fontSize": "13px", "color": "#334155",
                                    "lineHeight": "2", "cursor": "pointer",
                                },
                            ),
                        ]),

                        html.Button("Run", id="explorer-run-btn", style={
                            "width": "100%", "padding": "10px",
                            "backgroundColor": "#2563eb", "color": "#ffffff",
                            "border": "none", "borderRadius": "6px",
                            "fontFamily": "Inter, sans-serif",
                            "fontWeight": "600", "fontSize": "14px",
                            "cursor": "pointer", "marginBottom": "8px",
                        }),

                        html.Div(id="explorer-status", style={
                            "fontSize": "12px", "color": "#64748b",
                            "minHeight": "18px",
                        }),
                    ]),

                    # Main content
                    dbc.Col(width=9, children=[

                        html.Div(className="panel", children=[
                            dcc.Graph(
                                id="explorer-scatter",
                                figure=build_scatter(None, "hour_of_day",
                                                     "cycle_time", "none"),
                                config={"displayModeBar": True,
                                        "displaylogo": False},
                            ),
                        ]),

                        html.Div(className="panel", children=[
                            html.Div(style={
                                "display": "flex",
                                "justifyContent": "space-between",
                                "alignItems": "center",
                                "marginBottom": "12px",
                            }, children=[
                                html.Div(children=[
                                    html.Label("Summary Statistics", style={
                                        **LABEL, "marginBottom": "0",
                                        "display": "inline-block",
                                    }),
                                    html.Span(
                                        id="explorer-selection-badge",
                                        style={
                                            "marginLeft": "10px",
                                            "fontSize": "11px",
                                            "color": "#2563eb",
                                            "fontWeight": "500",
                                        },
                                    ),
                                ]),
html.Div(style={"display": "flex", "gap": "8px"}, children=[
                                    html.Button("Stats CSV",
                                                id="explorer-stats-csv-btn",
                                                style=_EXPORT_BTN),
                                    html.Button("Data CSV",
                                                id="explorer-data-csv-btn",
                                                style=_EXPORT_BTN),
                                    html.Button("Export Report PDF",
                                                id="explorer-export-btn",
                                                style=_EXPORT_BTN),
                                ]),
                                dcc.Download(id="explorer-pdf-download"),
                                dcc.Download(id="explorer-csv-download"),
                            ]),
                            dash_table.DataTable(
                                id="explorer-stats-table",
                                columns=[{"name": c, "id": c} for c in
                                         ["Group", "N", "Median", "Mean",
                                          "Std Dev", "Min", "Max"]],
                                data=[],
                                style_table={"overflowX": "auto"},
                                style_header={
                                    "backgroundColor": "#f1f5f9",
                                    "color": "#475569", "fontWeight": "600",
                                    "fontSize": "12px",
                                    "border": "1px solid #e2e8f0",
                                    "padding": "10px 12px",
                                },
                                style_cell={
                                    "backgroundColor": "#ffffff",
                                    "color": "#1e293b", "fontSize": "13px",
                                    "border": "1px solid #e2e8f0",
                                    "padding": "8px 12px",
                                    "textAlign": "center",
                                    "fontFamily": "Inter, sans-serif",
                                },
                                style_data_conditional=[{
                                    "if": {"row_index": "odd"},
                                    "backgroundColor": "#f8fafc",
                                }],
                                sort_action="native",
                                page_size=15,
                            ),
                        ]),

                        html.Div(id="explorer-adj-panel", className="panel",
                                 style={"display": "none"}, children=[
                            html.Label("Adjusted Plot", style=LABEL),
                            html.Div(id="explorer-adj-note", style={
                                "fontSize": "12px", "color": "#475569",
                                "lineHeight": "1.55", "marginBottom": "6px",
                            }),
                            dcc.Graph(id="explorer-adj-graph",
                                      config={"displaylogo": False}),
                        ]),

                        html.Div(className="panel", children=[
                            html.Div(style={
                                "display": "flex",
                                "justifyContent": "space-between",
                                "alignItems": "center",
                                "marginBottom": "8px",
                            }, children=[
                                html.Label("Fit Results", style={
                                    **LABEL, "marginBottom": "0"}),
                                html.Button("Fit Results CSV",
                                            id="explorer-fits-csv-btn",
                                            style=_EXPORT_BTN),
                            ]),
                            html.Div(id="explorer-fit-notes", style={
                                "fontSize": "12px", "color": "#334155",
                                "marginBottom": "8px",
                                "lineHeight": "1.5",
                            }, children="Choose a regression, moving "
                                        "average or binned medians to see "
                                        "results here."),
                            HELP_DETAILS,
                            dash_table.DataTable(
                                id="explorer-fit-table",
                                columns=[{"name": c, "id": c}
                                         for c in FIT_TABLE_COLUMNS],
                                data=[],
                                style_table={"overflowX": "auto"},
                                style_header={
                                    "backgroundColor": "#f1f5f9",
                                    "color": "#475569", "fontWeight": "600",
                                    "fontSize": "12px",
                                    "border": "1px solid #e2e8f0",
                                    "padding": "8px 10px",
                                },
                                style_cell={
                                    "backgroundColor": "#ffffff",
                                    "color": "#1e293b", "fontSize": "12px",
                                    "border": "1px solid #e2e8f0",
                                    "padding": "6px 10px",
                                    "textAlign": "left",
                                    "fontFamily": "Inter, sans-serif",
                                },
                                style_data_conditional=[{
                                    "if": {"row_index": "odd"},
                                    "backgroundColor": "#f8fafc",
                                }],
                                sort_action="native",
                                page_size=20,
                            ),
                        ]),

                        html.Div(className="panel", children=[
                            html.Div(style={
                                "display": "flex",
                                "justifyContent": "space-between",
                                "alignItems": "center",
                                "marginBottom": "8px",
                            }, children=[
                                html.Label("Moving Average Values", style={
                                    **LABEL, "marginBottom": "0"}),
                                html.Button("Moving Average CSV",
                                            id="explorer-ma-csv-btn",
                                            style=_EXPORT_BTN),
                            ]),
                            html.Div(id="explorer-ma-note", style={
                                "fontSize": "12px", "color": "#64748b",
                                "marginBottom": "8px",
                            }),
                            dash_table.DataTable(
                                id="explorer-ma-table",
                                columns=[{"name": c, "id": c}
                                         for c in MA_TABLE_COLUMNS],
                                data=[],
                                style_table={"overflowX": "auto"},
                                style_header={
                                    "backgroundColor": "#f1f5f9",
                                    "color": "#475569", "fontWeight": "600",
                                    "fontSize": "12px",
                                    "border": "1px solid #e2e8f0",
                                    "padding": "8px 10px",
                                },
                                style_cell={
                                    "backgroundColor": "#ffffff",
                                    "color": "#1e293b", "fontSize": "12px",
                                    "border": "1px solid #e2e8f0",
                                    "padding": "6px 10px",
                                    "textAlign": "left",
                                    "fontFamily": "Inter, sans-serif",
                                },
                                style_data_conditional=[{
                                    "if": {"row_index": "odd"},
                                    "backgroundColor": "#f8fafc",
                                }],
                                sort_action="native",
                                filter_action="native",
                                page_size=20,
                            ),
                        ]),

                        html.Div(className="panel", children=[
                            html.Div(style={
                                "display": "flex",
                                "justifyContent": "space-between",
                                "alignItems": "center",
                                "marginBottom": "8px",
                            }, children=[
                                html.Label("Binned Medians", style={
                                    **LABEL, "marginBottom": "0"}),
                                html.Button("Binned Medians CSV",
                                            id="explorer-bins-csv-btn",
                                            style=_EXPORT_BTN),
                            ]),
                            html.Div("Each row is one X bin: the median "
                                     "and middle-50% range (Q1-Q3) of Y. "
                                     "Bins with fewer than 5 cycles are "
                                     "left out.",
                                     style={"fontSize": "12px",
                                            "color": "#64748b",
                                            "marginBottom": "8px"}),
                            dash_table.DataTable(
                                id="explorer-bin-table",
                                columns=[{"name": c, "id": c}
                                         for c in BIN_TABLE_COLUMNS],
                                data=[],
                                style_table={"overflowX": "auto"},
                                style_header={
                                    "backgroundColor": "#f1f5f9",
                                    "color": "#475569", "fontWeight": "600",
                                    "fontSize": "12px",
                                    "border": "1px solid #e2e8f0",
                                    "padding": "8px 10px",
                                },
                                style_cell={
                                    "backgroundColor": "#ffffff",
                                    "color": "#1e293b", "fontSize": "12px",
                                    "border": "1px solid #e2e8f0",
                                    "padding": "6px 10px",
                                    "textAlign": "left",
                                    "fontFamily": "Inter, sans-serif",
                                },
                                style_data_conditional=[{
                                    "if": {"row_index": "odd"},
                                    "backgroundColor": "#f8fafc",
                                }],
                                sort_action="native",
                                page_size=20,
                            ),
                        ]),
                    ]),
                ]),
            ]),

            # Stores: full DataFrame, current axis selections, y-axis label
            dcc.Store(id="explorer-data-store"),
            dcc.Store(id="explorer-axis-store"),
        ]
    )


# ---------------------------------------------------------------------------
# Stats table builder (module-level so PDF export can also call it)
# ---------------------------------------------------------------------------

def _build_stats_table(df: pd.DataFrame, y_col: str,
                       color_col: str) -> list[dict]:
    """
    Build summary stats grouped by the color column.
    Returns a single 'All cycles' row when color_col is 'none'.
    """
    def stats_for(subset, label):
        vals = subset[y_col].dropna()
        if len(vals) == 0:
            return None
        return {
            "Group":   label,
            "N":       len(vals),
            "Median":  round(vals.median(), 2),
            "Mean":    round(vals.mean(), 2),
            "Std Dev": round(vals.std(), 2),
            "Min":     round(vals.min(), 2),
            "Max":     round(vals.max(), 2),
        }

    rows = []
    if color_col == "none" or color_col not in df.columns:
        row = stats_for(df, "All cycles")
        if row:
            rows.append(row)
    else:
        categories = ([d for d in DAY_ORDER if d in df[color_col].unique()]
                      if color_col == "day_name"
                      else sorted(df[color_col].dropna().unique()))
        for cat in categories:
            row = stats_for(df[df[color_col] == cat], str(cat))
            if row:
                rows.append(row)
    return rows


# ---------------------------------------------------------------------------
# Callbacks
# ---------------------------------------------------------------------------

def register_callbacks(app):

    # ── Quick-select date range ──
    @app.callback(
        Output("explorer-date-start", "date"),
        Output("explorer-date-end",   "date"),
        Input("explorer-date-quick",  "value"),
        prevent_initial_call=True,
    )
    def explorer_quick_select(value):
        today = dt.date.today()
        if value == "90d":
            return (today - dt.timedelta(days=90)).isoformat(), today.isoformat()
        elif value == "this_month":
            return today.replace(day=1).isoformat(), today.isoformat()
        elif value == "last_month":
            first_this = today.replace(day=1)
            last_prev  = first_this - dt.timedelta(days=1)
            return last_prev.replace(day=1).isoformat(), last_prev.isoformat()
        elif value == "this_week":
            monday = today - dt.timedelta(days=today.weekday())
            return monday.isoformat(), today.isoformat()
        elif value == "last_week":
            monday      = today - dt.timedelta(days=today.weekday())
            last_monday = monday - dt.timedelta(weeks=1)
            last_sunday = monday - dt.timedelta(days=1)
            return last_monday.isoformat(), last_sunday.isoformat()
        elif value == "this_year":
            return today.replace(month=1, day=1).isoformat(), today.isoformat()
        return dash.no_update, dash.no_update


    # ── Run: load data, build plot, populate stats, store DataFrame ──
    @app.callback(
        Output("explorer-scatter",     "figure"),
        Output("explorer-stats-table", "data"),
        Output("explorer-status",      "children"),
        Output("explorer-data-store",  "data"),
        Output("explorer-axis-store",  "data"),
        Output("explorer-fit-table",   "data"),
        Output("explorer-fit-notes",   "children"),
        Output("explorer-ma-table",    "data"),
        Output("explorer-ma-note",     "children"),
        Output("explorer-bin-table",   "data"),
        Input("explorer-run-btn",      "n_clicks"),
        State("explorer-y",            "value"),
        State("explorer-x",            "value"),
        State("explorer-color",        "value"),
        State("explorer-mold",         "value"),
        State("explorer-operators",    "value"),
        State("explorer-bags",         "value"),
        State("explorer-date-start",   "date"),
        State("explorer-date-end",     "date"),
        State("explorer-options",      "value"),
        State("explorer-fit-type",     "value"),
        State("explorer-fit-degree",   "value"),
        State("explorer-fit-extras",   "value"),
        State("explorer-ma-on",        "value"),
        State("explorer-ma-window",    "value"),
        State("explorer-ma-mode",      "value"),
        State("explorer-fit-scope",    "value"),
        State("explorer-fit-method",   "value"),
        State("explorer-fit-se",       "value"),
        State("explorer-bins-on",      "value"),
        State("explorer-bin-width",    "value"),
        prevent_initial_call=True,
    )
    def run_explorer(n_clicks, y_col, x_col, color_col, mold,
                     emp_numbers, bag_numbers, date_start, date_end, options,
                     fit_type, fit_degree, fit_extras, ma_on, ma_window,
                     ma_mode, fit_scope, fit_method, fit_se, bins_on,
                     bin_width):
        exclude_flagged = "include_flagged" not in (options or [])
        fit_cfg = _fit_cfg(fit_type, fit_degree, fit_extras, ma_on,
                           ma_window, ma_mode, fit_scope, fit_method,
                           fit_se, bins_on, bin_width, x_col, y_col)
        try:
            conn = get_connection(DB_PATH)
            df   = get_cycles_for_explorer(
                conn,
                mold_name        = mold or None,
                date_start       = date_start,
                date_end         = date_end,
                employee_numbers = emp_numbers or None,
                bag_numbers      = bag_numbers or None,
                exclude_flagged  = exclude_flagged,
            )
            conn.close()
        except Exception as e:
            return (build_scatter(None, x_col, y_col, color_col),
                    [], f"Database error: {e}", None, None, [], "", [], "",
                    [])

        if df.empty:
            return (build_scatter(None, x_col, y_col, color_col),
                    [], "No data found for the selected filters.",
                    None, None, [], "", [], "", [])

        fig, fit_rows, ma_rows, ma_note, notes, bin_rows, sums = build_figure(
            df, x_col, y_col, color_col, fit_cfg)
        stats_rows = _build_stats_table(df, y_col, color_col)
        status     = f"{len(df):,} cycles loaded."

        df_json   = df.to_json(date_format="iso", orient="split")
        axis_data = {"x": x_col, "y": y_col, "color": color_col,
                     "fit_cfg": fit_cfg}

        return (fig, stats_rows, status, df_json, axis_data,
                fit_rows, _summary_children(sums, notes), ma_rows, ma_note,
                bin_rows)


    # ── Fit controls: redraw trend lines on the already-loaded data ──
    @app.callback(
        Output("explorer-scatter",     "figure",   allow_duplicate=True),
        Output("explorer-fit-table",   "data",     allow_duplicate=True),
        Output("explorer-fit-notes",   "children", allow_duplicate=True),
        Output("explorer-axis-store",  "data",     allow_duplicate=True),
        Output("explorer-ma-table",    "data",     allow_duplicate=True),
        Output("explorer-ma-note",     "children", allow_duplicate=True),
        Output("explorer-bin-table",   "data",     allow_duplicate=True),
        Input("explorer-fit-type",     "value"),
        Input("explorer-fit-degree",   "value"),
        Input("explorer-fit-extras",   "value"),
        Input("explorer-ma-on",        "value"),
        Input("explorer-ma-window",    "value"),
        Input("explorer-ma-mode",      "value"),
        Input("explorer-fit-scope",    "value"),
        Input("explorer-fit-method",   "value"),
        Input("explorer-fit-se",       "value"),
        Input("explorer-bins-on",      "value"),
        Input("explorer-bin-width",    "value"),
        State("explorer-data-store",   "data"),
        State("explorer-axis-store",   "data"),
        prevent_initial_call=True,
    )
    def update_fits(fit_type, fit_degree, fit_extras, ma_on, ma_window,
                    ma_mode, fit_scope, fit_method, fit_se, bins_on,
                    bin_width, df_json, axis_data):
        if not df_json or not axis_data:
            return (dash.no_update,) * 7
        fit_cfg = _fit_cfg(fit_type, fit_degree, fit_extras, ma_on,
                           ma_window, ma_mode, fit_scope, fit_method,
                           fit_se, bins_on, bin_width,
                           axis_data["x"], axis_data["y"])
        df = _load_df(df_json)
        fig, fit_rows, ma_rows, ma_note, notes, bin_rows, sums = \
            build_figure(df, axis_data["x"], axis_data["y"],
                         axis_data["color"], fit_cfg)
        return (fig, fit_rows, _summary_children(sums, notes),
                {**axis_data, "fit_cfg": fit_cfg}, ma_rows, ma_note,
                bin_rows)


    # ── Adjusted (partial-residual) plot ──
    @app.callback(
        Output("explorer-adj-panel",   "style"),
        Output("explorer-adj-graph",   "figure"),
        Output("explorer-adj-note",    "children"),
        Input("explorer-adj-on",       "value"),
        Input("explorer-data-store",   "data"),
        Input("explorer-fit-type",     "value"),
        Input("explorer-fit-extras",   "value"),
        Input("explorer-fit-method",   "value"),
        Input("explorer-fit-se",       "value"),
        State("explorer-axis-store",   "data"),
        prevent_initial_call=True,
    )
    def update_adjusted(adj_on, df_json, fit_type, extras, method, se,
                        axis_data):
        hide = {"display": "none"}
        if "adj" not in (adj_on or []) or not df_json or not axis_data:
            return hide, go.Figure(), ""
        show = {"display": "block"}
        x_col, y_col, color_col = (axis_data["x"], axis_data["y"],
                                   axis_data["color"])
        if fit_type != "linear":
            return show, go.Figure(), ("Choose Regression = Linear to see "
                                       "the adjusted plot.")
        df = _load_df(df_json)
        cfg = _fit_cfg(fit_type, 2, extras, [], 50, "points", ["overall"],
                       method, se, [], None, x_col, y_col)
        try:
            pts, info = ft.adjusted_plot_data(df, x_col, y_col, cfg)
        except ValueError as e:
            return show, go.Figure(), f"No adjusted plot: {e}."
        x_label = _label_of(X_AXIS_OPTIONS, x_col)
        y_label = _label_of(Y_AXIS_OPTIONS, y_col)
        fig = go.Figure()
        sub = df.loc[pts.index]
        if color_col not in (None, "none") and color_col in sub.columns:
            cmap = _color_map(sub, x_col, y_col, color_col)
            for cat, g in sub.groupby(color_col, dropna=False):
                fig.add_trace(go.Scattergl(
                    x=pts.loc[g.index, "x_adj"], y=pts.loc[g.index, "y_adj"],
                    mode="markers", name=str(cat),
                    marker=dict(size=5, opacity=0.4,
                                color=cmap.get(str(cat), "#64748b"))))
        else:
            fig.add_trace(go.Scattergl(
                x=pts["x_adj"], y=pts["y_adj"], mode="markers",
                name="Cycles",
                marker=dict(size=5, opacity=0.4, color="#2563eb")))
        fig.add_trace(go.Scatter(
            x=info["line_x"], y=info["line_y"], mode="lines",
            name="Adjusted fit", line=dict(color=OVERALL_REG_COLOR, width=3.5)))
        fig.update_layout(
            height=420, paper_bgcolor="#ffffff", plot_bgcolor="#f8fafc",
            margin=dict(l=60, r=20, t=20, b=50),
            xaxis=dict(title=f"{x_label}, adjusted", gridcolor="#e2e8f0"),
            yaxis=dict(title=f"{y_label}, adjusted", gridcolor="#e2e8f0"),
            font=dict(family="Inter, sans-serif", size=12),
        )
        note = (f"Adjusted for {', '.join(info['adjusted_for'])}. Each point "
                f"is a cycle with those factors' effects removed from both "
                f"axes (so values are 'relative to what the factors predict', "
                f"re-centered on the overall averages). The slope here is "
                f"the same X effect as in the Fit Results table. "
                f"R² on the raw plot: {info['raw_r2']:.3f}; after "
                f"adjusting: {info['partial_r2']:.3f} (partial R²). "
                f"N={info['n']:,}. Points are not individual raw cycles, so "
                f"use the main plot for hover details.")
        if info["robust"]:
            note += " The line uses the robust method; partial R² is from least squares."
        return show, fig, note


    # ── CSV exports: stats table, plotted data, fit results ──
    @app.callback(
        Output("explorer-csv-download",  "data"),
        Input("explorer-stats-csv-btn",  "n_clicks"),
        Input("explorer-data-csv-btn",   "n_clicks"),
        Input("explorer-fits-csv-btn",   "n_clicks"),
        Input("explorer-ma-csv-btn",     "n_clicks"),
        Input("explorer-bins-csv-btn",   "n_clicks"),
        State("explorer-stats-table",    "data"),
        State("explorer-fit-table",      "data"),
        State("explorer-data-store",     "data"),
        State("explorer-axis-store",     "data"),
        State("explorer-scatter",        "selectedData"),
        prevent_initial_call=True,
    )
    def export_csv(n_stats, n_data, n_fits, n_ma, n_bins, stats_rows, fit_rows,
                   df_json, axis_data, selected_data):
        stamp   = dt.datetime.now().strftime("%Y%m%d_%H%M")
        trigger = ctx.triggered_id

        if trigger == "explorer-stats-csv-btn":
            if not stats_rows:
                return dash.no_update
            return dcc.send_string(
                pd.DataFrame(stats_rows).to_csv(index=False),
                f"cycle_stats_{stamp}.csv")

        if trigger == "explorer-fits-csv-btn":
            if not fit_rows:
                return dash.no_update
            return dcc.send_string(
                pd.DataFrame(fit_rows)[FIT_TABLE_COLUMNS].to_csv(index=False),
                f"cycle_fit_results_{stamp}.csv")

        if trigger == "explorer-ma-csv-btn":
            if not df_json or not axis_data or not axis_data.get("fit_cfg"):
                return dash.no_update
            df = _load_df(df_json)
            ex = {}
            ft.compute_fits(df, axis_data["x"], axis_data["y"],
                            axis_data["color"], axis_data["fit_cfg"],
                            extras=ex)
            ma_all = ex.get("ma_rows", [])
            if not ma_all:
                return dash.no_update
            return dcc.send_string(
                pd.DataFrame(ma_all)[MA_TABLE_COLUMNS].to_csv(index=False),
                f"cycle_moving_average_{stamp}.csv")

        if trigger == "explorer-bins-csv-btn":
            if not df_json or not axis_data or not axis_data.get("fit_cfg"):
                return dash.no_update
            df = _load_df(df_json)
            ex = {}
            ft.compute_fits(df, axis_data["x"], axis_data["y"],
                            axis_data["color"], axis_data["fit_cfg"],
                            extras=ex)
            if not ex.get("bin_rows"):
                return dash.no_update
            return dcc.send_string(
                pd.DataFrame(ex["bin_rows"])[BIN_TABLE_COLUMNS]
                .to_csv(index=False),
                f"cycle_binned_medians_{stamp}.csv")

        if trigger == "explorer-data-csv-btn":
            if not df_json:
                return dash.no_update
            df = _load_df(df_json)
            if selected_data and selected_data.get("points"):
                ids = {int(pt["customdata"][0])
                       for pt in selected_data["points"]
                       if pt.get("customdata") is not None}
                df = df[df["cycle_id"].isin(ids)]
            return dcc.send_string(
                df.to_csv(index=False), f"cycle_data_{stamp}.csv")

        return dash.no_update


    # ── Selection: update stats to reflect only selected points ──
    @app.callback(
        Output("explorer-stats-table",    "data",  allow_duplicate=True),
        Output("explorer-selection-badge","children"),
        Input("explorer-scatter",         "selectedData"),
        State("explorer-data-store",      "data"),
        State("explorer-axis-store",      "data"),
        prevent_initial_call=True,
    )
    def update_stats_from_selection(selected_data, df_json, axis_data):
        if not df_json or not axis_data:
            return [], ""

        df      = pd.read_json(io.StringIO(df_json), orient="split")
        y_col   = axis_data.get("y", "cycle_time")
        color_col = axis_data.get("color", "none")

        # No active selection — show full dataset stats with no badge
        if not selected_data or not selected_data.get("points"):
            return _build_stats_table(df, y_col, color_col), ""

        # Extract cycle_ids from customdata[0] of each selected point
        selected_ids = {int(pt["customdata"][0])
                        for pt in selected_data["points"]
                        if pt.get("customdata") is not None}

        sel_df = df[df["cycle_id"].isin(selected_ids)]
        if sel_df.empty:
            return _build_stats_table(df, y_col, color_col), ""

        badge = f"— {len(sel_df):,} of {len(df):,} points selected"
        return _build_stats_table(sel_df, y_col, color_col), badge


    # ── Export: PDF of current plot and stats (respects selection) ──
    @app.callback(
        Output("explorer-pdf-download", "data"),
        Input("explorer-export-btn",    "n_clicks"),
        State("explorer-scatter",       "figure"),
        State("explorer-scatter",       "selectedData"),
        State("explorer-data-store",    "data"),
        State("explorer-axis-store",    "data"),
        prevent_initial_call=True,
    )
    def export_pdf(n_clicks, current_fig, selected_data, df_json, axis_data):
        if not df_json or not axis_data:
            return None
        try:
            from fpdf import FPDF, XPos, YPos
            import matplotlib
            matplotlib.use("Agg")
            import matplotlib.pyplot as plt

            df      = _load_df(df_json)
            y_col   = axis_data.get("y", "cycle_time")
            x_col   = axis_data.get("x", "hour_of_day")
            color_col = axis_data.get("color", "none")

            # Determine which rows to use
            if selected_data and selected_data.get("points"):
                selected_ids = {int(pt["customdata"][0])
                                for pt in selected_data["points"]
                                if pt.get("customdata") is not None}
                plot_df = df[df["cycle_id"].isin(selected_ids)]
                selection_note = f"{len(plot_df):,} selected points"
            else:
                plot_df = df
                selection_note = f"All {len(plot_df):,} points"

            x_label = next((o["label"] for o in X_AXIS_OPTIONS
                            if o["value"] == x_col), x_col)
            y_label = next((o["label"] for o in Y_AXIS_OPTIONS
                            if o["value"] == y_col), y_col)

            # Build matplotlib scatter
            fig, ax = plt.subplots(figsize=(10, 5))

            if color_col == "none" or color_col not in plot_df.columns:
                ax.scatter(plot_df[x_col], plot_df[y_col],
                           color="#2563eb", s=10, alpha=0.35)
            elif color_col == "mold_name":
                for mold in sorted(plot_df["mold_name"].dropna().unique()):
                    sub   = plot_df[plot_df["mold_name"] == mold]
                    color = MOLD_COLORS.get(mold, "#64748b")
                    ax.scatter(sub[x_col], sub[y_col],
                               color=color, s=10, alpha=0.35, label=mold)
                ax.legend(fontsize=8)
            else:
                categories = ([d for d in DAY_ORDER
                               if d in plot_df[color_col].unique()]
                              if color_col == "day_name"
                              else sorted(plot_df[color_col].dropna().unique()))
                for j, cat in enumerate(categories):
                    sub = plot_df[plot_df[color_col] == cat]
                    ax.scatter(sub[x_col], sub[y_col],
                               color=_category_color(color_col, cat, j),
                               s=10, alpha=0.35, label=str(cat))
                ax.legend(fontsize=8, ncol=2 if len(categories) > 12 else 1)

            # Trend lines, computed on exactly the points in this report
            fit_cfg  = axis_data.get("fit_cfg")
            fit_note = ""
            if fit_cfg:
                fits, _, _ = ft.compute_fits(plot_df, x_col, y_col,
                                             color_col, fit_cfg)
                if fits:
                    cmap = _color_map(plot_df, x_col, y_col, color_col)
                    for fit in fits:
                        color, dash_, width = _fit_style(fit, cmap)
                        if fit["kind"] == "bin":
                            if fit["group"] is None:
                                ax.errorbar(
                                    fit["x"], fit["y"],
                                    yerr=[fit["y"] - fit["q1"],
                                          fit["q3"] - fit["y"]],
                                    fmt="D-", color=color, ms=5, lw=1,
                                    capsize=2, label=fit["label"])
                            else:
                                ax.plot(fit["x"], fit["y"], "D-",
                                        color=color, ms=5, lw=1,
                                        label=fit["label"])
                            continue
                        ax.plot(fit["x"], fit["y"], color=color,
                                linestyle="-" if dash_ == "solid" else "--",
                                linewidth=width * 0.7,
                                label=_fit_legend_name(fit))
                    ax.legend(fontsize=7)
                    fit_note = (f"   |   Fits computed on the "
                                f"{len(plot_df):,} points shown")

            ax.set_xlabel(x_label)
            ax.set_ylabel(y_label)
            ax.set_title(f"{y_label} vs {x_label}")
            ax.grid(True, color="#e2e8f0", linewidth=0.5)
            fig.tight_layout()

            tmp_img = tempfile.NamedTemporaryFile(suffix=".png", delete=False)
            fig.savefig(tmp_img.name, dpi=150, bbox_inches="tight")
            tmp_img.close()
            plt.close(fig)

            # Build PDF
            stats_rows = _build_stats_table(plot_df, y_col, color_col)

            pdf = FPDF()
            pdf.add_page()
            pdf.set_font("Helvetica", "B", 16)
            pdf.set_text_color(30, 41, 59)
            pdf.cell(0, 10, "Cycle Analysis Report",
                     new_x=XPos.LMARGIN, new_y=YPos.NEXT)
            pdf.set_font("Helvetica", "", 10)
            pdf.set_text_color(100, 116, 139)
            pdf.cell(0, 6, f"{y_label} vs {x_label}   |   {selection_note}"
                           f"{fit_note}",
                     new_x=XPos.LMARGIN, new_y=YPos.NEXT)
            pdf.cell(0, 6,
                     f"Generated: {dt.datetime.now().strftime('%Y-%m-%d %H:%M')}",
                     new_x=XPos.LMARGIN, new_y=YPos.NEXT)
            pdf.ln(3)
            pdf.image(tmp_img.name, x=10, w=190)
            os.unlink(tmp_img.name)
            pdf.ln(4)

            if stats_rows:
                pdf.set_font("Helvetica", "B", 11)
                pdf.set_text_color(30, 41, 59)
                pdf.cell(0, 8, "Summary Statistics",
                         new_x=XPos.LMARGIN, new_y=YPos.NEXT)
                cols   = ["Group", "N", "Median", "Mean", "Std Dev", "Min", "Max"]
                widths = [55, 18, 25, 25, 25, 18, 18]
                pdf.set_font("Helvetica", "B", 9)
                pdf.set_fill_color(226, 232, 240)
                for col, w in zip(cols, widths):
                    pdf.cell(w, 7, col, border=1, fill=True)
                pdf.ln()
                pdf.set_font("Helvetica", "", 9)
                for i, row in enumerate(stats_rows):
                    pdf.set_fill_color(248, 250, 252) if i % 2 == 0 \
                        else pdf.set_fill_color(255, 255, 255)
                    for val, w in zip(
                        [str(row[c]) for c in cols], widths
                    ):
                        pdf.cell(w, 6, val, border=1, fill=True)
                    pdf.ln()

            pdf_bytes = bytes(pdf.output())
            filename  = (f"cycle_analysis_"
                         f"{dt.datetime.now().strftime('%Y%m%d_%H%M')}.pdf")
            return dcc.send_bytes(pdf_bytes, filename)

        except Exception as e:
            print(f"Cycle analysis PDF export error: {e}")
            return None
