"""Market structure helpers: swing points, breaks of structure, trend bias.

All functions work on a pandas DataFrame with columns open, high, low, close
(index 0..N-1, oldest first) and only closed candles.
"""
from dataclasses import dataclass

import numpy as np
import pandas as pd


@dataclass
class Bos:
    i: int            # bar whose body closed beyond the level
    dir: str          # "up" or "down"
    level: float      # swing price that was broken
    swing_idx: int    # bar of the swing that was broken
    origin_idx: int = -1  # external swing that delivered the break (structural mode)


def mirror(df: pd.DataFrame) -> pd.DataFrame:
    """Flip prices upside down so a buy setup can be read with sell logic."""
    out = df.copy()
    out["open"], out["close"] = -df["open"], -df["close"]
    out["high"], out["low"] = -df["low"], -df["high"]
    return out


def pivots(df: pd.DataFrame, n: int = 2):
    """Swing highs/lows: a bar higher (lower) than the n bars on each side."""
    h, l = df["high"].to_numpy(), df["low"].to_numpy()
    highs, lows = [], []
    for i in range(n, len(df) - n):
        left_h, right_h = h[i - n:i], h[i + 1:i + n + 1]
        if h[i] > left_h.max() and h[i] >= right_h.max():
            highs.append(i)
        left_l, right_l = l[i - n:i], l[i + 1:i + n + 1]
        if l[i] < left_l.min() and l[i] <= right_l.min():
            lows.append(i)
    return highs, lows


def external_pivots(df: pd.DataFrame, n: int = 2, min_leg_atr: float = 1.0):
    """Filter local pivots to meaningful external swings.

    Keep alternating pivot pairs only when the move between them is at least
    ``min_leg_atr`` ATR. Smaller zigzags stay available through ``pivots`` for
    internal liquidity, but do not redefine the higher-timeframe trend/range.
    This is a relative swing-size filter, not a price prediction.
    """
    highs, lows = pivots(df, n)
    if not highs or not lows:
        return [], []
    h, l = df["high"].to_numpy(), df["low"].to_numpy()
    threshold = max(atr(df, 14) * float(min_leg_atr), 1e-12)
    # A pivot is external only when price has delivered away from it by a
    # meaningful amount before another pivot in that same direction appears.
    # This rejects tiny zigzags like the user's circled 4H sequence while
    # retaining all raw pivots for internal-liquidity analysis.
    sequence = sorted([(i, "H") for i in highs] + [(i, "L") for i in lows])
    ext_highs, ext_lows = [], []
    for (i, kind_i), (j, kind_j) in zip(sequence, sequence[1:]):
        if kind_i == kind_j:
            continue
        distance = h[i] - l[j] if kind_i == "H" else h[j] - l[i]
        if distance >= threshold:
            (ext_highs if kind_i == "H" else ext_lows).append(i)
            (ext_lows if kind_j == "L" else ext_highs).append(j)
    ext_highs, ext_lows = sorted(set(ext_highs)), sorted(set(ext_lows))
    return ext_highs, ext_lows


def structural_bos_events(df: pd.DataFrame, min_pullback_atr: float = 1.0):
    """External (swing) structure, the way it is marked by hand on the 4-hour.

    Inside a downtrend the range is protected high -> leg low. A new low only
    becomes a confirmed lower low after price pulls back from it by at least
    ``min_pullback_atr`` x ATR; smaller pullbacks are internal structure, so the
    leg just keeps extending. A break of structure is a BODY close beyond the
    confirmed low, and the pullback high that delivered it becomes the new
    protected high (the lower high). A body close above the protected high is a
    change of character. Uptrends mirror this.

    Each event keeps ``origin_idx``: the external swing that caused the break
    (the high a sell order block sits at, or the low for buys)."""
    h, l, c = df["high"].to_numpy(), df["low"].to_numpy(), df["close"].to_numpy()
    N = len(df)
    if N < 3:
        return []
    thr = max(atr(df, 14) * float(min_pullback_atr), 1e-12)
    hi_i = lo_i = 0
    trend = start = None
    for i in range(N):
        if h[i] > h[hi_i]:
            hi_i = i
        if l[i] < l[lo_i]:
            lo_i = i
        if hi_i != lo_i and h[hi_i] - l[lo_i] >= thr:
            trend, start = ("up" if hi_i > lo_i else "down"), i
            break
    if trend is None:
        return []
    prot, ext = (lo_i, hi_i) if trend == "up" else (hi_i, lo_i)
    events = []
    for i in range(start + 1, N):
        if trend == "down":
            if c[i] > h[prot]:                       # change of character up
                o = prot + int(l[prot:i].argmin())
                events.append(Bos(i, "up", float(h[prot]), prot, o))
                trend, prot, ext = "up", o, i
                continue
            if l[i] < l[ext]:
                pb = ext + 1 + int(h[ext + 1:i].argmax()) if i > ext + 1 else None
                confirmed = pb is not None and h[pb] - l[ext] >= thr
                if not confirmed:
                    ext = i                          # internal pullback: leg extends
                elif c[i] < l[ext]:                  # body close past a confirmed low
                    events.append(Bos(i, "down", float(l[ext]), ext, pb))
                    prot, ext = pb, i
        else:
            if c[i] < l[prot]:                       # change of character down
                o = prot + int(h[prot:i].argmax())
                events.append(Bos(i, "down", float(l[prot]), prot, o))
                trend, prot, ext = "down", o, i
                continue
            if h[i] > h[ext]:
                pb = ext + 1 + int(l[ext + 1:i].argmin()) if i > ext + 1 else None
                confirmed = pb is not None and h[ext] - l[pb] >= thr
                if not confirmed:
                    ext = i
                elif c[i] > h[ext]:
                    events.append(Bos(i, "up", float(h[ext]), ext, pb))
                    prot, ext = pb, i
    return events


def bos_events(df: pd.DataFrame, n: int = 2, *, external: bool = False,
               min_leg_atr: float = 1.0):
    """Every break of structure, counted only when a candle BODY closes beyond
    a confirmed swing. Wick-only breaks are ignored (they are inducement).
    ``external=True`` reads swing (external) structure only: see
    ``structural_bos_events``."""
    if external:
        return structural_bos_events(df, min_leg_atr)
    highs, lows = pivots(df, n)
    h, l, c = df["high"].to_numpy(), df["low"].to_numpy(), df["close"].to_numpy()
    events, act_h, act_l = [], [], []
    hp = lp = 0
    for i in range(len(df)):
        while hp < len(highs) and highs[hp] + n < i:
            act_h.append(highs[hp]); hp += 1
        while lp < len(lows) and lows[lp] + n < i:
            act_l.append(lows[lp]); lp += 1
        up = [k for k in act_h if c[i] > h[k]]
        if up:
            k = max(up)
            events.append(Bos(i, "up", float(h[k]), k))
            act_h = [x for x in act_h if x not in up]
        down = [k for k in act_l if c[i] < l[k]]
        if down:
            k = max(down)
            events.append(Bos(i, "down", float(l[k]), k))
            act_l = [x for x in act_l if x not in down]
    return events


def trend_bias(events):
    """Direction of the trend. One break against the trend (a CHoCH) is treated
    as a likely trap: the bias only flips after two breaks in a row the other way.
    Returns (bias, pending_choch_count, choppy)."""
    bias, against = None, 0
    for e in events:
        if bias is None:
            bias = e.dir
        elif e.dir == bias:
            against = 0
        else:
            against += 1
            if against >= 2:
                bias, against = e.dir, 0
    last = [e.dir for e in events[-6:]]
    flips = sum(1 for a, b in zip(last, last[1:]) if a != b)
    choppy = len(last) >= 5 and flips >= 4
    return bias, against, choppy


def trend_from_streak(events, min_streak: int = 3):
    """Varis: structure over time in one direction = the TREND.
    The trend is the direction of the most recent run of at least `min_streak`
    breaks of structure in a row the same way (he uses 3-4). Shorter runs the
    other way after it are only structure, not a new trend yet.
    Returns (trend_dir or None, length of that run)."""
    runs, cur, n = [], None, 0
    for e in events:
        if e.dir == cur:
            n += 1
        else:
            if cur is not None:
                runs.append((cur, n))
            cur, n = e.dir, 1
    if cur is not None:
        runs.append((cur, n))
    for d, k in reversed(runs):
        if k >= min_streak:
            return d, k
    return None, 0


def atr(df: pd.DataFrame, n: int = 14) -> float:
    h, l, c = df["high"], df["low"], df["close"]
    tr = pd.concat([h - l, (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    return float(tr.tail(n).mean())


def bearish_fvgs(df: pd.DataFrame, start: int, end: int):
    """Fair value gaps left by a drop: candle q-1's low sits above candle q+1's high.
    Returns list of (q, gap_bottom, gap_top)."""
    h, l = df["high"].to_numpy(), df["low"].to_numpy()
    out = []
    for q in range(max(start, 1), min(end, len(df) - 2) + 1):
        if l[q - 1] > h[q + 1]:
            out.append((q, float(h[q + 1]), float(l[q - 1])))
    return out


def last_bullish_candle(df: pd.DataFrame, at: int, back: int = 6) -> int:
    o, c = df["open"].to_numpy(), df["close"].to_numpy()
    for j in range(at, max(at - back, -1), -1):
        if c[j] > o[j]:
            return j
    return at


__all__ = ["Bos", "mirror", "pivots", "external_pivots", "structural_bos_events", "bos_events", "trend_bias", "trend_from_streak", "atr",
           "bearish_fvgs", "last_bullish_candle", "np"]

