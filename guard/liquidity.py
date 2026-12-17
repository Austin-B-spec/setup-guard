"""Qualitative liquidity mapping and POI-sweep assessment.

No numerical likelihoods are produced. The labels are deterministic summaries
of observable Daily context, selected higher-timeframe structure, internal
liquidity, recent delivery and opposing displacement. They are not backtested
probabilities.
"""
import pandas as pd

from .structure import atr, bos_events, pivots


def _iso(value):
    return pd.Timestamp(value).isoformat() if value is not None else None


def _clustered_pools(df, tf, scope, side, tol):
    high_side = side == "BSL"
    vals = df["high" if high_side else "low"].to_numpy()
    ix = sorted(pivots(df, 2)[0 if high_side else 1], key=lambda i: vals[i])
    groups = []
    for i in ix:
        level = float(vals[i])
        if groups and level - groups[-1]["min"] <= tol:
            g = groups[-1]
            g["items"].append(i)
            g["min"], g["max"] = min(g["min"], level), max(g["max"], level)
        else:
            groups.append({"min": level, "max": level, "items": [i]})
    out = []
    for g in groups:
        if len(g["items"]) < 2:
            continue
        ids = g["items"]
        out.append({"level": sum(float(vals[i]) for i in ids) / len(ids),
                    "kind": "equal highs" if high_side else "equal lows",
                    "pool_side": side, "timeframe": tf, "scope": scope,
                    "formed": _iso(df["time"].iloc[ids[-1]]), "touches": len(ids)})
    return out


def _swing_pools(df, tf, scope, count=2):
    highs, lows = pivots(df, 2)
    out = []
    for ix, side, col, kind in ((highs[-count:], "BSL", "high", "swing high"),
                                (lows[-count:], "SSL", "low", "swing low")):
        for i in ix:
            out.append({"level": float(df[col].iloc[i]), "kind": kind,
                        "pool_side": side, "timeframe": tf, "scope": scope,
                        "formed": _iso(df["time"].iloc[i])})
    return out


def _swept(pool, h1, price):
    level = pool["level"]
    formed = pd.Timestamp(pool["formed"]) if pool.get("formed") else None
    after = h1[h1["time"] > formed] if formed is not None else h1.iloc[0:0]
    if after.empty:
        # If the pool predates available H1 data, do not claim it was untouched.
        if formed is not None and len(h1) and formed < h1["time"].iloc[0]:
            return None
        return price > level if pool["pool_side"] == "BSL" else price < level
    return bool((after["high"] > level).any() if pool["pool_side"] == "BSL"
                else (after["low"] < level).any())


def _nearest_invalidation(h4, price, travel):
    highs, lows = pivots(h4, 2)
    if travel == "up":
        levels = [float(h4["low"].iloc[i]) for i in lows if h4["low"].iloc[i] < price]
        return max(levels) if levels else None
    levels = [float(h4["high"].iloc[i]) for i in highs if h4["high"].iloc[i] > price]
    return min(levels) if levels else None


def _swing_sequence(h4):
    highs, lows = pivots(h4, 2)
    hs = [float(h4["high"].iloc[i]) for i in highs[-2:]]
    ls = [float(h4["low"].iloc[i]) for i in lows[-2:]]
    if len(hs) < 2 or len(ls) < 2:
        return "unclear"
    if hs[-1] > hs[-2] and ls[-1] > ls[-2]:
        return "higher highs and higher lows"
    if hs[-1] < hs[-2] and ls[-1] < ls[-2]:
        return "lower highs and lower lows"
    return "mixed swings"


def _delivery(h4):
    if h4.empty:
        return {"direction": None, "strength": "unclear"}
    row = h4.iloc[-1]
    body = float(row["close"] - row["open"])
    average_range = atr(h4, 14)
    direction = "up" if body > 0 else "down" if body < 0 else None
    ratio = abs(body) / average_range if average_range else None
    return {"direction": direction,
            "strength": "strong displacement" if ratio is not None and ratio >= 1.5
                       else "ordinary" if ratio is not None else "unclear",
            "body_to_atr": round(ratio, 2) if ratio is not None else None}


def _target_behavior(h4, pool, atr_h4):
    if not atr_h4:
        return {"consolidation_near_target": False, "rejection_count": 0}
    recent = h4.tail(6)
    tight = float(recent["high"].max() - recent["low"].min()) <= 2 * atr_h4
    level, side = pool["level"], pool["pool_side"]
    near = abs(level - float(recent["close"].iloc[-1])) <= 3 * atr_h4
    tol = 0.1 * atr_h4
    if side == "BSL":
        rejects = ((recent["high"] >= level - tol) & (recent["high"] <= level) &
                   (recent["close"] < level - tol))
    else:
        rejects = ((recent["low"] <= level + tol) & (recent["low"] >= level) &
                   (recent["close"] > level + tol))
    return {"consolidation_near_target": bool(tight and near),
            "rejection_count": int(rejects.sum())}


def _m15_reaction(m15, pool):
    """Describe a sweep as observed; a wick alone never confirms reversal."""
    level, side = pool["level"], pool["pool_side"]
    events = bos_events(m15, 2)
    last_bos = events[-1].dir if events else None
    atr15 = atr(m15, 14) if len(m15) >= 2 else 0
    recent = m15.tail(8)
    body = (recent["close"] - recent["open"]).to_numpy()
    opposing = "down" if side == "BSL" else "up"
    displaced = bool(len(body) and any(abs(x) >= 1.5 * atr15 and
                                        ((x < 0 and opposing == "down") or
                                         (x > 0 and opposing == "up")) for x in body))
    close_back = bool(m15["close"].iloc[-1] < level if side == "BSL"
                      else m15["close"].iloc[-1] > level)
    if close_back and displaced and last_bos == opposing:
        return "swept; rejection, displacement and opposing MSS observed"
    if close_back:
        return "swept and closed back inside; reversal not confirmed"
    continuation = "up" if side == "BSL" else "down"
    if last_bos == continuation and ((side == "BSL" and m15["close"].iloc[-1] > level) or
                                    (side == "SSL" and m15["close"].iloc[-1] < level)):
        return "swept; price remains beyond the pool with continuation structure"
    return "swept; direction after the sweep is not confirmed"


def _poi_sweep(m15, poi, direction, price, h1, trend):
    if poi.get("range_high") is None or poi.get("range_low") is None:
        return {"state": "unavailable", "likelihood": "Low",
                "note": "The POI has no automatic BOS range to assess."}
    bottom, top = float(poi["bottom"]), float(poi["top"])
    origin = float(poi["range_high"] if direction == "sell" else poi["range_low"])
    origin_side = "BSL" if direction == "sell" else "SSL"
    # Only candles after the originating OB formed can count as its mitigation.
    # Earlier visits to the same price are unrelated to this POI.
    ob_time = pd.Timestamp(poi["ob_time"]) if poi.get("ob_time") else None
    observed_bars = m15[m15["time"] >= ob_time].reset_index(drop=True) if ob_time is not None else m15.reset_index(drop=True)
    hi, lo, close = (observed_bars[k].to_numpy() for k in ("high", "low", "close"))
    touch = [i for i in range(len(observed_bars)) if hi[i] >= bottom and lo[i] <= top]
    swept = None
    crossed = False
    if touch:
        first = touch[0]
        for i in range(first, len(observed_bars)):
            beyond = hi[i] > origin if direction == "sell" else lo[i] < origin
            crossed = crossed or beyond
            inside = bottom <= close[i] <= top
            if beyond and inside:
                swept = i
                break
    if swept is not None:
        state = "swept_origin_and_closed_back_inside_ob"
        observed = {"time": _iso(observed_bars["time"].iloc[swept]), "origin_level": origin,
                    "pool_side": origin_side, "close": float(close[swept])}
        reaction = _m15_reaction(observed_bars, {"level": origin, "pool_side": origin_side})
    elif crossed:
        state = "origin_taken_without_close_back_inside_ob"
        observed = None
        reaction = "origin level traded through; no close-back confirmation"
    elif touch:
        state = ("in_ob_waiting_for_origin_sweep" if bottom <= price <= top
                 else "visited_ob_without_origin_sweep")
        observed = None
        reaction = None
    elif bottom <= price <= top:
        state = "price_inside_ob_candle_unconfirmed"
        observed = None
        reaction = None
    elif (price < bottom if direction == "sell" else price > top):
        state = "not_reached"
        observed = None
        reaction = None
    else:
        state = "price_at_or_through_ob"
        observed = None
        reaction = None

    # Assess the potential visit/sweep from current approach, POI freshness and
    # higher-timeframe context. No number is presented as a statistical chance.
    toward = "up" if direction == "sell" else "down"
    recent_h1 = h1.tail(4)
    moving_toward = bool(len(recent_h1) >= 2 and
                         (recent_h1["close"].iloc[-1] > recent_h1["close"].iloc[0]
                          if toward == "up" else
                          recent_h1["close"].iloc[-1] < recent_h1["close"].iloc[0]))
    bias = {"buy": "up", "sell": "down"}.get(direction)
    context_supports = (trend.get("daily_direction") == bias and
                        trend.get("structure") == bias)
    fresh = not poi.get("dead") and not poi.get("tapped_before")
    reasons = []
    if moving_toward:
        reasons.append("recent 1H delivery is moving toward the POI")
    if context_supports:
        reasons.append("Daily context and higher-timeframe structure support the POI direction")
    if fresh:
        reasons.append("the POI is still intact and has not been used")
    if state in ("swept_origin_and_closed_back_inside_ob", "origin_taken_without_close_back_inside_ob"):
        # A sweep already observed is no longer a forecastable target. Mark it
        # consumed; reversal confirmation is reported separately below.
        likelihood = "Invalidated"
    elif moving_toward and context_supports and fresh:
        likelihood = "High"
    elif moving_toward or context_supports:
        likelihood = "Moderate"
    else:
        likelihood = "Low"
    if state == "swept_origin_and_closed_back_inside_ob":
        required = ("BOS-origin sweep observed after POI mitigation. Next wait for failure-to-swing, "
                    "then CISD and a valid entry block; the sweep alone is not a reversal or entry.")
    else:
        required = ("After POI mitigation, use first-mitigation liquidity by default. If price takes "
                    "the BOS-origin swing and closes back inside the OB, skip sweep validation and "
                    "wait for failure-to-swing, then CISD and a valid entry block.")
    return {"state": state, "likelihood": likelihood, "origin_level": origin,
            "pool_side": origin_side, "evidence": reasons,
            "required_confirmation": required,
            "observed": observed, "post_sweep_read": reaction}


def analyze(d1, h4, h1, m15, trend, poi=None, current_price=None):
    """Map unconsumed liquidity and assess the next target without percentages."""
    if any(df is None or df.empty for df in (d1, h4, h1, m15)):
        return {"directional_read": "unclear", "next_target": None, "targets": [],
                "poi_sweep": None, "required_confirmation":
                "Wait for clear structure, then require a sweep, rejection, displacement, MSS and retracement."}
    price = float(current_price if current_price is not None else m15["close"].iloc[-1])
    pools = []
    for df, tf, scope in ((d1, "D1", "external"), (h4, trend.get("structure_tf") or "H4", "internal")):
        tolerance = max(atr(df, 14) * 0.1, 1e-9)
        pools.extend(_clustered_pools(df, tf, scope, "BSL", tolerance))
        pools.extend(_clustered_pools(df, tf, scope, "SSL", tolerance))
        pools.extend(_swing_pools(df, tf, scope, count=2))
    # The latest fully closed Daily candle is the previous completed day here.
    prev_day = d1.iloc[-1]
    for side, col, kind in (("BSL", "high", "previous day high"),
                             ("SSL", "low", "previous day low")):
        pools.append({"level": float(prev_day[col]), "kind": kind, "pool_side": side,
                      "timeframe": "D1", "scope": "external", "formed": _iso(prev_day["time"])})

    latest_bos = bos_events(h4, 2, external=True)
    htf_direction = trend.get("structure")
    daily_direction = trend.get("daily_direction")
    recent_h4 = h4.tail(4)
    delivery = None
    if len(recent_h4) >= 2:
        delta = float(recent_h4["close"].iloc[-1] - recent_h4["close"].iloc[0])
        delivery = "up" if delta > 0 else "down" if delta < 0 else None
    delivery_detail = _delivery(h4)
    swing_sequence = _swing_sequence(h4)
    atr_h4 = atr(h4, 14)
    m15_events = bos_events(m15, 2)

    for pool in pools:
        pool["level"] = round(float(pool["level"]), 8)
        travel = "up" if pool["level"] > price else "down"
        pool["distance"] = round(abs(pool["level"] - price), 8)
        swept = _swept(pool, h1, price)
        pool["swept"] = swept
        pool["status"] = "swept" if swept else "unconsumed" if swept is False else "unknown"

    for pool in pools:
        travel = "up" if pool["level"] > price else "down"
        swept = pool["swept"]
        daily_support = daily_direction == travel
        structure_support = htf_direction == travel
        delivery_support = delivery == travel
        recent_body = float(h4["close"].iloc[-1] - h4["open"].iloc[-1])
        avg_range = atr(h4, 14)
        opposing_displacement = bool(avg_range > 0 and abs(recent_body) >= 1.5 * avg_range and
                                     ((recent_body < 0 and travel == "up") or
                                      (recent_body > 0 and travel == "down")))
        opposing = bool((latest_bos and latest_bos[-1].dir != travel) or opposing_displacement)
        invalidation = _nearest_invalidation(h4, price, travel)
        nearer_internal = any(other is not pool and other["scope"] == "internal" and
                              other["swept"] is False and
                              ("up" if other["level"] > price else "down") == travel and
                              other["distance"] < pool["distance"] for other in pools)
        if swept:
            likelihood = "Invalidated"
            reaction = _m15_reaction(m15, pool)
        elif daily_support and structure_support and delivery_support and not opposing and invalidation is not None:
            likelihood = "High" if not nearer_internal else "Moderate"
            reaction = None
        elif (daily_support and structure_support) or (structure_support and delivery_support):
            likelihood = "Moderate"
            reaction = None
        else:
            likelihood = "Low"
            reaction = None
        pool["likelihood"] = likelihood
        pool["evidence"] = {
            "daily_context_supports": bool(daily_support),
            "structure_supports": bool(structure_support),
            "recent_delivery_supports": bool(delivery_support),
            "opposing_structure_or_displacement": opposing,
            "internal_pool_before_this_target": bool(nearer_internal),
            "clear_invalidation_level": invalidation is not None,
        }
        pool["behavior"] = _target_behavior(h4, pool, atr_h4)
        pool["invalidation_level"] = invalidation
        if reaction:
            pool["post_sweep_read"] = reaction

    directional_read = "mixed/unclear"
    if daily_direction and htf_direction and daily_direction == htf_direction:
        directional_read = daily_direction
    elif htf_direction:
        directional_read = f"mixed; structure {htf_direction}, Daily {daily_direction or 'unclear'}"

    available = [p for p in pools if p["swept"] is False and
                 p["likelihood"] in ("High", "Moderate")]
    aligned = [p for p in available if ("up" if p["level"] > price else "down") == htf_direction]
    next_target = min(aligned, key=lambda p: p["distance"]) if aligned else None
    pools.sort(key=lambda p: (p["swept"] is True, p["distance"]))
    result = {
        "directional_read": directional_read,
        "next_target": next_target,
        "targets": pools[:12],
        "recent_delivery": delivery,
        "price_delivery": delivery_detail,
        "swing_sequence": swing_sequence,
        "last_m15_structure": m15_events[-1].dir if m15_events else None,
        "required_confirmation": "A sweep is only an observed liquidity event. For reversal confirmation, require a close back through the pool, opposing displacement, a 15M MSS and retracement into a valid entry zone.",
    }
    if poi:
        poi_direction = poi.get("direction") or trend.get("direction")
        result["poi_sweep"] = _poi_sweep(m15, poi, poi_direction, price, h1, trend)
    else:
        result["poi_sweep"] = None
    return result

