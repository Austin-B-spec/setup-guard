"""Trade plan for a READY setup: stop, targets, risk-to-reward, lot size."""
import math

from .structure import pivots

# Room past the invalidation point, in 4-hour ATRs (Varis: let the stop breathe).
STOP_ROOM = 0.1


def _targets(direction, h4, entry, t2):
    """T1 = internal range liquidity (nearest 4H swing between entry and the draw).
    TP = Varis's take profit: the LAST range level in front of the draw on
    liquidity (he exits just before the draw itself). No level in between -> the draw."""
    if t2 is None:
        return None, None
    hs, ls = pivots(h4, 1)
    pts = [float(h4["low"].iloc[k]) for k in ls] if direction == "sell" else \
          [float(h4["high"].iloc[k]) for k in hs]
    inside = [p for p in pts if (t2 < p < entry if direction == "sell" else entry < p < t2)]
    if not inside:
        return (entry + t2) / 2, t2
    if direction == "sell":
        return max(inside), min(inside)
    return min(inside), max(inside)


def planned_levels(direction, poi, h4, spread=0.0):
    """Before the 15-min entry exists: the trade as it stands now, so every
    alert can show POI zone, entry zone, stop loss, take profit and reward.
    Entry = middle of the zone, stop just beyond the zone, take profit at the
    last level before the draw on liquidity. The READY alert replaces these
    with the exact 15-min numbers."""
    top, bottom, draw = poi.get("top"), poi.get("bottom"), poi.get("draw")
    if None in (top, bottom):
        return None
    buf = (poi.get("atr_h4") or 0) * STOP_ROOM + (spread or 0)
    entry = (top + bottom) / 2
    stop = top + buf if direction == "sell" else bottom - buf
    _, tp = _targets(direction, h4, entry, draw) if h4 is not None else (None, draw)
    risk = abs(entry - stop)
    rr = round(abs(tp - entry) / risk, 1) if tp is not None and risk > 0 and \
        ((tp < entry) if direction == "sell" else (tp > entry)) else None
    return {"entry_low": bottom, "entry_high": top, "stop": stop, "tp": tp,
            "draw": draw, "rr_tp": rr}


def build_plan(direction, conf, poi, h4, spec, account, min_rr=3):
    sign = -1 if direction == "sell" else 1          # sells profit when price falls
    entry = conf["entry"]
    # Varis: "allow your stop loss to breathe, no more tight stops", and always
    # account for spread. So the stop sits past the high (low) that took the
    # liquidity, plus room, plus the spread.
    buf = poi["atr_h4"] * STOP_ROOM + (spec.get("spread") or 0)
    sl = conf["protected"] - sign * buf              # beyond the sweep extreme
    # the stop that covers the whole zone (the full invalidation point)
    edge = poi["top"] if direction == "sell" else poi["bottom"]
    sl_zone = edge - sign * buf
    if (sl_zone - sl) * -sign <= 0:                  # not further out than sl
        sl_zone = None
    t2 = poi.get("draw")                             # last BOS low/high = draw on liquidity
    t1, tp = _targets(direction, h4, entry, t2)

    risk = abs(entry - sl)
    rr = lambda t: round(abs(t - entry) / risk, 2) if t is not None and risk > 0 else None
    plan = {"entry": entry, "stop": sl, "stop_zone": sl_zone, "t1": t1, "t2": t2,
            "tp": tp, "rr_tp": rr(tp), "rr1": rr(t1), "rr2": rr(t2),
            "invalidation": conf["failed_swing"]}
    # Varis's target is the draw on liquidity (T2), so the reward isn't fixed:
    # 1:6, 1:7, sometimes 1:15. The only fixed number is your floor: under 1:3, skip.
    plan["min_rr"] = min_rr
    if sl_zone is not None and tp is not None:
        zr = abs(entry - sl_zone)
        plan["rr_zone"] = round(abs(tp - entry) / zr, 2) if zr > 0 else None
    plan["weak"] = (plan["rr_tp"] or 0) < min_rr     # measured to his take profit

    # lot size for the account
    vpp = spec.get("value_per_point")  # money per 1.0 price move per 1.0 lot
    if vpp:
        risk_money = account["balance"] * account["risk_pct"] / 100
        step = spec.get("lot_step", 0.01)
        raw = risk_money / (risk * vpp)
        lot = math.floor(raw / step) * step
        min_lot = spec.get("min_lot", 0.01)
        if lot < min_lot:
            loss = min_lot * risk * vpp
            plan["lot"] = min_lot
            plan["risk_warning"] = (f"Even the smallest lot ({min_lot}) risks "
                                    f"${loss:.2f} = {loss / account['balance'] * 100:.0f}% of your account")
        else:
            plan["lot"] = round(lot, 3)
            plan["risk_money"] = round(lot * risk * vpp, 2)
    return plan


def estimate_rr(direction, poi):
    """Before the 15m entry exists: about how much reward for the risk if you
    sold (bought) in the middle of the zone, stop beyond the zone, target the
    draw on liquidity. Shown on early alerts so you know if it's worth waiting.
    It's an upper estimate: the real take profit sits just before the draw."""
    top, bottom, draw = poi.get("top"), poi.get("bottom"), poi.get("draw")
    if None in (top, bottom, draw):
        return None
    mid = (top + bottom) / 2
    risk = (top - mid) if direction == "sell" else (mid - bottom)
    reward = (mid - draw) if direction == "sell" else (draw - mid)
    return round(reward / risk, 1) if risk > 0 and reward > 0 else None


def strict_path(conf):
    """Your own sequence, nothing skipped: price in the zone, first mitigation,
    a sweep of that first mitigation, failure to swing on the 15m, CISD on the
    15m, then a new 15m POI. (The 1-hour accumulation entry, the 30-minute
    sweep and the BOS-origin shortcut can still show as notes, never levels.)"""
    return (conf.get("tf", "M15") == "M15" and conf.get("type") != "accumulation"
            and conf.get("sweep_path", "first_mitigation") == "first_mitigation")


def levels_ready(r):
    """Entry, stop loss and take profit only once price is BACK in the new 15m
    POI that formed after the CISD (rule 10). Never before."""
    c = r.get("conf") or {}
    return bool(r.get("plan")) and c.get("step", 0) >= 10 and (
        not r.get("strict", True) or strict_path(c))

