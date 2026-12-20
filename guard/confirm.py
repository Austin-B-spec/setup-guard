"""Steps 4-9 on the 15-minute chart.

4 mitigation        price returns into the POI
5 liquidity sweep   default: take a fresh 15m high formed at or after first
                    mitigation and close back below it
5 alternate        if price takes the swing that caused the last BOS and closes
                    back inside the OB, use that sweep and skip validation
6 sweep validated   default route only: price takes out the low that fed the sweep
7 failure to swing  pullback makes a lower high (fails to beat the sweep extreme)
8 CISD              a body closes below the low the failed swing started from
9 entry block       the FVG (or order block) left by the CISD leg

Written for sells; buys are run on a mirrored chart.
"""
import pandas as pd

from .structure import bearish_fvgs, last_bullish_candle, mirror, pivots

STEP_NAMES = {
    3: "Approaching POI",
    4: "In POI - waiting for 15m liquidity sweep",
    5: "First-mitigation sweep done - waiting for validation",
    6: "Sweep confirmed - waiting for failure to swing",
    7: "Failure to swing - waiting for change in state of delivery",
    8: "CISD done - waiting for the new 15m POI",
    9: "New 15m POI formed - waiting for price to come back into it",
    10: "READY - price is back in the 15m POI",
}


def _t(df, i):
    return str(df["time"].iloc[i]) if i is not None and 0 <= i < len(df) else None


def _sell_confirm(m: pd.DataFrame, zone_top: float, zone_bottom: float, atr_h4: float,
                  n: int = 2, lookback: int = 96, bos_origin: float = None) -> dict:
    H, L, C = m["high"].to_numpy(), m["low"].to_numpy(), m["close"].to_numpy()
    N = len(m)
    out = {"step": 0, "notes": []}
    if N < 3:
        out["notes"].append("not enough 15m candles")
        return out

    # Step 4: find the start of the current visit to the zone
    far_level = zone_bottom - atr_h4
    far = [i for i in range(N) if H[i] < far_level]
    first = far[-1] + 1 if far else 0
    touches = [i for i in range(first, N) if H[i] >= zone_bottom]
    if not touches:
        dist = zone_bottom - C[-1]
        out.update(step=3 if dist <= atr_h4 else 2, distance=float(dist))
        return out
    t0 = touches[0]
    out.update(step=4, t0=_t(m, t0))

    highs, _ = pivots(m, n)
    tol = (zone_top - zone_bottom) * 0.25
    start = t0
    bos_origin_consumed = False
    for _round in range(20):  # each round = one attempt at steps 5-9
        # Alternate route: the BOS-origin swing must be taken after mitigation
        # and the same 15m candle must close back inside this POI.
        origin_sweep = None
        if bos_origin is not None and not bos_origin_consumed:
            for j in range(start, N):
                if H[j] > bos_origin and zone_bottom <= C[j] <= zone_top:
                    origin_sweep = j
                    break

        if origin_sweep is not None:
            j = origin_sweep
            P = float(H[j])
            v = j  # the BOS-origin sweep replaces validation; proceed to FTS
            bos_origin_consumed = True
            out.update(step=6, sweep_path="bos_origin", sweep_time=_t(m, j),
                       swept_level=float(bos_origin), bos_origin_level=float(bos_origin),
                       protected=P)
        else:
            # Default: first-mitigation liquidity. Only count a fresh swing
            # formed at or after price first entered the zone.
            sweep = None
            for j in range(start, N):
                if H[j] < zone_bottom - tol:
                    continue
                for k in reversed(highs):
                    if k + n >= j:
                        continue
                    if k < t0 - n:
                        break  # formed before price reached the zone
                    if k + 1 < j and H[k + 1:j].max() > H[k]:
                        continue  # that high was already taken
                    if H[j] > H[k] and C[j] < H[k]:
                        sweep = (j, k)
                        break
                if sweep:
                    break
            if not sweep:
                return out
            j, k = sweep
            V = float(L[k + 1:j + 1].min())  # the low price rallied from into the sweep
            P = float(H[j])
            out.update(step=5, sweep_path="first_mitigation", sweep_time=_t(m, j),
                       swept_level=float(H[k]), protected=P, validation_level=V)

            # Default route only: take out the low that fed the sweep.
            v = None
            for x in range(j + 1, N):
                if H[x] > P:
                    P = float(H[x])
                if L[x] < V:
                    v = x
                    break
            out["protected"] = P
            if v is None:
                return out
            out.update(step=6, validated_time=_t(m, v))

        # ---- Step 7 + 8: failure to swing, then CISD
        restart = None
        for x in range(v + 1, N):
            if H[x] > P:
                restart = x
                break
        cands = [y for y in highs if v < y and y + n < N and H[y] < P
                 and (restart is None or y < restart)]
        done = False
        for y in cands:
            L2 = float(L[v:y].min()) if y > v else float(L[v])
            out.update(step=7, failed_swing=float(H[y]), failed_swing_time=_t(m, y),
                       cisd_level=L2)
            z = None
            for x in range(y + 1, N):
                if H[x] > H[y]:
                    break  # pullback went higher - try the next swing
                if C[x] < L2:
                    z = x
                    break
            if z is None:
                continue
            out.update(step=8, cisd_time=_t(m, z))
            # ---- Step 9: entry block from the CISD leg
            fvgs = bearish_fvgs(m, y, z)
            if fvgs:
                q, b, t = min(fvgs, key=lambda g: g[1])  # nearest gap above price
                block = {"type": "FVG", "bottom": b, "top": t, "time": _t(m, q)}
                formed = q + 1
            else:
                ob = last_bullish_candle(m, y, back=4)
                if float(m["close"].iloc[ob]) <= float(m["open"].iloc[ob]):
                    out.update(step=8)
                    out["notes"].append("CISD is confirmed, but no valid opposing candle or FVG formed an entry block")
                    return out
                block = {"type": "order block", "bottom": float(L[ob]),
                         "top": float(H[ob]), "time": _t(m, ob)}
                formed = z
            out.update(step=9, entry_block=block, entry=(block["bottom"] + block["top"]) / 2)
            after = range(max(z, formed) + 1, N)
            if any(C[x] > H[y] for x in after):
                out["notes"].append("body closed above the failed swing after CISD - setup invalid")
                restart = next(x for x in after if C[x] > H[y])
                break
            if any(H[x] >= block["bottom"] for x in after):
                out["step"] = 10
            done = True
            break
        if done:
            return out
        if restart is None:
            return out
        out["notes"].append(f"setup reset at {_t(m, restart)} - looking for a new sweep")
        notes = out["notes"]
        out = {"step": 4, "t0": _t(m, t0), "notes": notes,
               "sweep_path": "bos_origin" if bos_origin_consumed else "first_mitigation"}
        start = restart
    return out


def confirm(direction: str, m15: pd.DataFrame, poi: dict, n: int = 2,
            allow_bos_origin: bool = True) -> dict:
    """allow_bos_origin=False keeps only your own sequence: first mitigation,
    sweep of that first mitigation, failure to swing, CISD, new 15m POI."""
    if direction == "sell":
        return _sell_confirm(m15, poi["top"], poi["bottom"], poi["atr_h4"], n,
                             bos_origin=poi.get("range_high") if allow_bos_origin else None)
    origin = (-poi["range_low"] if poi.get("range_low") is not None and allow_bos_origin
              else None)
    r = _sell_confirm(mirror(m15), -poi["bottom"], -poi["top"], poi["atr_h4"], n,
                      bos_origin=origin)
    for key in ("swept_level", "protected", "validation_level", "failed_swing",
                "cisd_level", "entry", "distance", "bos_origin_level"):
        if key in r and key != "distance":
            r[key] = -r[key]
    if "entry_block" in r:
        b = r["entry_block"]
        b["bottom"], b["top"] = -b["top"], -b["bottom"]
    return r


def _sell_accumulation(h: pd.DataFrame, zone_top: float, zone_bottom: float, atr_h4: float,
                       min_len: int = 6, max_len: int = 30, lookback: int = 72) -> dict:
    """Varis's second confirmation entry, "accumulation and distribution", on
    the 1-hour: inside the POI price goes sideways (equal highs, equal lows),
    building orders, then a body closes below the whole range. Entry = the
    nearest order block inside the range, stop above the range, target the
    internal range liquidity / draw on liquidity."""
    H, L, C, O = (h[c].to_numpy() for c in ("high", "low", "close", "open"))
    N = len(h)
    out = {"step": 0, "notes": [], "type": "accumulation"}
    if N < min_len + 2:
        return out
    lo_i = max(0, N - lookback)
    best = None
    for e in range(N - 1, lo_i + min_len - 1, -1):      # e = breakout candle
        for ln in range(min_len, max_len + 1):
            s = e - ln
            if s < lo_i:
                break
            top, bot = float(H[s:e].max()), float(L[s:e].min())
            rng = top - bot
            if rng <= 0 or rng > atr_h4 * 1.2:
                continue
            if top < zone_bottom or bot > zone_top:      # range must sit in the POI
                continue
            if not (C[e] < bot and all(C[x] >= bot for x in range(s, e))):
                continue
            tol = rng * 0.15
            eq_hi = [i for i in range(s, e) if H[i] >= top - tol]
            eq_lo = [i for i in range(s, e) if L[i] <= bot + tol]
            if eq_hi[-1] - eq_hi[0] < 2 or eq_lo[-1] - eq_lo[0] < 2:
                continue                                 # needs two separate touches each side
            best = (s, e, top, bot)
        if best:
            break
    if not best:
        return out
    s, e, top, bot = best
    ups = [i for i in range(s, e) if C[i] > O[i]]
    ob = ups[-1] if ups else e - 1
    block = {"type": "order block", "bottom": float(L[ob]), "top": float(H[ob]),
             "time": _t(h, ob)}
    out.update(step=9, t0=_t(h, s), accumulation_high=top, accumulation_low=bot,
               breakout_time=_t(h, e), protected=top, failed_swing=top,
               cisd_level=bot, cisd_time=_t(h, e), entry_block=block,
               entry=(block["bottom"] + block["top"]) / 2)
    out["notes"].append("accumulation in the zone, then a break below it (accumulation and distribution entry)")
    after = range(e + 1, N)
    if any(C[x] > top for x in after):
        out["notes"].append("body closed back above the accumulation - setup invalid")
        out["step"] = 4
        return out
    if any(H[x] >= block["bottom"] for x in after):
        out["step"] = 10
    return out


def accumulation(direction: str, h1: pd.DataFrame, poi: dict) -> dict:
    if direction == "sell":
        return _sell_accumulation(h1, poi["top"], poi["bottom"], poi["atr_h4"])
    r = _sell_accumulation(mirror(h1), -poi["bottom"], -poi["top"], poi["atr_h4"])
    for key in ("accumulation_high", "accumulation_low", "protected", "failed_swing",
                "cisd_level", "entry"):
        if key in r:
            r[key] = -r[key]
    if "accumulation_high" in r:
        r["accumulation_high"], r["accumulation_low"] = r["accumulation_low"], r["accumulation_high"]
    if "entry_block" in r:
        b = r["entry_block"]
        b["bottom"], b["top"] = -b["top"], -b["bottom"]
    return r
