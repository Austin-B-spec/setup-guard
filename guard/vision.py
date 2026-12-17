"""Chart check: an AI LOOKS at the charts before a big alert goes out.

The guard finds setups with exact rules on candle numbers. Some of what Varis
does is judged by eye (which leg is the "real" one, whether a zone is clean),
so for the important alerts (CISD and READY) we draw the four charts of the
top-down analysis - Daily, 4H, 1H, 15m - with the zone, the true trading
range and the trade levels on them, and ask Claude to check them against
Varis's rules like a second trader looking over your shoulder.

Who looks:
- Google Gemini (FREE, default): set the GEMINI_API_KEY secret - a free key
  from Google AI Studio, no card needed.
- Claude (paid, optional): set ANTHROPIC_API_KEY instead, or set
  vision.provider: claude in config.yml when both keys are set.
No key = no check, and alerts go out as normal. Any error -> no check;
it never stops the scan.
"""
import base64
import json
import os
import re
import urllib.request

import matplotlib

matplotlib.use("Agg")
import mplfinance as mpf  # noqa: E402

MODEL = "claude-opus-5-5"
# Keep only current, documented model IDs. Gemini 2.5 Flash-Lite is no longer
# generally available to new projects and caused a misleading 404 fallback.
GEMINI_MODELS = ["gemini-3.8-flash", "gemini-3.5-flash-lite"]
LAST_ERROR = None  # why the last check gave no answer (never holds the key)
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
FRAMES = (("D1", "Daily", 90), ("H4", "4-hour", 120), ("H1", "1-hour", 120), ("M15", "15-minute", 120))

RULES = """You are checking a trade idea against Varis The Trader's top-down analysis.
His rules, in order:
1. Daily: identify the last leg of Daily price action. This is higher-timeframe context.
2. 4-hour: read EXTERNAL structure and check whether it agrees with Daily direction.
   Ignore small internal swings inside the active external swing range. Count an external
   break only when a candle BODY closes past a confirmed external swing; a wick is not a
   break. If 4H structure is unclear, use 6H, then 8H. Do not change timeframe merely
   because no POI was found. Do not call directional alignment a measured probability.
3. Mark the latest external break of structure on the selected structure timeframe. The
   current trading range is the external pullback high that led to that break through the
   post-break low (reverse for buys). Do not use a small internal pullback as the range
   origin or BOS-origin liquidity level.
4. POI source stays 4H: find the last opposing 4H candle that caused the external break.
   Keep the order-block candle separate from the range-origin swing. If the 4H candle
   zone is broad, refine it on 1H; never use a POI below 1H. If a required 1H refinement
   cannot be identified, do not present the broad parent as a valid entry POI. A nearby
   small 1H fair value gap may join the refined OB; do not merge a 4H gap into the OB zone.
5. True trading range = from the external high that caused the most recent break of structure
   to the low made after it (reverse for buys). Sells only from the PREMIUM half (above
   50%), buys only from the DISCOUNT half. The range high (low for buys) is the
   invalidation point; the range low (high for buys) is the draw on liquidity / final target.
6. 1-hour: wait for price to come back into the POI (mitigation). That first reaction
   traps early traders.
7. After POI mitigation, the default is first-mitigation liquidity: wait for a fresh
   15-minute swing formed at or after the first touch to be swept, then wait for the
   validation break that fed that sweep. Alternate route: if price sweeps the swing
   that caused the latest BOS and that candle closes back inside the OB, treat it as
   the sweep and skip validation. Then find failure to swing and wait for a candle
   body close beyond the point that caused it (CISD). Enter from the resulting block.
7. Stop loss beyond the sweep / invalidation point. The target is always the draw on
   liquidity (range low for sells, range high for buys); take profit at the last range
   level just before it. Reward isn't fixed (1:4, 1:6, even 1:15). The trader's own
   minimum is 1:3: under 1:3 reward -> skip.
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


def draw_frames(name, direction, frames, poi, plan, folder, structure_tf="H4"):
    """Four PNGs: Daily, 4H, 1H, 15m. Orange box = POI. Grey = true trading range
    high/low, purple = its 50% line. On the 15m: blue entry, red stop, green targets."""
    rng = [(poi.get("range_high"), "#7f7f7f"), (poi.get("range_low"), "#7f7f7f"),
           (poi.get("range_eq"), "#9467bd")]
    trade = []
    if plan:
        trade = [(plan.get("entry"), "#1f77b4"), (plan.get("stop"), "#d62728"),
                 (plan.get("t1"), "#2ca02c"), (plan.get("t2"), "#2ca02c")]
    paths = []
    frame_specs = list(FRAMES)
    if structure_tf in ("H6", "H8"):
        frame_specs.insert(2, (structure_tf, "6-hour structure" if structure_tf == "H6" else "8-hour structure", 120))
    for tf, label, bars in frame_specs:
        df = frames.get(tf)
        if df is None or df.empty:
            continue
        extra = rng + (trade if tf == "M15" else [])
        title = f"{name} {label} - {direction.upper()} idea"
        paths.append((label, _frame(df, title, os.path.join(folder, f"{name}_{tf}.png".replace(" ", "_")),
                                    poi, extra, bars)))
    return paths


def _content(name, direction, frames, poi, plan, trend, folder):
    """The 4 chart pictures plus what the bot computed, as (label, png_bytes) and text."""
    paths = draw_frames(name, direction, frames, poi, plan, folder, trend.get("structure_tf") or "H4")
    images = []
    for label, p in paths:
        with open(p, "rb") as f:
            images.append((label, f.read()))
    facts = {
        "market": name, "direction": direction,
        "daily_last_leg": trend.get("daily_direction"),
        "structure": trend.get("structure"), "structure_timeframe": trend.get("structure_tf"),
        "last_bos_level": poi.get("bos_level"), "last_bos_time": poi.get("bos_time"),
        "bos_origin_level": poi.get("origin_level"),
        "order_block_time": poi.get("parent_ob_time"),
        "order_block_parent_height": poi.get("parent_height"),
        "poi_timeframe": poi.get("poi_tf"), "small_1h_fvg_merged": poi.get("fvg_merged"),
        "poi_zone": [poi.get("bottom"), poi.get("top")],
        "true_trading_range": [poi.get("range_low"), poi.get("range_high")],
        "draw_on_liquidity": poi.get("draw"),
        "plan": {k: plan.get(k) for k in ("entry", "stop", "tp", "t2", "rr_tp", "rr2")} if plan else None,
    }
    ask = ("Orange box = the 4H order block or its 1H refinement. Grey dashed = external "
           "trading range high/low, "
           "purple = its 50% line. On the 15-minute chart: blue = entry, red = stop, green = targets.\n"
           f"What the bot computed: {json.dumps(facts)}\n"
           "Look at the charts yourself. Does this idea really follow Varis's rules, and do the "
           "drawn levels sit where a trader would put them? Check that the swing is external, "
           "that small internal pullbacks have not moved the BOS/range origin, and that the POI "
           "is the origin order block rather than the middle of an impulse. Say 'take' only if "
           "every rule holds. "
           "Keep the summary to two short plain sentences.")
    return images, ask


def _clean(v):
    """Keep only a well-formed answer."""
    if not isinstance(v, dict) or v.get("verdict") not in ("take", "wait", "skip"):
        return None
    return {"verdict": v["verdict"], "matches_rules": bool(v.get("matches_rules")),
            "levels_look_right": bool(v.get("levels_look_right")),
            "problems": [str(x) for x in (v.get("problems") or [])][:5],
            "summary": str(v.get("summary") or "").strip()}


def _parse_json(text):
    text = (text or "").strip()
    m = re.search(r"\{.*\}", text, re.S)
    return json.loads(m.group(0)) if m else None


def _ask_gemini(images, ask, models=None, timeout=90):
    """Google Gemini, free tier. Plain HTTPS, no extra package."""
    key = (os.getenv("GEMINI_API_KEY") or "").strip()  # a pasted key often ends in a newline
    parts = []
    for label, png in images:
        parts += [{"text": f"{label} chart:"},
                  {"inlineData": {"mimeType": "image/png", "data": base64.b64encode(png).decode()}}]
    parts.append({"text": ask + "\n\nAnswer with ONLY a JSON object, no other text, with these keys: "
                  "verdict ('take', 'wait' or 'skip'), matches_rules (true/false), "
                  "levels_look_right (true/false), problems (list of short strings), summary (string)."})
    body = json.dumps({"systemInstruction": {"parts": [{"text": RULES}]},
                       "contents": [{"role": "user", "parts": parts}]}).encode()
    for model in (models or GEMINI_MODELS):
        req = urllib.request.Request(GEMINI_URL.format(model=model), data=body, method="POST",
                                     headers={"x-goog-api-key": key, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                out = json.loads(resp.read())
        except urllib.error.HTTPError as e:
            # Preserve Google's short error detail so quota, permission, and
            # capacity failures are distinguishable in the test report.
            global LAST_ERROR
            detail = ""
            try:
                payload = json.loads(e.read().decode("utf-8", errors="replace"))
                detail = str((payload.get("error") or {}).get("message") or "")
            except (ValueError, AttributeError):
                pass
            LAST_ERROR = f"{model} answered {e.code}" + (f": {detail[:180]}" if detail else "")
            print(f"chart check: {LAST_ERROR}")
            continue
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            # slow or dropped answer -> try the next free model instead of giving up
            LAST_ERROR = f"{model} timed out or dropped ({type(e).__name__})"
            print(f"chart check: {LAST_ERROR}")
            continue
        cand = (out.get("candidates") or [{}])[0]
        text = "".join(p.get("text", "") for p in (cand.get("content") or {}).get("parts", []))
        v = _clean(_parse_json(text))
        if v:
            return v
    return None


def _ask_claude(images, ask):
    import anthropic
    content = []
    for label, png in images:
        content += [{"type": "text", "text": f"{label} chart:"},
                    {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                                 "data": base64.standard_b64encode(png).decode("utf-8")}}]
    content.append({"type": "text", "text": ask})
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
    return _clean(json.loads(text))


def pick_provider(preferred=None):
    """gemini (free) when its key is set, else claude when its key is set, else None."""
    have = {"gemini": bool((os.getenv("GEMINI_API_KEY") or "").strip()),
            "claude": bool((os.getenv("ANTHROPIC_API_KEY") or "").strip())}
    if preferred in have and have[preferred]:
        return preferred
    return next((p for p in ("gemini", "claude") if have[p]), None)


def review(name, direction, frames, poi, plan, trend, folder, provider=None, gemini_model=None):
    """Ask an AI to look at the charts. Returns a dict (see SCHEMA) with
    'by' = who looked, or None when no key is set or anything fails."""
    global LAST_ERROR
    LAST_ERROR = None
    who = pick_provider(provider)
    if not who:
        LAST_ERROR = "no GEMINI_API_KEY (or ANTHROPIC_API_KEY) secret found"
        return None
    try:
        images, ask = _content(name, direction, frames, poi, plan, trend, folder)
        if who == "gemini":
            models = [gemini_model] + [m for m in GEMINI_MODELS if m != gemini_model] if gemini_model else None
            v = _ask_gemini(images, ask, models)
        else:
            v = _ask_claude(images, ask)
        if v:
            v["by"] = "Gemini" if who == "gemini" else "Claude"
        return v
    except Exception as e:  # the check must never stop the scan
        LAST_ERROR = f"{type(e).__name__}: {str(e)[:100]}"
        print("chart check error:", LAST_ERROR)
        return None


def self_test(results, folder, provider=None, gemini_model=None):
    """For the test report: look at one market's charts and say if the check works."""
    pool = [r for r in results if "conf" in r and r.get("poi")]
    if not pool:
        return "👁 Chart check: no open market with a zone to look at right now"
    r = next((x for x in pool if x.get("valid")), pool[0])
    v = review(r["name"], r["direction"], r["frames"], r["poi"], r.get("plan"), r["trend"],
               folder, provider=provider, gemini_model=gemini_model)
    if v:
        return (f"👁 Chart check works: {v['by']} looked at the {r['name']} charts - "
                f"{v['verdict'].upper()}: {v['summary']}")
    return f"👁 Chart check did NOT work: {LAST_ERROR or 'no answer'}"

