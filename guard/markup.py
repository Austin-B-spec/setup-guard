"""The bot's own marked-up chart: one picture, two panels.

Top: 4-hour - the POI zone (orange), the true trading range (grey) and its
     50% line (purple).
Bottom: 1-hour - the POI zone again, and once they happen: the liquidity
     sweep, the failure to swing (FTS), the change in state of delivery
     (CISD), the entry block and entry, stop loss (SL) and take profit (TP).
The bot reads the sweep/FTS/CISD on the 15-minute chart and marks them on
the 1-hour candle where they happened.
"""
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import pandas as pd  # noqa: E402
from matplotlib.patches import Rectangle  # noqa: E402

from .plan import planned_levels  # noqa: E402

UP, DOWN = "#26a69a", "#ef5350"


def _candles(ax, df):
    o, h, l, c = (df[k].to_numpy() for k in ("open", "high", "low", "close"))
    for i in range(len(df)):
        col = UP if c[i] >= o[i] else DOWN
        ax.vlines(i, l[i], h[i], color=col, linewidth=0.8)
        ax.add_patch(Rectangle((i - 0.35, min(o[i], c[i])), 0.7, max(abs(c[i] - o[i]), 1e-9),
                               color=col))
    ax.set_xlim(-1, len(df) + 8)
    step = max(len(df) // 6, 1)
    ax.set_xticks(range(0, len(df), step))
    ax.set_xticklabels([pd.Timestamp(t).strftime("%d %b %H:%M") for t in df["time"].iloc[::step]],
                       fontsize=7)


def _idx(df, when):
    """Candle index for a time (the candle that contains it), or None."""
    if not when:
        return None
    t = pd.Timestamp(when)
    if t.tzinfo is None:
        t = t.tz_localize("UTC")
    times = pd.to_datetime(df["time"])
    if t < times.iloc[0]:
        return None
    return int(times.searchsorted(t, side="right") - 1)


def _level(ax, y, text, color, n, style="--"):
    if y is None:
        return
    ax.axhline(y, color=color, linestyle=style, linewidth=1)
    ax.text(n + 0.5, y, f" {text} {y:,.5g}", color=color, fontsize=8, va="center")


def _zone(ax, lo, hi, n, color="orange", label="POI"):
    ax.add_patch(Rectangle((-1, lo), n + 1, hi - lo, color=color, alpha=0.18))
    ax.text(0, hi, f" {label}", color="#b35c00", fontsize=8, va="bottom")


def draw(r, path, bars_h4=120, bars_h1=120):
    frames = r.get("frames") or {}
    trend = r.get("trend") or {}
    structure_tf = trend.get("structure_tf") or "H4"
    structure_frame, h4, h1 = frames.get(structure_tf), frames.get("H4"), frames.get("H1")
    if structure_frame is None:
        structure_frame = h4
    if h4 is None or h1 is None or h4.empty or h1.empty:
        return None
    p, c, side = r["poi"], r.get("conf") or {}, r["direction"]
    h4, h1 = h4.tail(bars_h4).reset_index(drop=True), h1.tail(bars_h1).reset_index(drop=True)
    fig, (a4, a1) = plt.subplots(2, 1, figsize=(11, 10))
    fig.suptitle(f"{r['name']} {side.upper()} - Setup Guard", fontsize=12)

    # Plot the timeframe used to read external structure. The POI itself is
    # still sourced from the actual 4H candles and remains H4/H1 bounded.
    structure_frame = structure_frame.tail(bars_h4).reset_index(drop=True)
    _candles(a4, structure_frame)
    n4 = len(structure_frame)
    _zone(a4, p["bottom"], p["top"], n4)
    _level(a4, p.get("bos_level"), "last BOS", "#00bcd4", n4)
    _level(a4, p.get("range_high"), "range high", "#7f7f7f", n4, ":")
    _level(a4, p.get("range_low"), "range low", "#7f7f7f", n4, ":")
    _level(a4, p.get("range_eq"), "50%", "#9467bd", n4, ":")
    tfname = {"H4": "4-hour", "H6": "6-hour", "H8": "8-hour"}.get(structure_tf, "4-hour")
    daily = trend.get("daily_direction") or "unclear"
    structure = trend.get("structure") or "unclear"
    a4.set_title(f"{tfname}: last BOS, POI and trading range · Daily {daily} / structure {structure}", fontsize=10)

    # 1-hour: POI + what happened inside it
    _candles(a1, h1)
    n1 = len(h1)
    _zone(a1, p["bottom"], p["top"], n1)
    mark_up = side == "sell"   # sweep of a high for sells, of a low for buys
    i = _idx(h1, c.get("sweep_time"))
    if i is not None and c.get("protected") is not None:
        a1.annotate("Sweep", (i, c["protected"]), xytext=(i, c["protected"]),
                    color="#d62728", fontsize=9, ha="center",
                    va="bottom" if mark_up else "top", weight="bold")
        a1.plot(i, c["protected"], marker="v" if mark_up else "^", color="#d62728", markersize=9)
    i = _idx(h1, c.get("failed_swing_time"))
    if i is not None and c.get("failed_swing") is not None:
        a1.plot(i, c["failed_swing"], marker="x", color="#ff7f0e", markersize=9)
        a1.annotate("FTS", (i, c["failed_swing"]), color="#ff7f0e", fontsize=9, weight="bold",
                    va="bottom" if mark_up else "top")
    i, j = _idx(h1, c.get("failed_swing_time")), _idx(h1, c.get("cisd_time"))
    if j is not None and c.get("cisd_level") is not None:
        a1.hlines(c["cisd_level"], i if i is not None else max(j - 4, 0), j, color="#8c564b", linewidth=2)
        a1.annotate("CISD", (j, c["cisd_level"]), color="#8c564b", fontsize=9, weight="bold",
                    va="top" if mark_up else "bottom")
    b = c.get("entry_block")
    if b:
        a1.add_patch(Rectangle((max((j or n1 - 3), 0), b["bottom"]), n1 - (j or n1 - 3) + 6,
                               b["top"] - b["bottom"], color="#1f77b4", alpha=0.25))
    # Entry, stop loss and take profit only once price has swept liquidity,
    # failed to swing and changed state of delivery (CISD) - before that, the zone only.
    pl = r.get("plan")
    entry = stop = tp = None
    if c.get("step", 0) >= 8:
        if pl:
            entry, stop, tp = pl.get("entry"), pl.get("stop"), pl.get("tp")
            note = ""
        else:
            pv = planned_levels(side, p, structure_frame) or {}
            entry = (p["top"] + p["bottom"]) / 2
            stop, tp, note = pv.get("stop"), pv.get("tp"), " (planned)"
        _level(a1, entry, "Entry" + note, "#1f77b4", n1)
        _level(a1, stop, "SL" + note, "#d62728", n1)
        _level(a1, tp, "TP" + note, "#2ca02c", n1)
    lows = [x for x in (stop, tp, entry, p["bottom"], p["top"], h1["low"].min(), h1["high"].max())
            if x is not None]
    pad = (max(lows) - min(lows)) * 0.05
    a1.set_ylim(min(lows) - pad, max(lows) + pad)
    a1.set_title("1-hour: sweep, failure to swing (FTS), CISD, entry, stop loss, take profit"
                 if entry is not None else "1-hour: the zone (entry, stop and take profit come after the CISD)",
                 fontsize=10)
    fig.tight_layout()
    fig.savefig(path, dpi=90)
    plt.close(fig)
    return path


def safe_name(name):
    return name.replace(" ", "_").replace("/", "")

