"""Chart check: Claude LOOKS at the charts before a big alert goes out.

The guard finds setups with exact rules on candle numbers. Some of what Varis
does is judged by eye (which leg is the "real" one, whether a zone is clean),
so for the important alerts (CISD and READY) we draw the four charts of the
top-down analysis - Daily, 4H, 1H, 15m - with the zone, the true trading
range and the trade levels on them, and ask Claude to check them against
Varis's rules like a second trader looking over your shoulder.

Only runs when the ANTHROPIC_API_KEY secret is set and `vision.enabled` is
true in config.yml. Never blocks other markets: any error -> no check.
"""
import base64
import json
import os

import matplotlib

matplotlib.use("Agg")
import mplfinance as mpf  # noqa: E402

MODEL = "claude-opus-5-5"
FRAMES = (("D1", "Daily", 90), ("H4", "4-hour", 120), ("H1", "1-hour", 120), ("M15", "15-minute", 120))

RULES = """You are checking a trade idea against Varis The Trader's top-down analysis.
His rules, in order:
1. Daily: what is the last leg of daily price action doing? That sets the direction.
2. 4-hour: TREND = 3-4 breaks of structure the same way over time (long-term bias).
   STRUCTURE = the latest breaks (short-term bias). A break only counts when a candle
   BODY closes past the swing; a wick-only break is inducement. One change of character
   against the trend is usually a trap. Structure and trend agreeing = high probability;
   disagreeing = low probability.
3. True trading range = from the high that caused the most recent break of structure
   to the low made after it (reverse for buys). Sells only from the PREMIUM half (above
   50%), buys only from the DISCOUNT half. The range high (low for buys) is the
   invalidation point; the range low (high for buys) is the draw on liquidity / final target.
4. POI = the order block/supply (demand) zone inside premium (discount) that caused the
   break: it should have broken structure, taken the previous candle's wick, left a fair
   value gap, and have liquidity (early sellers/buyers) in front of it.
5. 1-hour: wait for price to come back into the POI (mitigation). That first reaction
   traps early traders.
6. 15-minute: price sweeps the liquidity inside/around the POI, fails to swing past the
   sweep, then a candle body closes beyond the point that caused the failure to swing
   (change in state of delivery). Enter from the block that caused it.
7. Stop loss beyond the sweep / invalidation point. Take profit at internal range
   liquidity first, final target at the range low (high for buys). Under 1:2 reward -> skip.
Equal highs/lows are liquidity, not support/resistance."""

SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["take", "wait", "skip"]},
        "matches_rules": {"type": "boolean"},
        "levels_look_right": {"type": "boolean"},
        "problems": {"type": "array", "items": {"type": "string"}},
        "summary": {"type": "string"},
    },
    "required": ["verdict", "matches_rules", "levels_look_right", "problems", "summary"],
    "additionalProperties": False,
}


def _frame(df, title, path, poi, extra_lines, bars):
    d = df.tail(bars).set_index("time")[["open", "high", "low", "close"]]
    d.index = d.index.tz_convert(None)
    lines, colors = [], []
    for val, col in extra_lines:
        if val is not None:
            lines.append(float(val)); colors.append(col)
    kw = dict(type="candle", style="charles", title=title, figsize=(10, 6),
              savefig=dict(fname=path, dpi=90),
              fill_between=dict(y1=poi["bottom"], y2=poi["top"], alpha=0.18, color="orange"))
    if lines:
        kw["hlines"] = dict(hlines=lines, colors=colors, linestyle="--", linewidths=1)
    mpf.plot(d, **kw)
    return path


def draw_frames(name, direction, frames, poi, plan, folder):
    """Four PNGs: Daily, 4H, 1H, 15m. Orange box = POI. Grey = true trading range
    high/low, purple = its 50% line. On the 15m: blue entry, red stop, green targets."""
    rng = [(poi.get("range_high"), "#7f7f7f"), (poi.get("range_low"), "#7f7f7f"),
           (poi.get("range_eq"), "#9467bd")]
    trade = []
    if plan:
        trade = [(plan.get("entry"), "#1f77b4"), (plan.get("stop"), "#d62728"),
                 (plan.get("t1"), "#2ca02c"), (plan.get("t2"), "#2ca02c")]
    paths = []
    for tf, label, bars in FRAMES:
        df = frames.get(tf)
        if df is None or df.empty:
            continue
        extra = rng + (trade if tf == "M15" else [])
        title = f"{name} {label} - {direction.upper()} idea"
        paths.append((label, _frame(df, title, os.path.join(folder, f"{name}_{tf}.png".replace(" ", "_")),
                                    poi, extra, bars)))
    return paths


def review(name, direction, frames, poi, plan, trend, folder):
    """Ask Claude to look at the charts. Returns a dict (see SCHEMA) or None."""
    if not os.getenv("ANTHROPIC_API_KEY"):
        return None
    try:
        import anthropic
        paths = draw_frames(name, direction, frames, poi, plan, folder)
        content = []
        for label, p in paths:
            with open(p, "rb") as f:
                data = base64.standard_b64encode(f.read()).decode("utf-8")
            content += [{"type": "text", "text": f"{label} chart:"},
                        {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": data}}]
        facts = {
            "market": name, "direction": direction,
            "trend_long_term": trend.get("trend"), "structure_short_term": trend.get("structure"),
            "poi_zone": [poi["bottom"], poi["top"]],
            "true_trading_range": [poi.get("range_low"), poi.get("range_high")],
            "plan": {k: plan.get(k) for k in ("entry", "stop", "t1", "t2", "rr1", "rr2")} if plan else None,
        }
        content.append({"type": "text", "text": (
            "Orange box = the zone the bot found. Grey dashed = true trading range high/low, "
            "purple = its 50% line. On the 15-minute chart: blue = entry, red = stop, green = targets.\n"
            f"What the bot computed: {json.dumps(facts)}\n"
            "Look at the charts yourself. Does this idea really follow Varis's rules, and do the "
            "drawn levels sit where a trader would put them? Say 'take' only if every rule holds. "
            "Keep the summary to two short plain sentences.")})
        client = anthropic.Anthropic()
        resp = client.beta.messages.create(
            model=MODEL, max_tokens=4000,
            betas=["server-side-fallback-2026-07-01"], fallbacks="default",
            output_config={"effort": "medium", "format": {"type": "json_schema", "schema": SCHEMA}},
            system=RULES,
            messages=[{"role": "user", "content": content}],
        )
        if resp.stop_reason != "end_turn":
            return None
        text = next(b.text for b in resp.content if b.type == "text")
        return json.loads(text)
    except Exception as e:  # the check must never stop the scan
        print("chart check error:", e)
        return None
