"""
equipment_page.py

Equipment Management page (/equipment): bag ID cards and bag number status.
All the logic lives in equipment_section.py / equipment_cards.py.

app.py needs:
    import equipment_page
    ...
    if pathname == "/equipment":
        return equipment_page.layout()
    ...
    equipment_page.register_callbacks(app)

nav.py needs an "Equipment" / "/equipment" entry in PAGES (same as the
other pages).
"""

from dash import dcc, html

import equipment_section

try:
    from nav import navbar
except ImportError:          # fallback if nav.py isn't present
    navbar = None


def _header():
    if navbar is not None:
        return navbar("Equipment")
    return html.Div(style={
        "backgroundColor": "#1e293b", "padding": "14px 28px",
        "display": "flex", "alignItems": "center",
        "justifyContent": "space-between",
    }, children=[
        html.H1("Equipment Management", style={
            "margin": 0, "fontSize": "20px", "fontWeight": "500",
            "color": "#f8fafc", "fontFamily": "Inter, sans-serif"}),
        dcc.Link("← Cycle Time Reports", href="/", style={
            "color": "#94a3b8", "fontSize": "13px",
            "textDecoration": "none"}),
    ])


def layout():
    return html.Div(
        style={"backgroundColor": "#f1f5f9", "minHeight": "100vh",
               "fontFamily": "Inter, sans-serif"},
        children=[
            _header(),
            html.Div(style={"padding": "20px 28px"},
                     children=[equipment_section.layout()]),
        ],
    )


def register_callbacks(app):
    equipment_section.register_callbacks(app)
