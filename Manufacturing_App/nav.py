"""
nav.py

Shared page header with a dropdown menu listing every page.

Usage in a page layout:

    from nav import navbar
    ...
    navbar("Cycle Analysis")

The argument (active_title) is the page's own label from PAGES, matching
exactly; it is used as the page heading and highlighted in the menu. Optional `right` places extra content (e.g. a
"last updated" stamp) to the left of the menu button.

The dropdown closes on an outside click, Escape, or when you pick a page.
That is browser-side behavior, so it is done by a small clientside callback
at the bottom of this file (JavaScript run by Dash itself) -- no files in
assets/ are needed. It relies on app.py's dcc.Location(id="url").

To add a page, add one (label, href) entry to PAGES -- every page's menu
updates automatically.
"""

from dash import Input, Output, clientside_callback, dcc, html

PAGES = [
    ("Operator Performance", "/"),
    ("Cycle Analysis",       "/cycle-analysis"),
    ("Resin Analysis",       "/resin-analysis"),
    ("Operator Management",  "/operators"),
    ("Equipment Management",  "/equipment"),
]

_FONT = "Inter, sans-serif"


def navbar(active_title: str, right=None):
    current = active_title
    items = []
    for label, href in PAGES:
        active = (label == current)
        items.append(dcc.Link(
            label, href=href,
            style={
                "display": "block", "padding": "9px 18px",
                "fontFamily": _FONT, "fontSize": "13px",
                "textDecoration": "none", "whiteSpace": "nowrap",
                "color": "#1d4ed8" if active else "#334155",
                "fontWeight": "600" if active else "400",
                "backgroundColor": "#eff6ff" if active else "#ffffff",
            },
        ))

    menu = html.Details(
        className="nav-menu",   # assets/nav_menu.js closes it on outside click
        style={"position": "relative"},
        children=[
            html.Summary("Menu ▾", style={
                "listStyle": "none", "cursor": "pointer",
                "padding": "6px 14px", "fontFamily": _FONT,
                "fontSize": "13px", "fontWeight": "500",
                "color": "#e2e8f0", "border": "1px solid #475569",
                "borderRadius": "6px", "userSelect": "none",
            }),
            html.Div(items, style={
                "position": "absolute", "right": "0", "top": "38px",
                "minWidth": "200px", "backgroundColor": "#ffffff",
                "border": "1px solid #e2e8f0", "borderRadius": "8px",
                "boxShadow": "0 8px 24px rgba(15, 23, 42, 0.18)",
                "overflow": "hidden", "zIndex": "1000",
            }),
        ],
    )

    return html.Div(
        style={
            "backgroundColor": "#1e293b", "padding": "14px 28px",
            "display": "flex", "alignItems": "center",
            "justifyContent": "space-between",
        },
        children=[
            html.Div([
                html.Span("ROCKWELL MANUFACTURING", style={
                    "fontSize": "11px", "fontWeight": "600",
                    "color": "#94a3b8", "letterSpacing": "0.15em",
                    "fontFamily": _FONT,
                }),
                html.H1(current, style={
                    "margin": "2px 0 0 0", "fontSize": "20px",
                    "fontWeight": "500", "color": "#f8fafc",
                    "fontFamily": _FONT,
                }),
            ]),
            html.Div(
                style={"display": "flex", "alignItems": "center",
                       "gap": "20px"},
                children=([right, menu] if right is not None else [menu])
                         + [html.Div(id="nav-menu-sink",
                                     style={"display": "none"})],
            ),
        ],
    )


# ---------------------------------------------------------------------------
# Close-the-menu behavior (runs in the browser)
#
# Fires on every page change (dcc.Location pathname) and, the first time,
# installs document-level listeners: click outside the menu, click a page
# link inside it, or press Escape -> close it.
# ---------------------------------------------------------------------------

clientside_callback(
    """
    function (pathname) {
        function closeMenus() {
            document.querySelectorAll("details.nav-menu[open]")
                .forEach(function (d) { d.removeAttribute("open"); });
        }
        closeMenus();                                  // page just changed
        if (!window._navMenuBound) {
            window._navMenuBound = true;
            document.addEventListener("click", function (e) {
                var menu = e.target.closest
                    ? e.target.closest("details.nav-menu") : null;
                if (!menu || e.target.closest("a")) closeMenus();
            });
            document.addEventListener("keydown", function (e) {
                if (e.key === "Escape") closeMenus();
            });
        }
        return window.dash_clientside.no_update;
    }
    """,
    Output("nav-menu-sink", "children"),
    Input("url", "pathname"),
)
