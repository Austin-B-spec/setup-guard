"""latest.json: what the last scan saw, for the Telegram chat bot to read.

The chat bot (worker/) answers you between scans. It reads this file from the
repo, so it always knows the latest zone, levels and verdict for each market.
"""
import json
from datetime import datetime, timezone

from .plan import levels_ready
from .wording import next_rule


def _r(x):
    return None if x is None else round(float(x), 6)


def build(results, summary_text=""):
    markets = {}
    for r in results:
        trend = r.get("trend") or {}
        item = {"status": r.get("status"), "reason": r.get("reason"), "price": _r(r.get("price")),
                "price_source": r.get("price_source") or trend.get("source")}
        if r.get("liquidity"):
            item["liquidity"] = r["liquidity"]
        if "conf" in r:
            p, t = r["poi"], r.get("trend") or {}
            item.update({
                "side": r["direction"], "step": r["conf"].get("step"),
                "confirmation_path": r["conf"].get("sweep_path"),
                "bos_origin_sweep_level": _r(r["conf"].get("bos_origin_level")),
                "confirmation_sweep_time": r["conf"].get("sweep_time"),
                "poi_zone": [_r(p.get("bottom")), _r(p.get("top"))],
                "draw_on_liquidity": _r(p.get("draw")),
                "trend": t.get("trend"), "structure": t.get("structure"),
                "daily_last_leg": t.get("daily_direction"),
                "structure_timeframe": t.get("structure_tf"),
                "price_source": t.get("source"),
                "last_bos": {"level": _r(p.get("bos_level")), "time": p.get("bos_time"),
                             "timeframe": p.get("bos_tf")},
                "poi_timeframe": p.get("poi_tf"),
                "small_1h_fvg_merged": bool(p.get("fvg_merged")),
                "current_range": {"low": _r(p.get("range_low")),
                                  "high": _r(p.get("range_high")),
                                  "equilibrium": _r(p.get("range_eq"))},
                "daily_structure_aligned": bool(t.get("aligned")),
                # Kept for existing chat clients; this flag has always meant
                # directional alignment, not a statistically measured chance.
                "high_probability": bool(t.get("aligned")),
                "zone_broke": bool(p.get("dead")), "valid": bool(r.get("valid")),
            })
            # Levels only once price is back in the new 15m POI (rule 10), so the
            # chat bot can never hand you an entry, stop or target early.
            pl = r.get("plan")
            if pl and levels_ready(r):
                item["trade"] = {k: _r(pl.get(k)) for k in ("entry", "stop", "tp", "rr_tp")}
            b15 = r["conf"].get("entry_block")
            if b15 and r["conf"].get("step", 0) >= 9:
                item["new_15m_poi"] = [_r(b15.get("bottom")), _r(b15.get("top"))]
            item["levels_given"] = bool(item.get("trade"))
            item["next_step"] = next_rule(r["conf"].get("step") or 0, r["direction"]) or None
            v = r.get("vision")
            if v:
                item["chart_check"] = f"{v.get('verdict', '').upper()}: {v.get('summary', '')}"
        markets.setdefault(r["name"], []).append(item)
    return {"time": datetime.now(timezone.utc).isoformat(timespec="minutes"),
            "summary": summary_text, "markets": markets}


def write(path, results, summary_text=""):
    with open(path, "w") as f:
        json.dump(build(results, summary_text), f, indent=1)

