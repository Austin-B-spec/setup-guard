"""Steps 1-3: trend, last break of structure, and the point of interest (POI).

Everything is written for SELLS (supply zone above price). Buys are handled by
flipping the chart upside down with structure.mirror(), running the same code,
and flipping the answers back.
"""
import pandas as pd

from .structure import (atr, bearish_fvgs, bos_events, last_bullish_candle,
                        external_pivots, mirror, pivots, trend_bias, trend_from_streak)


def read_trend(d1: pd.DataFrame, h4: pd.DataFrame, n: int = 2, min_streak: int = 3) -> dict:
    """Read the Daily leg first, then the selected structure timeframe.

    ``h4`` is normally the 4-hour frame. The scanner may pass 6-hour or 8-hour
    data only when 4-hour structure is unclear. Daily direction remains
    separate context; it is never substituted for the structure read.
    """
    daily_events = bos_events(d1, n, external=True)
    daily_leg = daily_events[-1].dir if daily_events else None

    events = bos_events(h4, n, external=True)
    bias, against, choppy = trend_bias(events)
    clear = len(events) >= 2 and not choppy
    structure = bias if clear else None
    structure_trend, streak = trend_from_streak(events, min_streak)
    last_bos = events[-1] if events else None
    return {
        "daily_direction": daily_leg,
        "trend": daily_leg,
        "structure": structure,
        "structure_trend": structure_trend,
        "streak": streak,
        "aligned": bool(daily_leg and structure and daily_leg == structure),
        "tf": "D1",
        "structure_tf": None,
        "bias": structure,
        "direction": "buy" if structure == "up" else "sell" if structure == "down" else None,
        "choch_against": against,
        "choppy": choppy,
        "structure_clear": clear,
        "bos_level": last_bos.level if last_bos else None,
        "bos_time": str(h4["time"].iloc[last_bos.i]) if last_bos else None,
    }


def _refine_with_h1(h1: pd.DataFrame, ob_time, top: float, bottom: float):
    """Refine a 4H sell order block to the 1-hour (Varis: 4H zone, 1H refinement).

    On the 1-hour, the order block is the LAST up candle before the drop that
    starts at the high. So look at the 4H order-block candle plus the candle
    after it (8 one-hour candles), find the 1H candle that made the highest high
    there, and take the last up candle at or just before it. The zone runs from
    that candle's low to the highest high, so the wick that took liquidity stays
    inside. It must be smaller than the 4H zone, or there's nothing to refine.
    """
    if h1 is None or h1.empty:
        return None
    win = h1[(h1["time"] >= ob_time) &
             (h1["time"] < ob_time + pd.Timedelta(hours=8))].reset_index(drop=True)
    if win.empty:
        return None
    H, L = win["high"].to_numpy(), win["low"].to_numpy()
    O, C = win["open"].to_numpy(), win["close"].to_numpy()
    hh = int(H.argmax())
    ups = [i for i in range(max(0, hh - 3), hh + 1) if C[i] > O[i]]
    if not ups:
        return None
    j = ups[-1]
    r_bottom, r_top = float(L[j]), float(H[j:hh + 1].max())
    if not (r_top > r_bottom and r_top - r_bottom < top - bottom and r_bottom >= bottom - 1e-12):
        return None
    return r_bottom, r_top, win["time"].iloc[j]


def _h1_gap_after(h1, ob_time, hours=12):
    """Did the drop from a refined 1H order block leave a 1H fair value gap?"""
    if h1 is None or h1.empty:
        return False
    win = h1[(h1["time"] >= ob_time) &
             (h1["time"] < ob_time + pd.Timedelta(hours=hours))].reset_index(drop=True)
    return len(win) >= 3 and bool(bearish_fvgs(win, 0, len(win)))


# A small 1H fair value gap near a refined 1H order block can join the POI.
# Higher-timeframe gaps are not merged into the order-block zone.
FVG_MERGE_MAX = 0.5


def _with_small_h1_fvg(h1, ob_time, top, bottom):
    """Merge a nearby small 1H bearish FVG into a refined sell OB, if present."""
    if h1 is None or h1.empty:
        return bottom, False, None
    win = h1[(h1["time"] >= ob_time) &
             (h1["time"] < ob_time + pd.Timedelta(hours=12))].reset_index(drop=True)
    if len(win) < 3:
        return bottom, False, None
    H, L = win["high"].to_numpy(), win["low"].to_numpy()
    ob_height = top - bottom
    nearest_big_gap = None
    for q in range(1, len(win) - 1):
        if L[q - 1] <= H[q + 1]:
            continue
        gap_bottom, gap_top = float(H[q + 1]), float(L[q - 1])
        gap_size = gap_top - gap_bottom
        distance = max(0.0, bottom - gap_top)
        # "Near" means touching/overlapping the OB or no farther away than
        # one OB height. The gap must also be no larger than half the OB.
        near_ob = gap_bottom < bottom and gap_bottom <= top and distance <= ob_height
        if not near_ob:
            continue
        if gap_size <= FVG_MERGE_MAX * ob_height:
            return min(bottom, gap_bottom), True, None
        if nearest_big_gap is None or distance < nearest_big_gap[0]:
            nearest_big_gap = (distance, (gap_bottom, gap_top))
    return bottom, False, nearest_big_gap[1] if nearest_big_gap else None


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


def _bos_origin_index(h4, event, n=2):
    """External swing high that originated the final bearish BOS.

    ``event.swing_idx`` is the swing LOW that got broken. The BOS-origin high
    is the highest confirmed external pivot after that low and before the
    body-close break. The displacement/BOS candle itself is never a swing
    origin. Small pivots remain internal structure and do not replace it.
    """
    if getattr(event, "origin_idx", -1) >= 0:
        return event.origin_idx  # structural read already knows the delivering high
    hi = h4["high"].to_numpy()
    start = max(0, min(event.swing_idx + 1, event.i))
    end = max(start, event.i)  # exclusive: do not count the BOS candle
    highs, _ = external_pivots(h4, n)
    candidates = [k for k in highs if start < k < end and k + n < event.i]
    if candidates:
        return max(candidates, key=lambda k: hi[k])
    # A short history may contain no confirmed external pivot in the leg. A
    # pre-break high is a conservative fallback; it can never be the BOS bar.
    return start + int(hi[start:end].argmax()) if end > start else start


def _frame_hours(tf):
    return int(tf[1:]) if isinstance(tf, str) and tf.startswith("H") else 4


def _frame_extreme_index(source, candle_time, duration_hours, column, highest):
    """Map a selected-structure candle to its H4 constituent candle."""
    times = pd.to_datetime(source["time"], utc=True)
    start = pd.Timestamp(candle_time)
    start = start.tz_localize("UTC") if start.tzinfo is None else start.tz_convert("UTC")
    end = start + pd.Timedelta(hours=duration_hours)
    ids = [i for i, t in enumerate(times) if start <= t < end]
    if ids:
        vals = source[column].to_numpy()
        return max(ids, key=lambda i: vals[i]) if highest else min(ids, key=lambda i: vals[i])
    # Sparse feeds can omit a candle; use the nearest bar at or before the
    # selected timeframe candle, while keeping the timeframe's actual range.
    prior = [i for i, t in enumerate(times) if t <= start]
    return prior[-1] if prior else 0


def _index_at_or_after(df, candle_time):
    times = pd.to_datetime(df["time"], utc=True)
    t = pd.Timestamp(candle_time)
    t = t.tz_localize("UTC") if t.tzinfo is None else t.tz_convert("UTC")
    ids = [i for i, value in enumerate(times) if value >= t]
    return ids[0] if ids else len(df) - 1


def _frame_last_index(source, candle_time, duration_hours):
    times = pd.to_datetime(source["time"], utc=True)
    start = pd.Timestamp(candle_time)
    start = start.tz_localize("UTC") if start.tzinfo is None else start.tz_convert("UTC")
    end = start + pd.Timedelta(hours=duration_hours)
    ids = [i for i, t in enumerate(times) if start <= t < end]
    return ids[-1] if ids else _index_at_or_after(source, start)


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


def _sell_poi(d1, h4, h1, n=2, structure_df=None, structure_tf="H4"):
    structure_df = structure_df if structure_df is not None else h4
    ev = [e for e in bos_events(structure_df, n, external=True) if e.dir == "down"]
    if not ev:
        return None
    e = ev[-1]
    H, L, C = h4["high"].to_numpy(), h4["low"].to_numpy(), h4["close"].to_numpy()
    SH, SL = structure_df["high"].to_numpy(), structure_df["low"].to_numpy()
    # The BOS event stores the broken external swing low. Find the external
    # pullback high which led into the body-close break.
    leg_hi = _bos_origin_index(structure_df, e, n)
    origin_time = structure_df["time"].iloc[leg_hi]
    origin_idx = (leg_hi if structure_tf == "H4" else
                  _frame_extreme_index(h4, origin_time, _frame_hours(structure_tf), "high", True))
    # the last up candle before the drop; look a little further back than
    # before (12 candles) so a slow top still gets its order block
    ob = last_bullish_candle(h4, origin_idx, back=12)
    if float(h4["close"].iloc[ob]) <= float(h4["open"].iloc[ob]):
        return None
    # refine to the next candle if it swept the OB candle and left a gap
    if ob + 2 < len(h4) and H[ob + 1] > H[ob] and L[ob] > H[ob + 2]:
        ob = ob + 1
    # This OB is the last opposing candle at the BOS-origin high. Its wick
    # bounds the H4 zone; if broad, the existing H1 refinement narrows it.
    # The range high is a separate structure level. Never stretch an order
    # block up to that high: that turns the impulse leg into a fake-wide POI.
    top, bottom = float(H[ob]), float(L[ob])
    parent_height = top - bottom
    ob_time = h4["time"].iloc[ob]
    parent_ob_time = ob_time
    parent_height = top - bottom
    bos_source_idx = (e.i if structure_tf == "H4" else
                      _frame_last_index(h4, structure_df["time"].iloc[e.i],
                                        _frame_hours(structure_tf)))
    # Bestie's order block (Dec 20, Volatility 50): when price builds a small
    # pullback (a few candles) at the high before the drop that breaks structure,
    # the order block is that whole pullback: from its highest wick down to where
    # the drop started (the open of the first candle of the drop). One up candle
    # followed straight by the drop keeps the classic one-candle order block.
    d = bos_source_idx
    while d - 1 > origin_idx and float(C[d - 1]) < float(h4["open"].iloc[d - 1]):
        d -= 1
    pull_top = float(H[origin_idx:d].max()) if d > origin_idx else top
    pull_bottom = float(h4["open"].iloc[d])
    ob_body = abs(float(C[ob]) - float(h4["open"].iloc[ob]))
    pullback = d - origin_idx >= 2 and pull_top > pull_bottom and pull_top - pull_bottom >= ob_body
    refined = None if pullback else _refine_with_h1(h1, ob_time, top, bottom)
    merged, big_gap = False, None
    poi_tf = "H4"
    if pullback:
        top, bottom = pull_top, pull_bottom
        parent_height = top - bottom
    elif refined:
        bottom, top, ob_time = refined
        bottom, merged, big_gap = _with_small_h1_fvg(h1, ob_time, top, bottom)
        poi_tf = "H1"

    # --- the 5 order block checks ---
    checks = {}
    checks["broke_structure"] = True  # by construction: its leg made the last bearish BOS
    wick_idx = origin_idx if pullback else ob   # the candle that made the zone's high
    prev = max(wick_idx - 1, 0)
    checks["swept_prev_wick"] = bool(H[wick_idx] > H[prev])
    # the gap can be on the 4-hour, or on the 1-hour when the zone was refined there
    checks["left_fvg"] = bool(bearish_fvgs(h4, ob, bos_source_idx + 1)) or (
        poi_tf == "H1" and _h1_gap_after(h1, ob_time))
    # True trading range (Varis): from the high that caused the most recent
    # break of structure to the low made after that break, before the pullback.
    # Everything outside it is noise. Sells only come from its PREMIUM half
    # (above 50%), buys from its DISCOUNT half. The range high is the
    # invalidation point, the range low the final target.
    rng_hi = float(SH[leg_hi])
    rng_lo = float(SL[e.i:].min())
    eq = (rng_hi + rng_lo) / 2
    mid = (top + bottom) / 2
    checks["in_premium"] = bool(bottom > eq)  # the whole zone sits in premium
    max_zone_height = MAX_ZONE_OF_RANGE * (rng_hi - rng_lo)
    refinement_required = parent_height > max_zone_height
    checks["moderate_size"] = bool(
        top - bottom <= max_zone_height and (not refinement_required or poi_tf == "H1"))
    # liquidity in front: a swing high (or equal highs) below the zone, formed after it
    sh, _ = pivots(h4, 1)
    checks["liquidity_in_front"] = bool([k for k in sh if k > origin_idx + 1 and H[k] < bottom])

    # zone health
    a = atr(h4)
    start_live = d if pullback else ob + 1
    dead = bool((C[start_live:] > top).any())
    far = [i for i in range(ob + 1, len(h4)) if H[i] < bottom - a]
    tapped_before = bool(far) and bool((H[ob + 1:far[-1] + 1] >= bottom).any())
    draw = rng_lo  # the post-BOS low is the draw on liquidity
    return {
        "top": top, "bottom": bottom, "ob_time": str(ob_time),
        "parent_ob_time": str(parent_ob_time), "poi_tf": poi_tf,
        "bos_level": e.level, "bos_time": str(structure_df["time"].iloc[e.i]),
        "origin_time": str(origin_time), "structure_tf": structure_tf,
        "draw": draw, "checks": checks,
        "range_high": rng_hi, "range_low": rng_lo, "range_eq": eq,
        # zone in the top quarter of the range = the "best possible price"
        "extreme": bool(mid >= rng_lo + 0.75 * (rng_hi - rng_lo)),
        "refinement_required": refinement_required, "parent_height": parent_height,
        "origin_level": rng_hi,
        "valid": all(checks.values()), "dead": dead,
        "tapped_before": tapped_before, "atr_h4": a, "fvg_merged": merged,
        "watch_fvg": big_gap, "swept_liquidity": _swept_liquidity(h4, origin_idx, max(origin_idx - 40, 0)),
    }


def find_poi(direction, d1, h4, h1=None, n=2, *, structure_df=None, structure_tf="H4"):
    if direction == "sell":
        return _sell_poi(d1, h4, h1, n, structure_df, structure_tf)
    p = _sell_poi(mirror(d1), mirror(h4), mirror(h1) if h1 is not None else None,
                  n, mirror(structure_df) if structure_df is not None else None, structure_tf)
    return _flip(p) if p else None


def _flip(p):
    """Turn a zone read on the upside-down chart back into a buy zone."""
    p["top"], p["bottom"] = -p["bottom"], -p["top"]
    p["bos_level"], p["draw"] = -p["bos_level"], -p["draw"]
    p["range_high"], p["range_low"] = -p["range_low"], -p["range_high"]
    p["range_eq"] = -p["range_eq"]
    p["origin_level"] = p["range_low"]
    if p.get("watch_fvg"):
        b, t = p["watch_fvg"]
        p["watch_fvg"] = (-t, -b)
    return p


def _overlap(a, b):
    inter = min(a["top"], b["top"]) - max(a["bottom"], b["bottom"])
    return inter > 0.5 * min(a["top"] - a["bottom"], b["top"] - b["bottom"])


def _sell_zones(d1, h4, h1, n=2, structure_df=None, structure_tf="H4"):
    """Every POI inside the last bearish break-of-structure leg, nearest to price first.

    Varis (How To Choose The Right POI): you can't predict which POI price will
    use - order block, fair value gap or another block. Watch each one for the
    15-minute confirmation; if price runs straight through a zone, it's done and
    the next zone up is the one to watch."""
    structure_df = structure_df if structure_df is not None else h4
    main = _sell_poi(d1, h4, h1, n, structure_df, structure_tf)
    if not main:
        return []
    main["kind"] = "order block (extreme)"
    zones = [main]
    ev = [e for e in bos_events(structure_df, n, external=True) if e.dir == "down"]
    e = ev[-1]
    H, L, C = h4["high"].to_numpy(), h4["low"].to_numpy(), h4["close"].to_numpy()
    SH, SL = structure_df["high"].to_numpy(), structure_df["low"].to_numpy()
    leg_hi = _bos_origin_index(structure_df, e, n)
    leg_lo = e.i + int(SL[e.i:].argmin())
    origin_time = structure_df["time"].iloc[leg_hi]
    low_time = structure_df["time"].iloc[leg_lo]
    source_start = (leg_hi if structure_tf == "H4" else
                    _frame_extreme_index(h4, origin_time, _frame_hours(structure_tf), "high", True))
    source_end = (leg_lo if structure_tf == "H4" else
                  _frame_extreme_index(h4, low_time, _frame_hours(structure_tf), "low", False))
    a = main["atr_h4"]
    sh, _ = pivots(h4, 1)
    cands = []
    impulsive = _impulsive(h4, source_start, source_end)
    if impulsive:
        # no structure on the way down: price tends to come back to a fair value
        # gap and carry on, so the gaps come first here (your trading book)
        for q, g_bot, g_top in bearish_fvgs(h4, source_start + 1, max(source_end - 1, source_start + 1)):
            cands.append(dict(start=q + 1, top=g_top, bottom=g_bot,
                              kind="fair value gap (impulsive move)", gap=True))
    # other order blocks: the last up candle before each lower high inside the leg,
    # only if the drop from it broke structure (closed below the low before it)
    for k in [k for k in sh if source_start < k < source_end]:
        ob = last_bullish_candle(h4, k, back=12)
        if ob <= source_start or float(h4["close"].iloc[ob]) <= float(h4["open"].iloc[ob]):
            continue
        prior_low = float(L[source_start + 1:k].min()) if k > source_start + 1 else float(L[source_start])
        if not (C[k + 1:leg_lo + 1] < prior_low).any():
            continue  # its drop never broke structure: not an order block
        top, bottom = float(H[ob]), float(L[ob])
        parent_height = top - bottom
        ob_time = h4["time"].iloc[ob]
        refined = _refine_with_h1(h1, ob_time, top, bottom)
        merged, big_gap = False, None
        poi_tf = "H4"
        if refined:
            bottom, top, ob_time = refined
            bottom, merged, big_gap = _with_small_h1_fvg(h1, ob_time, top, bottom)
            poi_tf = "H1"
        has_gap = bool(bearish_fvgs(h4, ob, min(ob + 4, len(h4) - 2))) or (
            poi_tf == "H1" and _h1_gap_after(h1, ob_time))
        cands.append(dict(start=ob, top=top, bottom=bottom, kind="order block", gap=has_gap,
                          ob_time=ob_time, poi_tf=poi_tf, merged=merged, watch_fvg=big_gap,
                          swept=_swept_liquidity(h4, k, leg_hi)))
    # supply zones: a second kind of POI, used only when no order block works
    for start, top, bottom in _supply_zones(h4, max(leg_hi - 3, 0), leg_lo, a):
        cands.append(dict(start=start, top=top, bottom=bottom, kind="supply zone", gap=True))
    for cd in cands:
        start, top, bottom, kind, gap = cd["start"], cd["top"], cd["bottom"], cd["kind"], cd["gap"]
        if top <= bottom:
            continue
        parent_height = float(cd.get("parent_height", top - bottom))
        poi_tf = cd.get("poi_tf", "H4")
        max_zone_height = MAX_ZONE_OF_RANGE * (main["range_high"] - main["range_low"])
        checks = {
            "broke_structure": True,  # its H4 displacement broke the prior leg low
            "left_fvg": gap,
            "in_premium": bool(bottom > main["range_eq"]),
            "moderate_size": bool(top - bottom <= max_zone_height and
                                   (parent_height <= max_zone_height or poi_tf == "H1")),
            "liquidity_in_front": bool([j for j in sh if j > start and H[j] < bottom]),
        }
        z = {**{k: main[k] for k in ("bos_level", "draw", "range_high", "range_low",
                                      "range_eq", "atr_h4")},
             "top": top, "bottom": bottom, "ob_time": str(cd.get("ob_time", h4["time"].iloc[start])),
             "poi_tf": cd.get("poi_tf", "H4"),
             "checks": checks, "valid": all(checks.values()),
             "dead": bool((C[start + 1:] > top).any()), "tapped_before": False,
             "extreme": False, "kind": kind, "secondary": kind == "supply zone",
             # Bestie (Dec 20): "OB is main". A fair value gap is a note to watch,
             # never the POI, and never gives levels.
             "note_only": bool(kind.startswith("fair value gap")),
             "fvg_merged": bool(cd.get("merged", False)),
             "watch_fvg": cd.get("watch_fvg"), "swept_liquidity": bool(cd.get("swept"))}
        if not any(_overlap(z, o) for o in zones):
            zones.append(z)
    zones.sort(key=lambda z: z["bottom"])  # lowest first = nearest for a sell pullback
    return zones


def find_pois(direction, d1, h4, h1=None, n=2, *, structure_df=None, structure_tf="H4"):
    """All the zones, nearest to price first, each with its own checks."""
    if direction == "sell":
        return _sell_zones(d1, h4, h1, n, structure_df, structure_tf)
    zones = [_flip(p) for p in _sell_zones(mirror(d1), mirror(h4),
                                           mirror(h1) if h1 is not None else None, n,
                                           mirror(structure_df) if structure_df is not None else None,
                                           structure_tf)]
    for z in zones:
        if z.get("kind") == "supply zone":
            z["kind"] = "demand zone"
    return zones


def pick_zone(zones):
    """The zone to watch now: the nearest valid ORDER BLOCK price hasn't broken.
    Supply/demand zones only when no order block works. A fair value gap is
    never the zone: the nearest live one is shown as a gap to watch.
    Returns (zone, broken_count, next_zone)."""
    gaps = [z for z in zones if z.get("note_only")]
    blocks = [z for z in zones if not z.get("note_only")]
    primary = [z for z in blocks if z["valid"] and not z.get("secondary")]
    z, broken, nxt = _first_alive(primary)
    if not z:
        # no order block to watch: fall back to supply/demand zones
        z, broken2, nxt = _first_alive([z for z in blocks if z["valid"] and z.get("secondary")])
        broken += broken2
    if z and not z.get("watch_fvg"):
        # the nearest live gap between price and the zone: watch it for a reaction only
        live = [g for g in gaps if not g["dead"] and not _overlap(g, z)]
        eq = z.get("range_eq")
        sell = eq is None or (z["top"] + z["bottom"]) / 2 >= eq   # sells sit in premium, buys in discount
        near = [g for g in live if (g["top"] <= z["top"] if sell else g["bottom"] >= z["bottom"])]
        if near:
            g = max(near, key=lambda g: g["top"]) if sell else min(near, key=lambda g: g["bottom"])
            z["watch_fvg"] = (g["bottom"], g["top"])
    return z, broken, nxt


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

