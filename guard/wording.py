"""Plain-English wording for every message Setup Guard sends.

The 9 rules, in order (same as the Varis rulebook):
  1 Trend            daily/4H has a clear direction, not choppy
  2 Last break       a candle BODY closed past the last high/low
  3 Valid zone       a proper order block / gap (the "zone") passing its 5 checks
  4 Back in zone     price has come back into the zone
  5 Fake-out         default: first-mitigation sweep of a fresh 15m swing. Alternate:
                     sweep the swing that caused the last BOS and close back in the OB
  6 Fake-out confirmed  default route only: price breaks the level that fed the sweep;
                     BOS-origin route skips this and moves directly to failure to swing
  7 Failure to swing price pushes back but can't make a new high (sell) / low (buy)
  8 CISD             a body closes past the low (sell) / high (buy) that failure
                     to swing started from = change in state of delivery
  9 Entry plan       clear entry, stop and targets
"""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

TOTAL = 10

ZONE_CHECKS = {
    "broke_structure": "it didn't break structure",
    "swept_prev_wick": "it didn't grab the previous candle's wick",
    "left_fvg": "it left no gap (FVG) behind it",
    "in_premium": "it's not fully in the right half of the true trading range (sells need premium, buys need discount)",
    "moderate_size": "it's too big: the zone has to be a refined order block, not the whole premium/discount half",
    "liquidity_in_front": "there's no liquidity (old highs/lows) in front of it",
}


def rules_passed(step: int) -> int:
    """Confirm-step number -> how many of the 10 rules are passed.
    Steps 2/3 mean rules 1-3 passed (trend, last break, valid zone) and price is not back yet.
    Rule 10 is price coming back into the 15-min POI left by the CISD."""
    if step >= 10:
        return 10
    return max(3, step)


def next_rule(step: int, side: str) -> str:
    sell = side == "sell"
    hi, lo = ("high", "low") if sell else ("low", "high")
    push = "up" if sell else "down"
    close = "below" if sell else "above"
    return {
        2: f"price to come back into the {side} zone",
        3: f"price to come back into the {side} zone (it's getting close)",
        4: f"a fake-out: price grabs a nearby 15-min or 30-min {hi} and closes back (liquidity sweep)",
        5: f"price to break the 15-min {lo} that started the fake-out (confirms it)",
        6: f"price to push {push} again and fail to make a new {hi} (failure to swing)",
        7: f"a candle body to close {close} the {lo} that failure to swing started from "
           f"(change in state of delivery, CISD)",
        8: "a new 15-min POI (gap or order block) to form from the CISD move",
        9: "price to come back into the new 15-min POI (entry, stop and take profit come then)",
    }.get(step, "")


def now_local(tz: str) -> str:
    t = datetime.now(timezone.utc).astimezone(ZoneInfo(tz))
    return t.strftime("%d %b, %I:%M %p").replace(" 0", " ")


def zone_problems(checks: dict) -> str:
    bad = [ZONE_CHECKS.get(k, k) for k, ok in checks.items() if not ok]
    return "; ".join(bad)
