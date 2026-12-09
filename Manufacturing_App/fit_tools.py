"""
fit_tools.py

Regression and moving-average fits for scatter plots. Pure computation, no
Dash code, so any analysis page can use it.

Main entry point:

    fits, rows, notes = compute_fits(df, x_col, y_col, color_col, cfg)

    df         DataFrame of plotted points
    x_col      X column: numeric or datetime (anything else is skipped)
    y_col      Y column (numeric)
    color_col  column used for "Color By" ("none" = no grouping)
    cfg        dict, see DEFAULT_CFG

Returns
    fits   list of dicts for drawing: {group, kind, label, x, y, r2}
           (x is datetime-typed again when the X axis is a date axis)
    rows   list of dicts for a results table (one row per coefficient, or
           one row for a moving average)
    notes  list of strings: anything skipped and why

Regression is ordinary least squares with centered X, using numpy and scipy
only. With "adjust for" factors it is a multiple regression; the line drawn
is the model's prediction across the X range with every other factor held at
its average in the data (categorical factors are dummy-coded against their
most common level, so their average is the share of points at each level).
"""

import numpy as np
import pandas as pd
from scipy import stats

DEFAULT_CFG = {
    "regression": "none",     # "none" | "linear" | "poly"
    "degree":     2,          # polynomial degree (used when regression == "poly")
    "extras":     [],         # factor keys from FACTORS (multiple regression)
    "ma":         False,      # draw a moving average
    "ma_window":  50,         # window size
    "ma_mode":    "points",   # "points" (number of points) | "x" (X-axis units)
    "scopes":     ["overall"],  # any of "overall", "group"
}

# Factors that can be added to a regression ("adjust for").
# key -> (label, kind, column or special)
FACTORS = {
    "date":       ("Date (days)",          "num", "cycle_timestamp"),
    "hour_of_day": ("Hour of day",         "num", "hour_of_day"),
    "bag_cycles": ("Bag lifetime cycles",  "num", "bag_cycles"),
    "bag_days":   ("Bag days in service",  "num", "bag_days"),
    "mold_name":  ("Mold",                 "cat", "mold_name"),
    "shift":      ("Shift",                "cat", "shift"),
    "operator":   ("Operator",             "cat", "operator_name"),
    "bag":        ("Bag",                  "cat", "bag_label"),
}

# A factor that is the X axis itself can't also be an adjustment.
_X_EQUIVALENT = {
    "cycle_timestamp": "date",
    "hour_of_day":     "hour_of_day",
    "bag_cycles":      "bag_cycles",
    "bag_days":        "bag_days",
}

MIN_POINTS = 5
MAX_LINE_POINTS = 1500


# ---------------------------------------------------------------------------
# X axis handling
# ---------------------------------------------------------------------------

def x_kind(series: pd.Series):
    """'date', 'num', or None if the column can't be fit (e.g. day names)."""
    if pd.api.types.is_datetime64_any_dtype(series):
        return "date"
    if pd.api.types.is_numeric_dtype(series):
        return "num"
    return None


def _to_numeric_x(series: pd.Series, kind: str, origin):
    if kind == "date":
        return ((series - origin).dt.total_seconds() / 86400.0).to_numpy(float)
    return series.to_numpy(float)


def _from_numeric_x(vals: np.ndarray, kind: str, origin):
    if kind == "date":
        return origin + pd.to_timedelta(vals, unit="D")
    return vals


# ---------------------------------------------------------------------------
# OLS
# ---------------------------------------------------------------------------

def _independent_columns(X: np.ndarray, tol: float = 1e-9) -> list[int]:
    """
    Indices of columns to keep so that X has full column rank, preferring
    earlier columns (so the intercept and X terms are kept, and redundant
    dummy/extra columns are the ones dropped). Gram-Schmidt.
    """
    keep, basis = [], []
    for j in range(X.shape[1]):
        v = X[:, j].astype(float).copy()
        norm0 = np.linalg.norm(v)
        if norm0 == 0:
            continue
        for q in basis:
            v -= q * (q @ v)
        if np.linalg.norm(v) > tol * max(norm0, 1.0):
            basis.append(v / np.linalg.norm(v))
            keep.append(j)
    return keep


def ols(X: np.ndarray, y: np.ndarray) -> dict:
    """OLS fit with classical standard errors and p-values."""
    n, k = X.shape
    beta, *_ = np.linalg.lstsq(X, y, rcond=None)
    resid = y - X @ beta
    dof = n - k
    sse = float(resid @ resid)
    sst = float(((y - y.mean()) ** 2).sum())
    out = {"beta": beta, "n": n, "k": k, "dof": dof}

    if dof > 0:
        sigma2 = sse / dof
        cov = sigma2 * np.linalg.inv(X.T @ X)
        se = np.sqrt(np.clip(np.diag(cov), 0, None))
        with np.errstate(divide="ignore", invalid="ignore"):
            t = beta / se
        p = 2 * stats.t.sf(np.abs(t), dof)
    else:
        se = np.full(k, np.nan)
        p = np.full(k, np.nan)

    r2 = 1 - sse / sst if sst > 0 else np.nan
    adj = (1 - (1 - r2) * (n - 1) / dof) if (dof > 0 and np.isfinite(r2)) else np.nan
    out.update(se=se, p=p, r2=r2, adj_r2=adj)
    return out


# ---------------------------------------------------------------------------
# Design matrix
# ---------------------------------------------------------------------------

def _factor_columns(d: pd.DataFrame, keys: list[str], origin):
    """
    Build the extra-factor columns for rows of d.
    Returns (columns: list[np.ndarray], names: list[str]).
    """
    cols, names = [], []
    for key in keys:
        label, kind, col = FACTORS[key]
        if kind == "num":
            if key == "date":
                v = ((d["cycle_timestamp"] - d["cycle_timestamp"].min())
                     .dt.total_seconds() / 86400.0).to_numpy(float)
            else:
                v = d[col].to_numpy(float)
            cols.append(v)
            names.append(label)
        else:
            s = d[col].fillna("Unknown").astype(str)
            levels = s.value_counts().index.tolist()      # most common first
            for lev in levels[1:]:                        # first = reference
                cols.append((s == lev).to_numpy(float))
                names.append(f"{label}: {lev} (vs {levels[0]})")
    return cols, names


def _clean_subset(df, x_col, y_col, extras):
    """Drop rows missing X, Y, or a numeric extra factor."""
    need = [x_col, y_col]
    for key in extras:
        label, kind, col = FACTORS[key]
        if kind == "num":
            need.append("cycle_timestamp" if key == "date" else col)
    return df.dropna(subset=list(dict.fromkeys(need))).copy()


# ---------------------------------------------------------------------------
# Regression for one set of points
# ---------------------------------------------------------------------------

def fit_regression(d, x_col, y_col, kind, origin, degree, extras):
    """
    Fit y ~ poly(x, degree) [+ extras] on DataFrame d.
    Returns (result_dict, line_x, line_y) or raises ValueError (message is a
    human-readable reason the fit was skipped).
    """
    d = _clean_subset(d, x_col, y_col, extras)
    n = len(d)
    if n < MIN_POINTS:
        raise ValueError(f"only {n} usable point(s)")

    x = _to_numeric_x(d[x_col], kind, origin)
    y = d[y_col].to_numpy(float)
    if np.ptp(x) == 0:
        raise ValueError("X has no spread")

    x_mean = x.mean()
    xc = x - x_mean

    cols = [np.ones(n)]
    names = ["Intercept (at mean X)"]
    for p in range(1, degree + 1):
        cols.append(xc ** p)
        names.append("X (slope per day)" if (p == 1 and kind == "date")
                     else "X (slope)" if p == 1 else f"X^{p}")
    n_xterms = len(cols)

    extra_cols, extra_names = _factor_columns(d, extras, origin)
    cols += extra_cols
    names += extra_names

    X = np.column_stack(cols)
    keep = _independent_columns(X)
    if not set(range(n_xterms)).issubset(keep):
        raise ValueError("X has too few distinct values for this fit")
    dropped = [names[j] for j in range(len(names)) if j not in keep]
    X = X[:, keep]
    kept_names = [names[j] for j in keep]
    if n - X.shape[1] < 1:
        raise ValueError(f"too few points ({n}) for {X.shape[1]} terms")

    res = ols(X, y)
    res["names"] = kept_names
    res["dropped"] = dropped

    # Prediction line: sweep X, hold every other column at its average.
    grid = np.linspace(x.min(), x.max(), 200)
    gc = grid - x_mean
    gcols = [np.ones(200)] + [gc ** p for p in range(1, degree + 1)]
    gcols += [np.full(200, c.mean()) for c in extra_cols]
    G = np.column_stack(gcols)[:, keep]
    line_y = G @ res["beta"]
    line_x = _from_numeric_x(grid, kind, origin)
    return res, line_x, line_y


# ---------------------------------------------------------------------------
# Moving average
# ---------------------------------------------------------------------------

def moving_average_full(x: np.ndarray, y: np.ndarray, window: float,
                        mode: str):
    """
    Centered moving average of y ordered by x, every value (no thinning).
    mode "points": window = number of points.
    mode "x":      window = width in X units (days on a date axis);
                   one value per distinct X.
    Returns (x_sorted, ma, n_in_window), finite values only.
    """
    order = np.argsort(x, kind="stable")
    xs, ys = x[order], y[order]
    if mode == "x":
        cs = np.concatenate([[0.0], np.cumsum(ys)])
        lo = np.searchsorted(xs, xs - window / 2, side="left")
        hi = np.searchsorted(xs, xs + window / 2, side="right")
        cnt = hi - lo
        ma = (cs[hi] - cs[lo]) / cnt
        # identical X -> identical value; keep one per X
        _, first = np.unique(xs, return_index=True)
        xs, ma, cnt = xs[first], ma[first], cnt[first]
    else:
        w = max(int(round(window)), 1)
        roll = pd.Series(ys).rolling(w, center=True,
                                     min_periods=max(2, w // 2))
        ma = roll.mean().to_numpy()
        cnt = roll.count().to_numpy()
    ok = np.isfinite(ma)
    return xs[ok], ma[ok], cnt[ok].astype(int)


def moving_average(x: np.ndarray, y: np.ndarray, window: float, mode: str):
    """Same as moving_average_full, thinned to MAX_LINE_POINTS for drawing."""
    xs, ma, _ = moving_average_full(x, y, window, mode)
    if len(xs) > MAX_LINE_POINTS:
        idx = np.linspace(0, len(xs) - 1, MAX_LINE_POINTS).astype(int)
        xs, ma = xs[idx], ma[idx]
    return xs, ma


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------

def _groups(df, color_col, scopes):
    """List of (group_label or None, subset). None = all data."""
    out = []
    if "overall" in scopes or color_col in (None, "none") \
            or color_col not in df.columns:
        out.append((None, df))
    if "group" in scopes and color_col not in (None, "none") \
            and color_col in df.columns:
        for cat, sub in df.groupby(color_col, sort=True, dropna=True):
            out.append((str(cat), sub))
    return out


def reg_label(cfg):
    if cfg["regression"] == "linear":
        return "Linear fit"
    return f"Polynomial fit (deg {int(cfg['degree'])})"


def ma_label(cfg):
    unit = "pts" if cfg["ma_mode"] == "points" else "x-units"
    w = cfg["ma_window"]
    w = int(w) if float(w).is_integer() else w
    return f"Moving avg ({w} {unit})"


def _fmt_x(v, kind):
    if kind == "date":
        return pd.Timestamp(v).strftime("%Y-%m-%d %H:%M:%S")
    return float(f"{float(v):.6g}")


def compute_fits(df, x_col, y_col, color_col, cfg, ma_rows=None):
    """
    ma_rows: optional list; if given, every moving-average value is appended
    to it as {Group, Window, X, Moving Avg, N in window} (unthinned).
    """
    cfg = {**DEFAULT_CFG, **(cfg or {})}
    want_reg = cfg["regression"] in ("linear", "poly")
    want_ma  = bool(cfg["ma"])
    fits, rows, notes = [], [], []
    if df is None or df.empty or not (want_reg or want_ma):
        return fits, rows, notes

    kind = x_kind(df[x_col]) if x_col in df.columns else None
    if kind is None:
        notes.append("Fits need a numeric or date X axis (day-of-week isn't "
                     "supported).")
        return fits, rows, notes

    valid = df.dropna(subset=[x_col, y_col])
    origin = valid[x_col].min() if kind == "date" else None

    degree = 1 if cfg["regression"] == "linear" else max(int(cfg["degree"]), 2)
    extras = [k for k in cfg["extras"]
              if k in FACTORS and _X_EQUIVALENT.get(x_col) != k]
    ignored = [FACTORS[k][0] for k in cfg["extras"]
               if _X_EQUIVALENT.get(x_col) == k]
    if ignored:
        notes.append("Not adjusted for (it is the X axis): "
                     + ", ".join(ignored) + ".")

    for group, sub in _groups(valid, color_col, cfg["scopes"]):
        gname = group if group is not None else "All data"

        if want_reg:
            try:
                res, lx, ly = fit_regression(sub, x_col, y_col, kind, origin,
                                             degree, extras)
                label = f"{reg_label(cfg)} - {gname}"
                fits.append({"group": group, "kind": "reg", "label": label,
                             "x": lx, "y": ly, "r2": res["r2"]})
                for nm, b, se, p in zip(res["names"], res["beta"],
                                        res["se"], res["p"]):
                    rows.append({
                        "Group": gname, "Fit": reg_label(cfg),
                        "N": res["n"], "R²": res["r2"],
                        "Adj R²": res["adj_r2"], "Term": nm,
                        "Coefficient": b, "Std Err": se, "p-value": p,
                    })
                if res["dropped"]:
                    notes.append(f"{gname}: left out redundant term(s): "
                                 + ", ".join(res["dropped"]) + ".")
            except ValueError as e:
                notes.append(f"{gname}: no regression ({e}).")

        if want_ma:
            xs_all = _to_numeric_x(sub[x_col], kind, origin)
            ys_all = sub[y_col].to_numpy(float)
            if len(xs_all) < MIN_POINTS:
                notes.append(f"{gname}: no moving average "
                             f"(only {len(xs_all)} point(s)).")
            else:
                fx, fy, fn = moving_average_full(xs_all, ys_all,
                                                 cfg["ma_window"],
                                                 cfg["ma_mode"])
                if ma_rows is not None:
                    xdisp = _from_numeric_x(fx, kind, origin)
                    for xv, mv, nv in zip(xdisp, fy, fn):
                        ma_rows.append({
                            "Group": gname, "Window": ma_label(cfg),
                            "X": _fmt_x(xv, kind),
                            "Moving Avg": float(f"{mv:.6g}"),
                            "N in window": int(nv),
                        })
                if len(fx) > MAX_LINE_POINTS:
                    idx = np.linspace(0, len(fx) - 1,
                                      MAX_LINE_POINTS).astype(int)
                    mx, my = fx[idx], fy[idx]
                else:
                    mx, my = fx, fy
                if len(mx) == 0:
                    notes.append(f"{gname}: window too small for a "
                                 f"moving average.")
                else:
                    fits.append({"group": group, "kind": "ma",
                                 "label": f"{ma_label(cfg)} - {gname}",
                                 "x": _from_numeric_x(mx, kind, origin),
                                 "y": my, "r2": None})
                    rows.append({
                        "Group": gname, "Fit": ma_label(cfg),
                        "N": len(xs_all), "R²": None, "Adj R²": None,
                        "Term": "(line only)", "Coefficient": None,
                        "Std Err": None, "p-value": None,
                    })
    return fits, rows, notes
