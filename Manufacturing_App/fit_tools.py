"""
fit_tools.py

Regression, moving-average and binned-median fits for scatter plots. Pure
computation, no Dash code, so any analysis page can use it.

Main entry point:

    fits, rows, notes = compute_fits(df, x_col, y_col, color_col, cfg,
                                     extras=None)

    df         DataFrame of plotted points
    x_col      X column: numeric or datetime (anything else is skipped)
    y_col      Y column (numeric)
    color_col  column used for "Color By" ("none" = no grouping)
    cfg        dict, see DEFAULT_CFG
    extras     optional dict; if given it is filled with
                 "ma_rows"   every moving-average value (unthinned)
                 "bin_rows"  every binned-median row
                 "summaries" plain-language effect-size sentences

Returns
    fits   list of dicts for drawing: {group, kind, label, x, y, ...}
           kind is "reg", "ma" or "bin" (bins also carry q1, q3, n)
    rows   list of dicts for the regression results table
    notes  list of strings: anything skipped, and caveats

Regression
    Ordinary least squares ("ols") or a Huber M-estimator ("huber") that
    down-weights extreme points. Both use centered X. Standard errors are
    either classic ("classic") or cluster-robust grouped by bag ("bag"),
    which accounts for cycles from the same bag not being independent.
    Confidence intervals are 95%.

    With "adjust for" factors it is a multiple regression; the line drawn is
    the model's prediction across the X range with every other factor held
    at its average in the data (categorical factors are dummy-coded against
    their most common level, so their average is the share at each level).
"""

import numpy as np
import pandas as pd
from scipy import stats

DEFAULT_CFG = {
    "regression": "none",     # "none" | "linear" | "poly"
    "degree":     2,          # polynomial degree (when regression == "poly")
    "extras":     [],         # factor keys from FACTORS (multiple regression)
    "method":     "ols",      # "ols" | "huber" (robust)
    "se":         "classic",  # "classic" | "bag" (grouped by bag)
    "ma":         False,      # moving average
    "ma_window":  50,
    "ma_mode":    "points",   # "points" | "x" (X-axis units)
    "bins":       False,      # binned medians
    "bin_width":  None,       # X units; None = a sensible default per X
    "scopes":     ["overall"],  # any of "overall", "group"
    "x_label":    None,       # display names, used in the effect sentences
    "y_label":    None,
}

# Factors that can be added to a regression ("adjust for").
# key -> (label, kind, column)
FACTORS = {
    "date":          ("Date (days)",               "num", "cycle_timestamp"),
    "hour_of_day":   ("Hour of day",               "num", "hour_of_day"),
    "bag_cycles":    ("Bag lifetime cycles",       "num", "bag_cycles"),
    "bag_days":      ("Bag days in service",       "num", "bag_days"),
    "op_experience": ("Operator experience (yrs)", "num",
                      "operator_experience_years"),
    "mold_name":     ("Mold",                      "cat", "mold_name"),
    "shift":         ("Shift",                     "cat", "shift"),
    "operator":      ("Operator",                  "cat", "operator_name"),
    "bag":           ("Bag",                       "cat", "bag_label"),
}

# A factor that is the X axis itself can't also be an adjustment.
_X_EQUIVALENT = {
    "cycle_timestamp":           "date",
    "hour_of_day":               "hour_of_day",
    "bag_cycles":                "bag_cycles",
    "bag_days":                  "bag_days",
    "operator_experience_years": "op_experience",
}

# "Each +N units of X changes Y by ..." wording, per X column.
EFFECT_SCALE = {
    "bag_cycles":                (100, "100 bag lifetime cycles"),
    "bag_days":                  (30,  "30 bag days in service"),
    "cycle_timestamp":           (30,  "30 days"),
    "hour_of_day":               (1,   "hour of the day"),
    "operator_experience_years": (1,   "year of operator experience"),
    "cycle_time":                (1,   "minute of cycle time"),
    "layup_time":                (1,   "minute of layup time"),
    "close_time":                (1,   "minute of close time"),
    "resin_time":                (1,   "minute of resin time"),
}

# Default bin width (X units; days on a date axis) when none is given.
BIN_DEFAULT = {
    "bag_cycles": 25, "bag_days": 7, "cycle_timestamp": 7, "hour_of_day": 1,
    "operator_experience_years": 0.5, "cycle_time": 10, "layup_time": 5,
    "close_time": 5, "resin_time": 5,
}
TIME_COLS = {"cycle_time", "layup_time", "close_time", "resin_time"}

MIN_POINTS = 5
MIN_BIN_POINTS = 5
MAX_LINE_POINTS = 1500
FEW_CLUSTERS = 20
HUBER_C = 1.345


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


def _fmt_x(v, kind):
    if kind == "date":
        return pd.Timestamp(v).strftime("%Y-%m-%d %H:%M:%S")
    return float(f"{float(v):.6g}")


# ---------------------------------------------------------------------------
# Linear model fitting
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


def _mad_scale(r: np.ndarray) -> float:
    s = np.median(np.abs(r - np.median(r))) / 0.6744897501960817
    return s if s > 1e-12 else 1e-12


def huber_fit(X, y, c=HUBER_C, maxit=100, tol=1e-10):
    """Huber M-estimate by iteratively reweighted least squares."""
    beta = np.linalg.lstsq(X, y, rcond=None)[0]
    for _ in range(maxit):
        r = y - X @ beta
        s = _mad_scale(r)
        u = np.abs(r / s)
        w = np.where(u <= c, 1.0, c / np.maximum(u, 1e-300))
        sw = np.sqrt(w)
        new = np.linalg.lstsq(X * sw[:, None], y * sw, rcond=None)[0]
        done = np.max(np.abs(new - beta)) < tol * (1 + np.max(np.abs(beta)))
        beta = new
        if done:
            break
    r = y - X @ beta
    s = _mad_scale(r)
    return beta, s, r / s


def _cov_sandwich(X, psi, dpsi, s, codes):
    """Cluster-robust covariance (CR1) for an M-estimator; OLS: s=1."""
    n, k = X.shape
    G = int(codes.max()) + 1
    A = (X * dpsi[:, None]).T @ X
    Ainv = np.linalg.inv(A)
    scores = np.zeros((G, k))
    np.add.at(scores, codes, X * psi[:, None])
    B = scores.T @ scores
    fac = (G / (G - 1.0)) * ((n - 1.0) / (n - k))
    return fac * (s ** 2) * (Ainv @ B @ Ainv)


def fit_model(X, y, method="ols", cluster_codes=None, c=HUBER_C):
    """
    Fit y ~ X by OLS or Huber, with classic or cluster-robust (by
    cluster_codes) covariance. Returns beta, se, p, 95% CI, R², etc.
    """
    n, k = X.shape
    out = {"n": n, "k": k}
    clustered = cluster_codes is not None
    G = int(cluster_codes.max()) + 1 if clustered else None

    if method == "huber":
        beta, s, u = huber_fit(X, y, c)
        psi = np.clip(u, -c, c)
        dpsi = (np.abs(u) <= c).astype(float)
        out["downweighted"] = float(np.mean(np.abs(u) > c))
        if clustered:
            cov = _cov_sandwich(X, psi, dpsi, s, cluster_codes)
        else:
            # Huber's "H1" covariance (as in statsmodels RLM)
            m = dpsi.mean()
            kk = 1 + (k / n) * dpsi.var() / m ** 2
            cov = (kk ** 2 * (np.sum(psi ** 2) / (n - k)) * s ** 2
                   / (m ** 2)) * np.linalg.inv(X.T @ X)
        out["r2"] = out["adj_r2"] = np.nan   # not meaningful for a robust fit
    else:
        beta = np.linalg.lstsq(X, y, rcond=None)[0]
        e = y - X @ beta
        sse = float(e @ e)
        sst = float(((y - y.mean()) ** 2).sum())
        if clustered:
            cov = _cov_sandwich(X, e, np.ones(n), 1.0, cluster_codes)
        else:
            cov = (sse / (n - k)) * np.linalg.inv(X.T @ X)
        r2 = 1 - sse / sst if sst > 0 else np.nan
        out["r2"] = r2
        out["adj_r2"] = (1 - (1 - r2) * (n - 1) / (n - k)
                         if np.isfinite(r2) else np.nan)

    dof = (G - 1) if clustered else (n - k)
    se = np.sqrt(np.clip(np.diag(cov), 0, None))
    with np.errstate(divide="ignore", invalid="ignore"):
        t = beta / se
    p = 2 * stats.t.sf(np.abs(t), dof)
    tcrit = stats.t.ppf(0.975, dof)
    out.update(beta=beta, se=se, p=p, ci_lo=beta - tcrit * se,
               ci_hi=beta + tcrit * se, dof=dof, clusters=G)
    return out


# ---------------------------------------------------------------------------
# Design matrix
# ---------------------------------------------------------------------------

def _factor_columns(d: pd.DataFrame, keys: list[str]):
    """Extra-factor columns for rows of d -> (columns, names)."""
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


def fit_regression(d, x_col, y_col, kind, origin, degree, extras,
                   method="ols", se_type="classic"):
    """
    Fit y ~ poly(x, degree) [+ extras] on DataFrame d.
    Returns (result, line_x, line_y), or raises ValueError (message = why
    the fit was skipped). result["names"] are the term names.
    """
    d = _clean_subset(d, x_col, y_col, extras)
    n_before = len(d)
    clustered = (se_type == "bag" and "bag_number" in d.columns)
    if clustered:
        d = d[d["bag_number"].notna()]
    dropped_no_bag = n_before - len(d)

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

    extra_cols, extra_names = _factor_columns(d, extras)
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

    codes, se_used, fallback = None, "classic", None
    if clustered:
        codes = pd.factorize(d["bag_number"])[0]
        if codes.max() + 1 < 2:
            codes, fallback = None, "only one bag"
        else:
            se_used = "bag"

    res = fit_model(X, y, method=method, cluster_codes=codes)
    res.update(names=kept_names, dropped=dropped, se_used=se_used,
               fallback=fallback, dropped_no_bag=dropped_no_bag)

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
# Moving average and binned medians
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
        _, first = np.unique(xs, return_index=True)   # one value per X
        xs, ma, cnt = xs[first], ma[first], cnt[first]
    else:
        w = max(int(round(window)), 1)
        roll = pd.Series(ys).rolling(w, center=True,
                                     min_periods=max(2, w // 2))
        ma = roll.mean().to_numpy()
        cnt = roll.count().to_numpy()
    ok = np.isfinite(ma)
    return xs[ok], ma[ok], cnt[ok].astype(int)


def moving_average(x, y, window, mode):
    """moving_average_full, thinned to MAX_LINE_POINTS for drawing."""
    xs, ma, _ = moving_average_full(x, y, window, mode)
    if len(xs) > MAX_LINE_POINTS:
        idx = np.linspace(0, len(xs) - 1, MAX_LINE_POINTS).astype(int)
        xs, ma = xs[idx], ma[idx]
    return xs, ma


def binned_medians(x: np.ndarray, y: np.ndarray, width: float,
                   min_n: int = MIN_BIN_POINTS):
    """
    Median (and quartiles) of y in consecutive X bins of the given width,
    starting at min(x). Bins with fewer than min_n points are dropped.
    Returns a DataFrame: start, end, n, median, q1, q3.
    """
    width = float(width)
    idx = np.floor((x - x.min()) / width).astype(int)
    g = pd.DataFrame({"i": idx, "y": y}).groupby("i")["y"]
    out = pd.DataFrame({
        "n": g.size(), "median": g.median(),
        "q1": g.quantile(0.25), "q3": g.quantile(0.75),
    })
    out = out[out["n"] >= min_n].reset_index()
    out["start"] = x.min() + out["i"] * width
    out["end"] = out["start"] + width
    return out[["start", "end", "n", "median", "q1", "q3"]]


# ---------------------------------------------------------------------------
# Labels, grouping, wording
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
    base = ("Linear fit" if cfg["regression"] == "linear"
            else f"Polynomial fit (deg {int(cfg['degree'])})")
    return base + (" (robust)" if cfg["method"] == "huber" else "")


def ma_label(cfg):
    unit = "pts" if cfg["ma_mode"] == "points" else "x-units"
    w = cfg["ma_window"]
    w = int(w) if float(w).is_integer() else w
    return f"Moving avg ({w} {unit})"


def bin_label(width):
    w = int(width) if float(width).is_integer() else round(float(width), 4)
    return f"Binned median ({w}-unit bins)"


def _pfmt(p):
    if p is None or not np.isfinite(p):
        return "n/a"
    return "<0.0001" if p < 1e-4 else f"{p:.3g}"


def _effect_sentence(gname, res, x_col, y_col, cfg, adj_names):
    """One plain-language sentence for the X coefficient of a linear fit."""
    scale, unit = EFFECT_SCALE.get(x_col, (1, "1 unit of X"))
    i = next(j for j, nm in enumerate(res["names"]) if nm.startswith("X"))
    b, lo, hi, p = (res["beta"][i], res["ci_lo"][i], res["ci_hi"][i],
                    res["p"][i])
    y_name = cfg.get("y_label") or y_col
    y_unit = " min" if y_col in TIME_COLS else ""
    verb = "rises" if b * scale > 0 else "falls"
    excl = ("" if not np.isfinite(lo * hi) or lo * hi > 0
            else " The interval includes zero, so the direction isn't "
                 "established.")
    adj = (f"; adjusted for {', '.join(adj_names)}" if adj_names else "")
    return (f"{gname}: {y_name} {verb} by {abs(b * scale):.3g}{y_unit} per "
            f"{unit} (95% CI {lo * scale:+.3g} to {hi * scale:+.3g}{y_unit}; "
            f"p {_pfmt(p)}; N={res['n']:,}{adj}).{excl}")


# ---------------------------------------------------------------------------
# Adjusted (partial-residual) plot
# ---------------------------------------------------------------------------

def adjusted_plot_data(df, x_col, y_col, cfg):
    """
    Frisch-Waugh-Lovell "adjusted" view of a linear fit with adjust-for
    factors. Removes the factors' effect from both X and Y, then shifts the
    leftovers back to the original averages so the axes stay in real units.

    Returns (pts, info). pts has columns x_adj, y_adj and the original index;
    info has slope/CI/p (from the same model as the table), partial_r2,
    line_x/line_y, n, adjusted_for. Raises ValueError with a reason.
    """
    cfg = {**DEFAULT_CFG, **(cfg or {})}
    keys = [k for k in cfg["extras"]
            if k in FACTORS and _X_EQUIVALENT.get(x_col) != k]
    if not keys:
        raise ValueError("tick at least one 'Adjust for' factor")
    kind = x_kind(df[x_col]) if x_col in df.columns else None
    if kind is None:
        raise ValueError("needs a numeric or date X axis")
    d = _clean_subset(df, x_col, y_col, keys)
    clustered = (cfg["se"] == "bag" and "bag_number" in d.columns)
    if clustered:
        d = d[d["bag_number"].notna()]
    if len(d) < MIN_POINTS:
        raise ValueError(f"only {len(d)} usable point(s)")
    origin = d[x_col].min() if kind == "date" else None
    x = _to_numeric_x(d[x_col], kind, origin)
    y = d[y_col].to_numpy(float)
    if np.ptp(x) == 0:
        raise ValueError("X has no spread")
    cols, names = _factor_columns(d, keys)
    Z = np.column_stack([np.ones(len(d))] + cols)
    Z = Z[:, _independent_columns(Z)]
    if len(d) - Z.shape[1] < 2:
        raise ValueError("too few points for these factors")
    rx = x - Z @ np.linalg.lstsq(Z, x, rcond=None)[0]
    ry = y - Z @ np.linalg.lstsq(Z, y, rcond=None)[0]
    if np.ptp(rx) < 1e-12:
        raise ValueError("X is fully explained by the adjust-for factors")
    xa, ya = rx + x.mean(), ry + y.mean()

    codes = None
    if clustered:
        c = pd.factorize(d["bag_number"])[0]
        codes = c if c.max() >= 1 else None
    X2 = np.column_stack([np.ones(len(d)), rx])
    res = fit_model(X2, ry, cfg["method"], codes)
    # slope from the two-variable fit equals the multiple-regression
    # coefficient (OLS); df-correction differs slightly, so quote the
    # table's numbers for p/CI and use this only for the line.
    r = np.corrcoef(rx, ry)[0, 1]
    gx = np.linspace(xa.min(), xa.max(), 100)
    gy = res["beta"][0] + y.mean() + res["beta"][1] * (gx - x.mean())
    pts = pd.DataFrame({"x_adj": _from_numeric_x(xa, kind, origin)
                        if kind == "date" else xa, "y_adj": ya},
                       index=d.index)
    # plot dates as days-since-start numbers? keep real dates when possible
    info = {"slope": float(res["beta"][1]), "n": len(d),
            "partial_r2": float(r ** 2),
            "raw_r2": float(np.corrcoef(x, y)[0, 1] ** 2),
            "line_x": _from_numeric_x(gx, kind, origin),
            "line_y": gy, "adjusted_for": [FACTORS[k][0] for k in keys],
            "robust": cfg["method"] == "huber"}
    return pts, info


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------

def compute_fits(df, x_col, y_col, color_col, cfg, extras=None):
    cfg = {**DEFAULT_CFG, **(cfg or {})}
    want_reg = cfg["regression"] in ("linear", "poly")
    want_ma = bool(cfg["ma"])
    want_bins = bool(cfg["bins"])
    fits, rows, notes = [], [], []
    if extras is not None:
        extras.setdefault("ma_rows", [])
        extras.setdefault("bin_rows", [])
        extras.setdefault("summaries", [])
    if df is None or df.empty or not (want_reg or want_ma or want_bins):
        return fits, rows, notes

    kind = x_kind(df[x_col]) if x_col in df.columns else None
    if kind is None:
        notes.append("Fits need a numeric or date X axis (day-of-week isn't "
                     "supported).")
        return fits, rows, notes

    valid = df.dropna(subset=[x_col, y_col])
    origin = valid[x_col].min() if kind == "date" else None

    degree = 1 if cfg["regression"] == "linear" else max(int(cfg["degree"]), 2)
    extra_keys = [k for k in cfg["extras"]
                  if k in FACTORS and _X_EQUIVALENT.get(x_col) != k]
    ignored = [FACTORS[k][0] for k in cfg["extras"]
               if _X_EQUIVALENT.get(x_col) == k]
    if ignored:
        notes.append("Not adjusted for (it is the X axis): "
                     + ", ".join(ignored) + ".")
    adj_names = [FACTORS[k][0] for k in extra_keys]

    bin_width = cfg.get("bin_width") or BIN_DEFAULT.get(x_col, 1)
    few_cluster_groups = []

    for group, sub in _groups(valid, color_col, cfg["scopes"]):
        gname = group if group is not None else "All data"

        # ---------------- regression ----------------
        if want_reg:
            try:
                res, lx, ly = fit_regression(
                    sub, x_col, y_col, kind, origin, degree, extra_keys,
                    method=cfg["method"], se_type=cfg["se"])
                label = reg_label(cfg)
                r2 = res["r2"]
                fits.append({"group": group, "kind": "reg",
                             "label": f"{label} - {gname}",
                             "x": lx, "y": ly, "r2": r2})
                se_txt = ("grouped by bag" if res["se_used"] == "bag"
                          else "classic")
                for nm, b, se, lo, hi, p in zip(
                        res["names"], res["beta"], res["se"],
                        res["ci_lo"], res["ci_hi"], res["p"]):
                    rows.append({
                        "Group": gname, "Fit": label, "SE": se_txt,
                        "N": res["n"],
                        "Bags": res["clusters"] if res["se_used"] == "bag"
                                else None,
                        "R²": r2, "Adj R²": res["adj_r2"], "Term": nm,
                        "Coefficient": b, "Std Err": se,
                        "CI low": lo, "CI high": hi, "p-value": p,
                    })
                if (extras is not None and cfg["regression"] == "linear"):
                    extras["summaries"].append(
                        _effect_sentence(gname, res, x_col, y_col, cfg,
                                         adj_names))
                if res["dropped"]:
                    notes.append(f"{gname}: left out redundant term(s): "
                                 + ", ".join(res["dropped"]) + ".")
                if res["fallback"]:
                    notes.append(f"{gname}: grouped standard errors not "
                                 f"possible ({res['fallback']}); used "
                                 f"classic.")
                if res["se_used"] == "bag":
                    if res["dropped_no_bag"]:
                        notes.append(
                            f"{gname}: {res['dropped_no_bag']:,} cycle(s) "
                            f"with no bag number were left out of the "
                            f"regression.")
                    if res["clusters"] < FEW_CLUSTERS:
                        few_cluster_groups.append(
                            f"{gname} ({res['clusters']})")
                if cfg["method"] == "huber":
                    notes.append(
                        f"{gname}: robust fit down-weighted "
                        f"{res['downweighted'] * 100:.1f}% of points as "
                        f"outliers.")
            except ValueError as e:
                notes.append(f"{gname}: no regression ({e}).")

        # ---------------- moving average ----------------
        xs_all = _to_numeric_x(sub[x_col], kind, origin)
        ys_all = sub[y_col].to_numpy(float)

        if want_ma:
            if len(xs_all) < MIN_POINTS:
                notes.append(f"{gname}: no moving average "
                             f"(only {len(xs_all)} point(s)).")
            else:
                fx, fy, fn = moving_average_full(xs_all, ys_all,
                                                 cfg["ma_window"],
                                                 cfg["ma_mode"])
                if extras is not None:
                    xdisp = _from_numeric_x(fx, kind, origin)
                    for xv, mv, nv in zip(xdisp, fy, fn):
                        extras["ma_rows"].append({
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

        # ---------------- binned medians ----------------
        if want_bins:
            if len(xs_all) < MIN_POINTS:
                notes.append(f"{gname}: no binned medians "
                             f"(only {len(xs_all)} point(s)).")
            else:
                bm = binned_medians(xs_all, ys_all, bin_width)
                if bm.empty:
                    notes.append(f"{gname}: no bin has {MIN_BIN_POINTS}+ "
                                 f"points -- try a wider bin width.")
                else:
                    integer_x = (kind == "num"
                                 and float(bin_width) == 1.0
                                 and np.all(np.mod(xs_all, 1) == 0))
                    center = (bm["start"] if integer_x
                              else bm["start"] + float(bin_width) / 2)
                    fits.append({
                        "group": group, "kind": "bin",
                        "label": f"{bin_label(bin_width)} - {gname}",
                        "x": _from_numeric_x(center.to_numpy(), kind, origin),
                        "y": bm["median"].to_numpy(),
                        "q1": bm["q1"].to_numpy(), "q3": bm["q3"].to_numpy(),
                        "n": bm["n"].to_numpy(), "r2": None,
                    })
                    if extras is not None:
                        s_disp = _from_numeric_x(bm["start"].to_numpy(),
                                                 kind, origin)
                        e_disp = _from_numeric_x(bm["end"].to_numpy(),
                                                 kind, origin)
                        for sv, ev, n_, m_, q1, q3 in zip(
                                s_disp, e_disp, bm["n"], bm["median"],
                                bm["q1"], bm["q3"]):
                            extras["bin_rows"].append({
                                "Group": gname,
                                "Bin start": _fmt_x(sv, kind),
                                "Bin end": _fmt_x(ev, kind),
                                "N": int(n_),
                                "Median": float(f"{m_:.6g}"),
                                "Q1 (25%)": float(f"{q1:.6g}"),
                                "Q3 (75%)": float(f"{q3:.6g}"),
                            })

    if few_cluster_groups:
        notes.append(
            "Few bags (" + ", ".join(few_cluster_groups) + "): grouped "
            "standard errors are unreliable with fewer than about "
            f"{FEW_CLUSTERS} bags, so treat these p-values and intervals as "
            "rough.")
    return fits, rows, notes
