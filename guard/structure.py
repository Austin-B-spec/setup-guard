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

    A candidate high must be at least ``min_leg_atr`` ATR above the nearest
    preceding pivot low; a candidate low must be that far below the preceding
    pivot high. Smaller counter-swings stay available through ``pivots`` for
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
    ext_highs = []
    for i in highs:
        prior_lows = [k for k in lows if k < i]
        following_lows = [k for k in lows if k > i]
        anchor = l[prior_lows[-1]] if prior_lows else None
        if anchor is not None and h[i] - anchor >= threshold:
            ext_highs.append(i)
        if following_lows and h[i] - min(l[k] for k in following_lows) >= threshold:
            ext_highs.append(i)
    ext_lows = []
    for i in lows:
        prior_highs = [k for k in highs if k < i]
        following_highs = [k for k in highs if k > i]
        anchor = h[prior_highs[-1]] if prior_highs else None
        if anchor is not None and anchor - l[i] >= threshold:
            ext_lows.append(i)
        if following_highs and max(h[k] for k in following_highs) - l[i] >= threshold:
            ext_lows.append(i)
    ext_highs = sorted(set(ext_highs))
    ext_lows = sorted(set(ext_lows))
    return ext_highs, ext_lows


def bos_events(df: pd.DataFrame, n: int = 2, *, external: bool = False,
               min_leg_atr: float = 1.0):
    """Every break of structure, counted only when a candle BODY closes beyond
    a confirmed swing. Wick-only breaks are ignored (they are inducement)."""
    highs, lows = (external_pivots(df, n, min_leg_atr) if external else pivots(df, n))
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


__all__ = ["Bos", "mirror", "pivots", "external_pivots", "bos_events", "trend_bias", "trend_from_streak", "atr",
           "bearish_fvgs", "last_bullish_candle", "np"]

