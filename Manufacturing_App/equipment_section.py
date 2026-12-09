"""
equipment_section.py

"Bag ID Cards" panel for the Operator Management page.

  - Print N new bag cards: numbers are chosen automatically (rolling order,
    skipping numbers still in use) and logged so they aren't reused soon.
  - Reprint specific bag numbers (lost/damaged card) -- not logged.
  - Status table of all 99 bag numbers.

operators_page.py calls layout() and register_callbacks(app).
"""

import re
import datetime as dt

import yaml
from dash import dcc, html, dash_table, Input, Output, State
from PIL import Image

from analytics import get_connection
import id_cards
import equipment_cards as eq

CONFIG_FILE = 'config_vars.yaml'
with open(CONFIG_FILE, 'r') as f:
    DB_PATH = yaml.safe_load(f)['db_path']

TEMPLATE_PATH = "assets/Portrait_white_ID.png"
FONT_PATH     = "assets/Roboto-Black.ttf"

LABEL = {
    "fontSize": "11px", "fontWeight": "600", "color": "#475569",
    "letterSpacing": "0.06em", "textTransform": "uppercase",
    "marginBottom": "6px", "display": "block",
}
TITLE = {**LABEL, "fontSize": "13px", "color": "#1e293b",
         "textTransform": "none", "marginBottom": "14px"}
PANEL = {
    "backgroundColor": "#ffffff", "border": "1px solid #e2e8f0",
    "borderRadius": "8px", "padding": "20px", "marginBottom": "16px",
}
INPUT = {
    "width": "100%", "padding": "7px 10px", "fontFamily": "Inter, sans-serif",
    "fontSize": "13px", "color": "#1e293b", "backgroundColor": "#ffffff",
    "border": "1px solid #cbd5e1", "borderRadius": "6px", "outline": "none",
}
BTN_PRIMARY = {
    "padding": "9px 20px", "backgroundColor": "#2563eb", "color": "#ffffff",
    "border": "none", "borderRadius": "6px", "fontFamily": "Inter, sans-serif",
    "fontWeight": "600", "fontSize": "13px", "cursor": "pointer",
    "marginTop": "8px",
}
BTN_SECONDARY = {
    **BTN_PRIMARY, "backgroundColor": "#ffffff", "color": "#2563eb",
    "border": "1px solid #2563eb",
}
MSG = {"marginTop": "8px", "fontSize": "12px", "color": "#64748b",
       "minHeight": "18px"}

STATUS_COLORS = {
    eq.ST_AVAILABLE: "#f0fdf4",
    eq.ST_ACTIVE:    "#eff6ff",
    eq.ST_OFFLINE:   "#fffbeb",
    eq.ST_RETIRED:   "#f1f5f9",
    eq.ST_PENDING:   "#f5f3ff",
}


def _status_rows():
    conn = get_connection(DB_PATH)
    try:
        return eq.get_bag_status(conn)
    finally:
        conn.close()


def layout():
    return html.Div(style={"display": "flex", "gap": "16px",
                           "alignItems": "flex-start"}, children=[

        # Left: print / reprint
        html.Div(style={"flex": "0 0 38%"}, children=[
            html.Div(style=PANEL, children=[
                html.Label("Print New Bag Cards", style=TITLE),

                html.Label("How many new bags?", style=LABEL),
                dcc.Input(id="eq-count", type="number", min=1, max=99,
                          step=1, value=4, debounce=True, style=INPUT),

                html.Div(style={"marginTop": "12px"}, children=[
                    html.Label("Continue after bag # (optional)", style=LABEL),
                    dcc.Input(id="eq-start-after", type="number", min=0,
                              max=99, step=1, debounce=True,
                              placeholder="Blank = continue from last issued",
                              style=INPUT),
                ]),

                html.Div(id="eq-preview", style={
                    "marginTop": "12px", "padding": "10px 12px",
                    "backgroundColor": "#f8fafc",
                    "border": "1px solid #e2e8f0", "borderRadius": "6px",
                    "fontSize": "13px", "color": "#1e293b",
                }),

                html.Button("Generate PDF & Record Numbers",
                            id="eq-generate-btn", style=BTN_PRIMARY),
                html.Div(id="eq-gen-msg", style=MSG),
            ]),

            html.Div(style=PANEL, children=[
                html.Label("Reprint Existing Bag Cards", style=TITLE),
                html.Label("Bag numbers", style=LABEL),
                dcc.Input(id="eq-reprint-numbers", type="text",
                          placeholder="e.g. 5, 12, 40", debounce=True,
                          style=INPUT),
                html.Button("Reprint PDF", id="eq-reprint-btn",
                            style=BTN_SECONDARY),
                html.Div("Reprints are not logged and don't change availability.",
                         style={**MSG, "marginTop": "6px"}),
                html.Div(id="eq-reprint-msg", style=MSG),
            ]),

            dcc.Download(id="eq-pdf-download"),
            dcc.Store(id="eq-refresh", data=0),
        ]),

        # Right: status table
        html.Div(style={"flex": "1 1 0", "minWidth": 0}, children=[
            html.Div(style=PANEL, children=[
                html.Label("Bag Number Status", style=TITLE),
                html.Div(
                    f"Idle up to {eq.BAG_OFFLINE_MAX_DAYS} days = Offline "
                    f"(repair). Longer = Retired. A retired bag's number is "
                    f"held for {eq.BAG_REUSE_AFTER_DAYS // 30} months after its "
                    f"last cycle (so the bag tracking never mistakes a new "
                    f"bag for an old one), then frees itself.",
                    style={**MSG, "marginTop": 0, "marginBottom": "10px"}),
                dash_table.DataTable(
                    id="eq-status-table",
                    columns=[
                        {"name": "Bag #",       "id": "number"},
                        {"name": "ID",          "id": "id_string"},
                        {"name": "Status",      "id": "status"},
                        {"name": "Last cycle",  "id": "last_seen"},
                        {"name": "Card printed", "id": "issued_at"},
                        {"name": "Idle (days)", "id": "idle_days"},
                        {"name": "Available on", "id": "available_on"},
                    ],
                    data=_status_rows(),
                    sort_action="native",
                    filter_action="native",
                    page_size=100,
                    style_table={"maxHeight": "560px", "overflowY": "auto"},
                    style_header={
                        "backgroundColor": "#f1f5f9", "color": "#475569",
                        "fontWeight": "600", "fontSize": "12px",
                        "border": "1px solid #e2e8f0", "padding": "8px 12px",
                    },
                    style_cell={
                        "backgroundColor": "#ffffff", "color": "#1e293b",
                        "fontSize": "13px", "border": "1px solid #e2e8f0",
                        "padding": "6px 12px", "textAlign": "left",
                        "fontFamily": "Inter, sans-serif",
                    },
                    style_data_conditional=[
                        {"if": {"filter_query": f'{{status}} = "{s}"'},
                         "backgroundColor": c}
                        for s, c in STATUS_COLORS.items()
                    ],
                ),
            ]),
        ]),
    ])


def _load_template():
    return Image.open(TEMPLATE_PATH)


def register_callbacks(app):

    # Preview of the numbers that would be issued + status table refresh
    @app.callback(
        Output("eq-preview",      "children"),
        Output("eq-status-table", "data"),
        Input("eq-count",         "value"),
        Input("eq-start-after",   "value"),
        Input("eq-refresh",       "data"),
    )
    def refresh_view(count, start_after, _refresh):
        rows = _status_rows()
        if not count or count < 1:
            return "Enter how many bags to print.", rows
        conn = get_connection(DB_PATH)
        try:
            numbers, start = eq.next_bag_numbers(
                conn, int(count),
                None if start_after is None else int(start_after))
        finally:
            conn.close()

        if not numbers:
            return "No bag numbers are currently available.", rows
        text = "Next numbers: " + ", ".join(str(n) for n in numbers)
        if len(numbers) < count:
            text += (f"  (only {len(numbers)} available -- "
                     f"the rest are still in use)")
        return text, rows

    # Generate PDF for new bags and record them
    @app.callback(
        Output("eq-pdf-download", "data"),
        Output("eq-gen-msg",      "children"),
        Output("eq-refresh",      "data"),
        Input("eq-generate-btn",  "n_clicks"),
        State("eq-count",         "value"),
        State("eq-start-after",   "value"),
        State("eq-refresh",       "data"),
        prevent_initial_call=True,
    )
    def generate_new(n_clicks, count, start_after, refresh):
        if not count or count < 1:
            return None, "Enter how many bags to print.", refresh
        try:
            conn = get_connection(DB_PATH, read_only=False)
            try:
                numbers, _ = eq.next_bag_numbers(
                    conn, int(count),
                    None if start_after is None else int(start_after))
                if not numbers:
                    return None, "No bag numbers are currently available.", refresh

                pdf_bytes = id_cards.generate_equipment_pdf(
                    [(eq.BAG_PREFIX, n) for n in numbers],
                    _load_template(), FONT_PATH,
                )
                # Record only after the PDF built successfully
                eq.record_issuance(conn, numbers)
            finally:
                conn.close()

            filename = f"bag_cards_{dt.datetime.now():%Y%m%d_%H%M}.pdf"
            msg = "✓ Generated and recorded bag(s): " + \
                  ", ".join(str(n) for n in numbers)
            if len(numbers) < count:
                msg += f"  ({count - len(numbers)} short -- not enough free numbers)"
            return dcc.send_bytes(pdf_bytes, filename), msg, (refresh or 0) + 1
        except Exception as e:
            return None, f"Error: {e}", refresh

    # Reprint specific numbers (not logged)
    @app.callback(
        Output("eq-pdf-download", "data", allow_duplicate=True),
        Output("eq-reprint-msg",  "children"),
        Input("eq-reprint-btn",   "n_clicks"),
        State("eq-reprint-numbers", "value"),
        prevent_initial_call=True,
    )
    def reprint(n_clicks, text):
        nums = []
        for tok in re.findall(r"\d+", text or ""):
            n = int(tok)
            if n not in nums:
                nums.append(n)
        if not nums:
            return None, "Enter one or more bag numbers."
        bad = [n for n in nums if n not in eq.BAG_NUMBERS]
        if bad:
            return None, f"Bag numbers must be 1-99 (got {bad})."
        try:
            pdf_bytes = id_cards.generate_equipment_pdf(
                [(eq.BAG_PREFIX, n) for n in nums],
                _load_template(), FONT_PATH,
            )
            filename = f"bag_cards_reprint_{dt.datetime.now():%Y%m%d_%H%M}.pdf"
            return dcc.send_bytes(pdf_bytes, filename), \
                   "✓ Reprinted: " + ", ".join(map(str, nums))
        except Exception as e:
            return None, f"Error: {e}"
