"""Steps 1-3: trend, last break of structure, and the point of interest (POI).

Everything is written for SELLS (supply zone above price). Buys are handled by
flipping the chart upside down with structure.mirror(), running the same code,
and flipping the answers back.
"""
import pandas as pd

from .structure import (atr, bearish_fvgs, bos_events, last_bullish_candle,
                        mirror, pivots, trend_bias, trend_from_streak)


def read_trend(d1: pd.DataFrame, h4: pd.DataFrame, n: int = 2, min_streak: int = 3) -> dict:
    """Step 1 + 2 on the Daily (falls back to 4H when the Daily has too few breaks).

    Varis (Market Structure and Trend / Directional Bias videos):
    - STRUCTURE = the latest direction of breaks (short-term bias). One break
      against it is a likely trap; it flips after two in a row the other way.
    - TREND = structure in one direction over time: 3-4 breaks in a row
      (long-term bias).
    - Structure and trend agree  -> high probability setup.
      They disagree              -> low probability (still tradable, flagged)."""
    for tf, df in (("D1", d1), ("H4", h4)):
        ev = bos_events(df, n)
        if len(ev) < 2:
            continue
        bias, against, choppy = trend_bias(ev)
        trend_dir, streak = trend_from_streak(ev, min_streak)
        last_in_trend = next((e for e in reversed(ev) if e.dir == bias), None)
        return {
            "structure": bias,                # short-term bias (latest structure)
            "trend": trend_dir,               # long-term bias (3+ breaks one way)
            "streak": streak,
            "aligned": trend_dir == bias,     # True = high probability
            "tf": tf,
            "bias": bias,                     # "up" / "down"
            "direction": "buy" if bias == "up" else "sell",
            "choch_against": against,         # 1 = one break against trend (likely trap)
            "choppy": choppy,
            "bos_level": last_in_trend.level if last_in_trend else None,
            "bos_time": str(df["time"].iloc[last_in_trend.i]) if last_in_trend else None,
        }
    return {"tf": None, "bias": None, "direction": None, "choppy": True,
            "structure": None, "trend": None, "streak": 0, "aligned": False,
            "choch_against": 0, "bos_level": None, "bos_time": None}


def _refine_with_h1(h1: pd.DataFrame, ob_time, top: float, bottom: float):
    """Refine the 4H order block to the 1H candle that made the high
    (rulebook: POI on 4H, refined down to 1H)."""
    if h1 is None or h1.empty:
        return None
    win = h1[(h1["time"] >= ob_time) &
             (h1["time"] < ob_time + pd.Timedelta(hours=8))].reset_index(drop=True)
    if win.empty:
        return None
    hi = int(win["high"].idxmax())
    j = last_bullish_candle(win, hi, back=4)
    r_bottom = float(win["low"].iloc[j])
    r_top = max(float(win["high"].iloc[j]), float(win["high"].iloc[hi]))
    tol = (top - bottom) * 0.05
    if not (bottom - tol <= r_bottom < r_top <= top + tol):
        return None
    return r_bottom, r_top, win["time"].iloc[j]


# Your trading book: the POI is the ORDER BLOCK (last up candle before the drop
# that broke structure). Its fair value gap joins the zone only when the gap is
# small - here, no bigger than half the order block - so zones stay moderate.
FVG_MERGE_MAX = 0.5


def _adjoining_fvg(h4, ob):
    """The gap the impulse left right under a sell order block: (bottom, top) or None."""
    H, L = h4["high"].to_numpy(), h4["low"].to_numpy()
    q = ob + 1
    if q + 1 < len(h4) and L[q - 1] > H[q + 1]:
        return float(H[q + 1]), float(L[q - 1])
    return None


def _with_small_fvg(h4, ob, top, bottom):
    """Add the order block's own gap to the zone only if it is small.
    Returns (bottom, merged, big_gap): a big gap stays out of the zone and comes
    back as (bottom, top) to watch for a reaction - price rarely fills it all the
    way down to the order block."""
    gap = _adjoining_fvg(h4, ob)
    if gap and gap[0] < bottom and (gap[1] - gap[0]) <= FVG_MERGE_MAX * (top - bottom):
        return gap[0], True, None
    return bottom, False, gap


# a zone is an order block INSIDE premium/discount, never the whole half:
# no taller than a third of the true trading range
MAX_ZONE_OF_RANGE = 1 / 3


def _swept_liquidity(h4, i, start, n=1):
    """Did the high at bar i take out the last swing high before it (from start on)?
    An order block that swept liquidity is a stronger one."""
    H = h4["high"].to_numpy()
    sh, _ = pivots(h4, n)
    prior = [j for j in sh if start <= j < i - n]
    return bool(prior) and bool(H[i] > H[prior[-1]])


def _impulsive(h4, start, end, n=2):
    """Price ran from start to end with no swing structure in between
    (no lower high on the way down): an impulsive move."""
    if end - start < 3:
        return False
    sh, _ = pivots(h4, n)
    return not [k for k in sh if start < k < end]


def _supply_zones(h4, leg_hi, leg_lo, a):
    """Supply zones (demand, for buys): a base of 1-3 small-bodied candles right
    before a strong drop that closes below the base. Secondary to order blocks,
    and kept moderate (no taller than 1.5 x the 4-hour ATR)."""
    O, H, L, C = (h4[c].to_numpy() for c in ("open", "high", "low", "close"))
    body = abs(C - O)
    rng = (H - L).clip(min=1e-9)
    avg_body = float(body[max(0, leg_hi - 20):leg_lo + 1].mean() or 1e-9)
    out = []
    for d in range(max(leg_hi, 1), leg_lo + 1):
        if not (C[d] < O[d] and body[d] >= 1.5 * avg_body):
            continue  # not a strong drop candle
        base = []
        for j in range(d - 1, max(d - 4, -1), -1):
            if body[j] <= 0.5 * rng[j]:
                base.append(j)
            else:
                break
        if not base:
            continue
        top, bottom = float(H[base].max()), float(L[base].min())
        if C[d] >= bottom or top - bottom > 1.5 * a or top - bottom <= 0:
            continue
        out.append((min(base), top, bottom))
    return out


def _sell_poi(d1, h4, h1, n=2):
    ev = [e for e in bos_events(h4, n) if e.dir == "down"]
    if not ev:
        return None
    e = ev[-1]
    H, L, C = h4["high"].to_numpy(), h4["low"].to_numpy(), h4["close"].to_numpy()
    seg = h4.iloc[e.swing_idx:e.i + 1]
    leg_hi = int(seg["high"].idxmax())
    ob = last_bullish_candle(h4, leg_hi)
    # refine to the next candle if it swept the OB candle and left a gap
    if ob + 2 < len(h4) and H[ob + 1] > H[ob] and L[ob] > H[ob + 2]:
        ob = ob + 1
    top, bottom = float(max(H[ob], H[leg_hi])), float(L[ob])
    ob_time = h4["time"].iloc[ob]
    refined = _refine_with_h1(h1, ob_time, top, bottom)
    if refined:
        bottom, top, ob_time = refined[0], max(refined[1], float(H[leg_hi])), refined[2]
    bottom, merged, big_gap = _with_small_fvg(h4, ob, top, bottom)

    # --- the 5 order block checks ---
    checks = {}
    checks["broke_structure"] = True  # by construction: its leg made the last bearish BOS
    prev = max(ob - 1, 0)
    checks["swept_prev_wick"] = bool(max(H[ob], H[leg_hi]) > H[prev])
    checks["left_fvg"] = bool(bearish_fvgs(h4, ob, e.i + 1))
    # True trading range (Varis): from the high that caused the most recent
    # break of structure to the low made after that break, before the pullback.
    # Everything outside it is noise. Sells only come from its PREMIUM half
    # (above 50%), buys from its DISCOUNT half. The range high is the
    # invalidation point, the range low the final target.
    rng_hi = float(H[leg_hi])
    rng_lo = float(L[leg_hi:].min())
    eq = (rng_hi + rng_lo) / 2
    mid = (top + bottom) / 2
    checks["in_premium"] = bool(bottom > eq)  # the whole zone sits in premium
    checks["moderate_size"] = bool(top - bottom <= MAX_ZONE_OF_RANGE * (rng_hi - rng_lo))
    # liquidity in front: a swing high (or equal highs) below the zone, formed after it
    sh, _ = pivots(h4, 1)
    checks["liquidity_in_front"] = bool([k for k in sh if k > leg_hi + 1 and H[k] < bottom])

    # zone health
    a = atr(h4)
    dead = bool((C[leg_hi + 1:] > top).any())
    far = [i for i in range(leg_hi + 1, len(h4)) if H[i] < bottom - a]
    tapped_before = bool(far) and bool((H[leg_hi + 2:far[-1] + 1] >= bottom).any())
    draw = float(L[leg_hi:].min())  # where the BOS leg reached = draw on liquidity
    return {
        "top": top, "bottom": bottom, "ob_time": str(ob_time),
        "bos_level": e.level, "draw": draw, "checks": checks,
        "range_high": rng_hi, "range_low": rng_lo, "range_eq": eq,
        # zone in the top quarter of the range = the "best possible price"
        "extreme": bool(mid >= rng_lo + 0.75 * (rng_hi - rng_lo)),
        "valid": all(checks.values()), "dead": dead,
        "tapped_before": tapped_before, "atr_h4": a, "fvg_merged": merged,
        "watch_fvg": big_gap, "swept_liquidity": _swept_liquidity(h4, leg_hi, max(leg_hi - 40, 0)),
    }


def find_poi(direction, d1, h4, h1=None, n=2):
    if direction == "sell":
        return _sell_poi(d1, h4, h1, n)
    p = _sell_poi(mirror(d1), mirror(h4), mirror(h1) if h1 is not None else None, n)
    return _flip(p) if p else None


def _flip(p):
    """Turn a zone read on the upside-down chart back into a buy zone."""
    p["top"], p["bottom"] = -p["bottom"], -p["top"]
    p["bos_level"], p["draw"] = -p["bos_level"], -p["draw"]
    p["range_high"], p["range_low"] = -p["range_low"], -p["range_high"]
    p["range_eq"] = -p["range_eq"]
    if p.get("watch_fvg"):
        b, t = p["watch_fvg"]
        p["watch_fvg"] = (-t, -b)
    return p


def _overlap(a, b):
    inter = min(a["top"], b["top"]) - max(a["bottom"], b["bottom"])
    return inter > 0.5 * min(a["top"] - a["bottom"], b["top"] - b["bottom"])


def _sell_zones(d1, h4, h1, n=2):
    """Every POI inside the last bearish break-of-structure leg, nearest to price first.

    Varis (How To Choose The Right POI): you can't predict which POI price will
    use - order block, fair value gap or another block. Watch each one for the
    15-minute confirmation; if price runs straight through a zone, it's done and
    the next zone up is the one to watch."""
    main = _sell_poi(d1, h4, h1, n)
    if not main:
        return []
    main["kind"] = "order block (extreme)"
    zones = [main]
    ev = [e for e in bos_events(h4, n) if e.dir == "down"]
    e = ev[-1]
    H, L, C = h4["high"].to_numpy(), h4["low"].to_numpy(), h4["close"].to_numpy()
    seg = h4.iloc[e.swing_idx:e.i + 1]
    leg_hi = int(seg["high"].idxmax())
    leg_lo = leg_hi + int(L[leg_hi:].argmin())
    a = main["atr_h4"]
    sh, _ = pivots(h4, 1)
    cands = []
    impulsive = _impulsive(h4, leg_hi, leg_lo)
    if impulsive:
        # no structure on the way down: price tends to come back to a fair value
        # gap and carry on, so the gaps come first here (your trading book)
        for q, g_bot, g_top in bearish_fvgs(h4, leg_hi + 1, max(leg_lo - 1, leg_hi + 1)):
            cands.append(dict(start=q + 1, top=g_top, bottom=g_bot,
                              kind="fair value gap (impulsive move)", gap=True))
    # other order blocks: the last up candle before each lower high inside the leg,
    # only if the drop from it broke structure (closed below the low before it)
    for k in [k for k in sh if leg_hi < k < leg_lo]:
        ob = last_bullish_candle(h4, k)
        if ob <= leg_hi:
            continue
        prior_low = float(L[leg_hi + 1:k].min()) if k > leg_hi + 1 else float(L[leg_hi])
        if not (C[k + 1:leg_lo + 1] < prior_low).any():
            continue  # its drop never broke structure: not an order block
        top, bottom = float(max(H[ob], H[k])), float(L[ob])
        bottom, _merged, big_gap = _with_small_fvg(h4, ob, top, bottom)
        has_gap = bool(bearish_fvgs(h4, ob, min(ob + 4, len(h4) - 2)))
        cands.append(dict(start=ob, top=top, bottom=bottom, kind="order block", gap=has_gap,
                          watch_fvg=big_gap, swept=_swept_liquidity(h4, k, leg_hi)))
    # supply zones: a second kind of POI, used only when no order block works
    for start, top, bottom in _supply_zones(h4, max(leg_hi - 3, 0), leg_lo, a):
        cands.append(dict(start=start, top=top, bottom=bottom, kind="supply zone", gap=True))
    for cd in cands:
        start, top, bottom, kind, gap = cd["start"], cd["top"], cd["bottom"], cd["kind"], cd["gap"]
        if top <= bottom:
            continue
        checks = {
            "broke_structure": True,  # it sits inside the leg that broke structure
            "left_fvg": gap,
            "in_premium": bool(bottom > main["range_eq"]),
            "moderate_size": bool(top - bottom <= MAX_ZONE_OF_RANGE *
                                  (main["range_high"] - main["range_low"])),
            "liquidity_in_front": bool([j for j in sh if j > start and H[j] < bottom]),
        }
        z = {**{k: main[k] for k in ("bos_level", "draw", "range_high", "range_low",
                                      "range_eq", "atr_h4")},
             "top": top, "bottom": bottom, "ob_time": str(h4["time"].iloc[start]),
             "checks": checks, "valid": all(checks.values()),
             "dead": bool((C[start + 1:] > top).any()), "tapped_before": False,
             "extreme": False, "kind": kind, "secondary": kind == "supply zone",
             "watch_fvg": cd.get("watch_fvg"), "swept_liquidity": bool(cd.get("swept"))}
        if not any(_overlap(z, o) for o in zones):
            zones.append(z)
    zones.sort(key=lambda z: z["bottom"])  # lowest first = nearest for a sell pullback
    return zones


def find_pois(direction, d1, h4, h1=None, n=2):
    """All the zones, nearest to price first, each with its own checks."""
    if direction == "sell":
        return _sell_zones(d1, h4, h1, n)
    zones = [_flip(p) for p in _sell_zones(mirror(d1), mirror(h4),
                                           mirror(h1) if h1 is not None else None, n)]
    for z in zones:
        if z.get("kind") == "supply zone":
            z["kind"] = "demand zone"
    return zones


def pick_zone(zones):
    """The zone to watch now: the nearest valid one price hasn't broken.
    Returns (zone, broken_count, next_zone)."""
    primary = [z for z in zones if z["valid"] and not z.get("secondary")]
    z, broken, nxt = _first_alive(primary)
    if z:
        return z, broken, nxt
    # no order block (or gap) to watch: fall back to supply/demand zones
    z2, broken2, nxt2 = _first_alive([z for z in zones if z["valid"] and z.get("secondary")])
    return z2, broken + broken2, nxt2


def _first_alive(good):
    broken = 0
    for i, z in enumerate(good):
        if z["dead"]:
            broken += 1
            continue
        z["rank"], z["of"] = i + 1, len(good)
        return z, broken, (good[i + 1] if i + 1 < len(good) else None)
    return None, broken, None


def check_manual_zone(direction, zone, h4):
    """A zone you set yourself: skip the auto checks, still watch for invalidation."""
    df = h4 if direction == "sell" else mirror(h4)
    top, bottom = (zone["top"], zone["bottom"]) if direction == "sell" else (-zone["bottom"], -zone["top"])
    a = atr(df)
    return {"top": zone["top"], "bottom": zone["bottom"], "ob_time": "manual",
            "bos_level": zone.get("bos_level"), "draw": zone.get("target"),
            "checks": {"manual_zone": True}, "valid": True,
            "dead": bool(df["close"].iloc[-6:].gt(top).any()),
            "tapped_before": False, "atr_h4": a}
