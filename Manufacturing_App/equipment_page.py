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

The page menu lives in nav.py (PAGES entry "Equipment Management").
"""

from dash import html

import equipment_section

from nav import navbar


def layout():
    return html.Div(
        style={"backgroundColor": "#f1f5f9", "minHeight": "100vh",
               "fontFamily": "Inter, sans-serif"},
        children=[
            navbar("Equipment Management"),
            html.Div(style={"padding": "20px 28px"},
                     children=[equipment_section.layout()]),
        ],
    )


def register_callbacks(app):
    equipment_section.register_callbacks(app)
