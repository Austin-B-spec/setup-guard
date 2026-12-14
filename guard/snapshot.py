"""latest.json: what the last scan saw, for the Telegram chat bot to read.

The chat bot (worker/) answers you between scans. It reads this file from the
repo, so it always knows the latest zone, levels and verdict for each market.
"""
import json
from datetime import datetime, timezone

from .plan import planned_levels


def _r(x):
    return None if x is None else round(float(x), 6)


def build(results, summary_text=""):
    markets = {}
    for r in results:
        item = {"status": r.get("status"), "reason": r.get("reason"), "price": _r(r.get("price"))}
        if "conf" in r:
            p, t = r["poi"], r.get("trend") or {}
            item.update({
                "side": r["direction"], "step": r["conf"].get("step"),
                "poi_zone": [_r(p.get("bottom")), _r(p.get("top"))],
                "draw_on_liquidity": _r(p.get("draw")),
                "trend": t.get("trend"), "structure": t.get("structure"),
                "high_probability": bool(t.get("aligned")),
                "zone_broke": bool(p.get("dead")), "valid": bool(r.get("valid")),
            })
            pl = r.get("plan")
            if pl:
                item["trade"] = {k: _r(pl.get(k)) for k in ("entry", "stop", "tp", "rr_tp")}
            else:
                pv = planned_levels(r["direction"], p, (r.get("frames") or {}).get("H4"))
                if pv:
                    item["planned"] = {k: _r(pv.get(k)) for k in ("stop", "tp", "rr_tp")}
            v = r.get("vision")
            if v:
                item["chart_check"] = f"{v.get('verdict', '').upper()}: {v.get('summary', '')}"
        markets.setdefault(r["name"], []).append(item)
    return {"time": datetime.now(timezone.utc).isoformat(timespec="minutes"),
            "summary": summary_text, "markets": markets}


def write(path, results, summary_text=""):
    with open(path, "w") as f:
        json.dump(build(results, summary_text), f, indent=1)
