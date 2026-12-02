#!/usr/bin/env python3
"""Charts for the brief - matplotlib (Agg) -> PNG bytes.

Deliberately English-only labels: GitHub runners have no CJK font installed and
tofu boxes in a chart are worse than English. Surrounding HTML stays Chinese.

If matplotlib is unavailable the pipeline still works (charts simply omitted).
"""
import io
import json
import os

try:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.ticker import FuncFormatter
    HAVE_MPL = True
except Exception:  # noqa: BLE001
    HAVE_MPL = False

STYLE = {
    "figure.facecolor": "white",
    "axes.facecolor": "white",
    "axes.edgecolor": "#d0d7de",
    "axes.grid": True,
    "grid.color": "#eef1f4",
    "grid.linewidth": 0.8,
    "axes.spines.top": False,
    "axes.spines.right": False,
    "font.size": 8,
    "axes.titlesize": 9,
    "axes.titleweight": "bold",
    "legend.fontsize": 7,
    "legend.frameon": False,
}
COLORS = ["#1f6feb", "#d29922", "#8250df", "#c9403a", "#2da44e", "#6e7781"]


def _save(fig):
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=140, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    return buf.getvalue()


def _fred_dates(pairs):
    try:
        from datetime import datetime as _d
        return [_d.strptime(d, "%Y-%m-%d") for d, _ in pairs]
    except Exception:  # noqa: BLE001
        return list(range(len(pairs)))


def _pairs(snap, key):
    """normalised [(date_str, value)] for a FRED series."""
    s = snap.get("fred", {}).get(key) or {}
    return s.get("series") or []


def _px(snap, key):
    p = snap.get("prices", {}).get(key) or {}
    return [c for c in (p.get("series") or []) if c is not None]


def _dates(n):
    return list(range(-(n - 1), 1))


def _dt(snap, key, n):
    """Real dates for the last n points of a price series (falls back to index)."""
    d = (snap.get("prices", {}).get(key) or {}).get("dates") or []
    d = d[-n:]
    if len(d) != n:
        return list(range(n))
    try:
        from datetime import datetime as _d
        return [_d.strptime(x, "%Y-%m-%d") for x in d]
    except Exception:  # noqa: BLE001
        return list(range(n))


def regime_chart(snap):
    if not HAVE_MPL:
        return None
    comp = snap.get("regime", {}).get("components", {})
    names = {"trend": "Trend", "vol": "Volatility", "credit": "Credit",
             "rates": "Rates", "dollar_cmdty": "USD/Cmdty", "breadth": "Breadth"}
    labels = [names.get(k, k) for k in comp]
    vals = [comp[k] for k in comp]
    with plt.rc_context(STYLE):
        fig, ax = plt.subplots(figsize=(7, 2.3))
        cols = ["#2da44e" if v > 0 else ("#6e7781" if v == 0 else "#c9403a") for v in vals]
        ax.barh(labels, vals, color=cols, height=0.6)
        ax.invert_yaxis()
        ax.axvline(0, color="#8b949e", linewidth=0.8)
        ax.set_xlim(-3.4, 3.4)
        ax.set_title(f"Regime components  (score {snap['regime']['score']}/10)")
        ax.grid(axis="y", visible=False)
        for y, v in enumerate(vals):
            ax.text(v + (0.12 if v >= 0 else -0.12), y, f"{v:+d}",
                    va="center", ha="left" if v >= 0 else "right", fontsize=7)
        return _save(fig)


def equity_chart(snap):
    if not HAVE_MPL:
        return None
    spx, ndx = _px(snap, "spx"), _px(snap, "ndx")
    if not spx:
        return None
    n = min(len(spx), 252)
    x = _dt(snap, "spx", n)
    base = spx[-n]
    with plt.rc_context(STYLE):
        fig, ax = plt.subplots(figsize=(7, 2.6))
        ax.plot(x, [v / base * 100 for v in spx[-n:]], color=COLORS[0], lw=1.3, label="S&P 500")
        if ndx:
            m = min(len(ndx), 252)
            ax.plot(_dt(snap, "ndx", m), [v / ndx[-m] * 100 for v in ndx[-m:]],
                    color=COLORS[1], lw=1.1, label="Nasdaq 100")
        if len(spx) >= 200:
            ma_full = [sum(spx[i - 199:i + 1]) / 200 for i in range(199, len(spx))]
            ax.plot(x, [v / base * 100 for v in ma_full[-n:]], color="#8b949e",
                    lw=1.0, ls="--", label="S&P 200DMA")
        ax.axhline(100, color="#c9d1d9", lw=0.8)
        ax.set_title("Equities, rebased to 100 (1y) with 200-day MA")
        ax.legend(loc="upper left", ncol=3)
        if isinstance(x[0], object) and not isinstance(x[0], int):
            fig.autofmt_xdate(rotation=0, ha="center")
        return _save(fig)


def vol_chart(snap):
    if not HAVE_MPL:
        return None
    vix, vix3 = _px(snap, "vix"), _px(snap, "vix3m")
    if not vix:
        return None
    with plt.rc_context(STYLE):
        fig, ax = plt.subplots(figsize=(7, 2.3))
        n = min(len(vix), 252)
        x = _dt(snap, "vix", n)
        ax.plot(x, vix[-n:], color=COLORS[3], lw=1.3, label="VIX")
        ratio_txt = ""
        if vix3:
            m = min(len(vix3), 252)
            ax.plot(_dt(snap, "vix3m", m), vix3[-m:], color=COLORS[0], lw=1.1, label="VIX 3M")
            k = min(n, m)
            if k and vix3[-1]:
                ratio_txt = f"   VIX/VIX3M = {vix[-1] / vix3[-1]:.2f}  (<1 calm, >1 panic)"
        ax.set_title("Volatility and term structure" + ratio_txt)
        ax.legend(loc="upper left", ncol=2)
        ax.set_ylabel("index")
        return _save(fig)

def rates_chart(snap):
    if not HAVE_MPL:
        return None
    nom = _pairs(snap, "DGS10")
    real = _pairs(snap, "DFII10")
    spread = _pairs(snap, "T10Y2Y")
    if not nom and not real:
        return None
    with plt.rc_context(STYLE):
        fig, ax = plt.subplots(figsize=(7, 2.4))
        if nom:
            ax.plot(_fred_dates(nom), [v for _, v in nom], color=COLORS[0], lw=1.3, label="10Y nominal")
        if real:
            ax.plot(_fred_dates(real), [v for _, v in real], color=COLORS[2], lw=1.2, label="10Y real (TIPS)")
        if spread:
            ax.plot(_fred_dates(spread), [v for _, v in spread], color=COLORS[1], lw=1.0,
                    ls="--", label="2s10s spread")
        ax.axhline(0, color="#c9d1d9", lw=0.8)
        ax.set_title("Rates: nominal vs real vs curve (%)")
        ax.legend(loc="upper left", ncol=3)
        return _save(fig)


def credit_chart(snap):
    if not HAVE_MPL:
        return None
    hy = _pairs(snap, "BAMLH0A0HYM2")
    ig = _pairs(snap, "BAMLC0A0CM")
    if not hy:
        return None
    with plt.rc_context(STYLE):
        fig, ax = plt.subplots(figsize=(7, 2.2))
        ax.plot(_fred_dates(hy), [v for _, v in hy], color=COLORS[3], lw=1.3, label="HY OAS")
        if ig:
            ax2 = ax.twinx()
            ax2.plot(_fred_dates(ig), [v for _, v in ig], color=COLORS[0], lw=1.1, label="IG OAS (rhs)")
            ax2.set_ylabel("IG OAS %")
            ax2.grid(False)
            ax2.spines["right"].set_visible(True)
            ax2.spines["right"].set_color("#d0d7de")
            lines, labels = ax.get_legend_handles_labels()
            lines2, labels2 = ax2.get_legend_handles_labels()
            ax.legend(lines + lines2, labels + labels2, loc="upper left", ncol=2)
        else:
            ax.legend(loc="upper left")
        ax.set_title("Credit spreads - they lead equities by 2-4 weeks")
        return _save(fig)


def macro_chart(snap):
    if not HAVE_MPL:
        return None
    series = {k: _px(snap, k) for k in ("dxy", "wti", "gold", "copper")}
    series = {k: v for k, v in series.items() if v}
    if not series:
        return None
    with plt.rc_context(STYLE):
        fig, ax = plt.subplots(figsize=(7, 2.4))
        for i, (k, v) in enumerate(series.items()):
            m = min(len(v), 252)
            ax.plot(_dt(snap, k, m), [y / v[-m] * 100 for y in v[-m:]], color=COLORS[i % len(COLORS)],
                    lw=1.2, label=k.upper())
        ax.axhline(100, color="#c9d1d9", lw=0.8)
        ax.set_title("Dollar and commodities, rebased to 100 (1y)")
        ax.legend(loc="upper left", ncol=4)
        return _save(fig)


CHARTS = {
    "regime": ("仓位评分构成", regime_chart),
    "equity": ("指数与 200 日线（归一化）", equity_chart),
    "vol": ("波动率与期限结构", vol_chart),
    "rates": ("名义利率 / 实际利率 / 曲线", rates_chart),
    "credit": ("信用利差（领先股市 2–4 周）", credit_chart),
    "macro": ("美元与商品（归一化）", macro_chart),
}


def build(snap):
    """[(key, title, png_bytes)] - empty list when matplotlib is missing."""
    out = []
    if not HAVE_MPL:
        return out
    for key, (title, fn) in CHARTS.items():
        try:
            png = fn(snap)
        except Exception as e:  # noqa: BLE001
            print(f"[charts] {key} failed: {type(e).__name__}: {e}")
            png = None
        if png:
            out.append((key, title, png))
    return out


if __name__ == "__main__":
    HERE = os.path.dirname(os.path.abspath(__file__))
    snap = json.load(open(os.path.join(HERE, "snapshot.json"), encoding="utf-8"))
    charts = build(snap)
    print([(k, t, len(b)) for k, t, b in charts])