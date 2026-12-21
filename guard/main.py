"""Setup Guard: runs every hour on GitHub, checks every market against the
Varis checklist and messages you when something moves to a new step.

    python -m guard.main            normal run
    python -m guard.main --test     send a test report of every market now
"""
import asyncio
import json
import os
import sys
import tempfile
from datetime import datetime, timezone

import pandas as pd
import yaml

from . import notify
from .confirm import accumulation, confirm
from .wording import TOTAL, next_rule, now_local, rules_passed, zone_problems
from .data import Feed, resolve
from .plan import build_plan, estimate_rr, levels_ready, planned_levels, strict_path  # noqa: F401
from .risk import lot_size, spec_for, usd_rates
from .liquidity import analyze as analyze_liquidity
from . import journal
from .mt5feed import broker_symbol, make_feed
from .oanda import OandaFeed, instrument
from .frames import resample
from .poi import check_manual_zone, find_poi, find_pois, pick_zone, read_trend

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE_FILE = os.path.join(ROOT, "state.json")
COUNTS = {"D1": 150, "H4": 300, "H1": 1500, "M15": 400}  # 1500 x 1H also builds the 6H/8H
DISCLAIMER = "Analysis only, not financial advice. Confirm on your chart; lot size and risk are your call."


def fmt(x, ref=None):
    if x is None:
        return "-"
    d = 5 if abs(ref or x) < 20 else 3 if abs(ref or x) < 1000 else 2
    return f"{x:,.{d}f}"


def load_state():
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"sent": [], "tg_offset": 0, "unresolved_reported": False}


def save_state(state):
    state["sent"] = state["sent"][-800:]
    with open(STATE_FILE, "w") as f:
        json.dump(state, f, indent=1)


def closed(df):
    """Drop the candle that is still forming."""
    return df.iloc[:-1].reset_index(drop=True) if len(df) > 1 else df


def verdict(step, valid=True):
    if not valid:
        return "SKIP"
    return {10: "READY"}.get(step, "NEARLY READY" if step in (7, 8, 9) else "WAIT")


async def fetch(feed, code, name, cfg, oanda=None, mt5=None):
    """Same prices as your chart. In order: your MT5 broker account (when set
    up), then OANDA (when the OANDA_API_TOKEN secret is set), then Deriv."""
    sym = broker_symbol(name, cfg.get("mt5") or {}) if mt5 is not None else None
    if sym:
        try:
            return {tf: mt5.candles(sym, tf, n) for tf, n in COUNTS.items()}, f"your MT5 broker ({sym})"
        except Exception as e:  # fall back rather than miss the market
            print(f"MT5 {sym}: {e}")
    inst = instrument(name) if oanda is not None and oanda.ready else None
    if inst:
        try:
            return {tf: oanda.candles(inst, tf, n) for tf, n in COUNTS.items()}, "OANDA"
        except Exception as e:  # fall back to Deriv rather than miss the market
            print(f"OANDA {inst}: {e}")
    if not code:
        return None, None
    return {tf: await feed.candles(code, tf, n) for tf, n in COUNTS.items()}, "Deriv"


_UNSET = object()


async def scan_market(feed, code, name, cfg, oanda=None, mt5=None):
    data, source = await fetch(feed, code, name, cfg, oanda, mt5)
    if data is None:
        return [{"name": name, "status": "no data"}]
    m15_all = data["M15"]
    if m15_all.empty:
        return [{"name": name, "status": "no data"}]
    age = datetime.now(timezone.utc) - m15_all["time"].iloc[-1]
    if age > pd.Timedelta(hours=3):
        return [{"name": name, "status": "market closed"}]
    d1, h4, h1, m15 = (closed(data[t]) for t in ("D1", "H4", "H1", "M15"))
    structure_frame, structure_tf = h4, "H4"
    price = float(m15_all["close"].iloc[-1])

    # Use 4H structure when it is clear. Try 6H, then 8H only when the prior
    # structure read itself is unclear; an absent POI is not a reason to change TF.
    trend = picked = None
    for tf, frame in (("H4", h4), ("H6", None), ("H8", None)):
        if frame is None:
            frame = closed(resample(data["H1"], tf))
        t = read_trend(d1, frame)
        t["source"], t["zone_tf"] = source, "H4"
        t["structure_tf"] = tf
        if trend is None:
            trend = t
        if not t.get("structure_clear") or t.get("choppy"):
            continue
        trend = t
        structure_frame, structure_tf = frame, tf
        zone, broken, nxt = pick_zone(find_pois(
            t["direction"], d1, h4, h1, structure_df=frame, structure_tf=tf))
        if zone:
            picked = (zone, broken, nxt)
        # A clear read on this timeframe wins, even when it has no usable POI.
        break
    results = []
    zones = []
    if picked:
        p, broken, nxt = picked
        p["source"] = "auto"
        p["broken_before"] = broken
        p["next_zone"] = ({"top": nxt["top"], "bottom": nxt["bottom"], "kind": nxt["kind"]}
                          if nxt else None)
        zones.append((trend["direction"], p))
    elif trend["bias"] and not trend["choppy"]:
        p = find_poi(trend["direction"], d1, h4, h1,
                     structure_df=structure_frame, structure_tf=structure_tf)
        if p:
            p["source"] = "auto"
            zones.append((trend["direction"], p))
    for z in (cfg.get("manual_zones") or {}).get(name, []):
        mz = check_manual_zone(z["direction"], z, h4)
        auto = find_poi(z["direction"], d1, h4, h1,
                        structure_df=structure_frame, structure_tf=structure_tf)
        if auto:  # borrow targets from the auto read when you didn't set them
            mz["draw"] = mz["draw"] if mz["draw"] is not None else auto["draw"]
            mz["bos_level"] = mz["bos_level"] or auto["bos_level"]
        mz["source"] = "manual"
        # drop the auto zone if it is basically the same box
        zones = [(d, q) for d, q in zones if not (d == z["direction"] and
                 min(q["top"], mz["top"]) - max(q["bottom"], mz["bottom"]) >
                 0.5 * (mz["top"] - mz["bottom"]))]
        zones.append((z["direction"], mz))

    if not zones:
        reason = ("market is choppy, no clear trend" if trend["choppy"]
                  else "no clear trend or no valid zone")
        liquidity = analyze_liquidity(d1, structure_frame, h1, m15, trend, current_price=price)
        return [{"name": name, "status": "SKIP", "reason": reason, "trend": trend,
                 "price": price, "price_source": source, "liquidity": liquidity}]

    spread = _UNSET
    for direction, poi in zones:
        poi["structure_tf"] = trend.get("structure_tf") or structure_tf
        poi["zone_tf"] = "H4"
        poi["bos_tf"] = poi["structure_tf"]
        poi["direction"] = direction
        conf = {"step": 0, "notes": []}
        strict = cfg.get("strict_entry_sequence", True)
        side_notes = []
        if not poi["dead"]:
            conf = confirm(direction, m15, poi, allow_bos_origin=not strict)
            conf["tf"] = "M15"
            # the sweep can also show on the 30-minute, and Varis's second entry
            # type is accumulation on the 1-hour. With your strict sequence on,
            # these are only notes: levels come from the 15-minute sequence alone.
            c30 = confirm(direction, closed(resample(data["M15"], "M30")), poi,
                          allow_bos_origin=not strict)
            if c30["step"] > conf["step"] and c30["step"] >= 5:
                if strict:
                    side_notes.append("The 30-minute chart is further along; still waiting "
                                      "for the same steps on the 15-minute")
                else:
                    conf, conf["tf"] = c30, "M30"
            if conf["step"] < 8:
                acc = accumulation(direction, h1, poi)
                if acc["step"] >= 9:
                    if strict:
                        side_notes.append("Accumulation broke out on the 1-hour; still waiting "
                                          "for your 15-minute sequence before any levels")
                    else:
                        conf, conf["tf"] = acc, "H1"
        r = {"name": name, "code": code or name, "direction": direction, "trend": trend, "poi": poi,
             "conf": conf, "price": price, "m15": m15_all, "strict": strict,
             "side_notes": side_notes,
             "frames": {"D1": d1, "H4": h4, "H1": h1, "M15": m15_all,
                        structure_tf: structure_frame}}
        r["liquidity"] = analyze_liquidity(d1, structure_frame, h1, m15, trend, poi, current_price=price)
        failed = [k for k, ok in poi["checks"].items() if not ok]
        r["valid"] = poi["valid"] and not poi["dead"]
        r["status"] = "SKIP" if not r["valid"] else verdict(conf["step"])
        if poi["dead"]:
            r["reason"] = "the zone broke (a 4-hour candle closed through it)"
        elif failed:
            r["reason"] = "zone isn't valid: " + zone_problems(poi["checks"])
        elif cfg.get("only_high_probability") and trend.get("trend") and not trend.get("aligned"):
            r["valid"], r["status"] = False, "SKIP"
            r["reason"] = "lower confluence: Daily direction and higher-timeframe structure disagree"
        if conf["step"] >= 7 and source == "Deriv" and code:
            if spread is _UNSET:  # one live tick per market, only when a trade is close
                spread = await feed.spread(code)
            r["spread"] = spread
        if conf["step"] >= 9:
            spec = dict((cfg.get("contract_specs") or {}).get(name, {}))
            if r.get("spread") and not spec.get("spread"):
                spec["spread"] = r["spread"]
            r["plan"] = build_plan(direction, conf, poi, structure_frame, spec, cfg["account"],
                                   cfg.get("min_reward_risk", 3))
            if r["plan"]["weak"]:  # your smallest reward is 3x the risk: no READY under that
                r["valid"], r["status"] = False, "SKIP"
                r["reason"] = (f"reward to the take profit is {r['plan']['rr_tp']}x the risk, "
                               f"under your {r['plan']['min_rr']}x minimum")
        results.append(r)
    return results


# Bestie (Dec 21): while price sits in a zone, the same alert can go out at most
# 3 times, then the bot stays quiet until price leaves the zone or a new step comes.
MAX_REPEATS = 3


def repeats_left(counts, key, kind, step, cap=MAX_REPEATS):
    """How many more times this zone's alert of this kind may go out.
    Price out of the zone (before step 4) starts the count again."""
    if step < 4:
        for k in [k for k in counts if k.startswith(key + "|")]:
            del counts[k]
    return max(0, cap - counts.get(f"{key}|{kind}", 0))


def count_alert(counts, key, kind):
    counts[f"{key}|{kind}"] = counts.get(f"{key}|{kind}", 0) + 1
    if len(counts) > 300:  # keep the saved file small
        for k in list(counts)[:-300]:
            del counts[k]


def zone_key(r):
    p = r["poi"]
    return f"{r['name']}|{r['direction']}|{p['top']:.5f}|{p['bottom']:.5f}"


def alert_for(r):
    step = r["conf"]["step"]
    return {2: "new_zone", 3: "approaching", 4: "in_zone", 5: "sweep", 6: "sweep", 7: "sweep",
            8: "cisd", 9: "ready", 10: "entry_hit"}.get(step)


def _side(r):
    return r["direction"].lower()


def publish_charts(results, folder):
    """The chat bot's charts: one marked-up picture per market with a live zone.
    The workflow puts them on the 'charts' branch (replaced every scan)."""
    from . import markup
    os.makedirs(folder, exist_ok=True)
    for f in os.listdir(folder):
        os.remove(os.path.join(folder, f))
    for r in results:
        if "conf" in r and not r["poi"].get("dead"):
            try:
                markup.draw(r, os.path.join(folder, markup.safe_name(r["name"]) + ".png"))
            except Exception as e:
                print("chart error:", r["name"], e)


def in_quiet_hours(cfg, now=None):
    """True inside your quiet hours (e.g. 22:00-07:00, can cross midnight)."""
    q = cfg.get("quiet_hours") or {}
    if not q.get("enabled"):
        return False
    t = (now or pd.Timestamp.now(tz=q.get("tz", "Africa/Lagos"))).strftime("%H:%M")
    start, end = str(q.get("start", "22:00")), str(q.get("end", "07:00"))
    return (start <= t < end) if start < end else (t >= start or t < end)


class Outbox:
    """Sends messages, or holds them during quiet hours and sends them after."""

    def __init__(self, cfg, state, now=None):
        self.state, self.quiet = state, in_quiet_hours(cfg, now)
        self.held = state.setdefault("held", [])

    def send(self, full, short=None, photo=None):
        if self.quiet:
            self.held.append({"full": full, "short": short})
            self.state["held"] = self.held[-30:]
            return True
        return notify.send(full, short, photo)

    def flush(self):
        """After quiet hours: send what came in while they were on."""
        if self.quiet or not self.held:
            return
        notify.send(f"⏰ {len(self.held)} message(s) came in during your quiet hours:")
        for h in list(self.held):
            if notify.send(h["full"], h.get("short")):
                self.held.remove(h)
        self.state["held"] = self.held


def lot_line(r, entry, stop, planned=False):
    """'Lot size: 0.02 (risk about $2.00 = 2% of $100)' for the alert."""
    acct = r.get("account") or {}
    if not acct:
        return None
    want = acct.get("balance", 0) * acct.get("risk_pct", 1) / 100
    base = f"{acct.get('risk_pct')}% of ${acct.get('balance'):,}"
    got = lot_size(entry, stop, r.get("spec"), acct)
    tag = " (planned)" if planned else ""
    if not got:
        return f"Lot size: work it out on MT5 so you risk ${want:.2f} ({base}){tag}"
    lot, money, warn = got
    line = f"Lot size: {lot:g}{tag} - risks about ${money:.2f} ({base})"
    if warn:
        line += f"\n⚠️ Careful: {warn}"
    return line


def message(r, kind, tz="Africa/Lagos"):
    """One alert, in plain words. Returns (full Telegram text, short WhatsApp text)."""
    p, c, t = r["poi"], r["conf"], r["trend"]
    side = _side(r)
    ref = r["price"]
    step = c["step"]
    passed = rules_passed(step)
    zone = f"{fmt(p['bottom'], ref)} - {fmt(p['top'], ref)}"
    head = {"new_zone": "📌", "approaching": "👀", "in_zone": "🟡", "sweep": "🟠", "cisd": "🟠",
            "ready": "🟢", "entry_hit": "🔵", "invalidated": "🔴"}[kind]

    if kind == "invalidated":
        lines = [f"{head} {r['name']} {side.upper()} - setup cancelled",
                 f"The {side} zone {zone} broke: a 4-hour candle closed right through it.",
                 "Nothing to do. It's off the watch list."]
        full = "\n".join(lines + [DISCLAIMER])
        return full, "\n".join(lines[:2])

    if kind == "entry_hit":
        title = (f"{head} {r['name']} {side.upper()} · READY, all {TOTAL} rules passed: "
                 f"price is back in your 15m POI")
    elif kind == "ready":
        title = (f"{head} {r['name']} {side.upper()} · {passed} of {TOTAL} rules: new 15m POI "
                 f"formed, waiting for price to come back")
    elif kind == "new_zone":
        title = f"{head} {r['name']} {side.upper()} · new zone, waiting for price"
    else:
        title = f"{head} {r['name']} {side.upper()} · {passed} of {TOTAL} rules passed"

    tfname = {"H4": "4H", "H6": "6H", "H8": "8H"}
    # block 1: what it is
    top = [title]
    if t.get("trend"):
        top.append("✅ Daily direction and structure align" if t.get("aligned") else
                   f"⚠️ Daily direction and structure disagree (structure {t.get('structure')}, Daily {t.get('trend')})")
    # block 2: the zone and what to wait for
    kind_name = p.get("kind", "zone").replace("order block (extreme)", "extreme order block")
    poi_tf = p.get("poi_tf") or "H4"
    structure_tf = t.get("structure_tf") or "H4"
    zone_path = (f"{tfname.get(structure_tf, '4H')} structure → {poi_tf} POI"
                 if structure_tf != "H4" else f"{poi_tf} POI")
    where = [f"📍 POI zone: {zone} · {kind_name} · {zone_path}",
             f"Price now: {fmt(ref)}"]
    if p.get("of"):
        nz = p.get("next_zone")
        extra = (f" · next zone: {fmt(nz['bottom'], ref)} - {fmt(nz['top'], ref)}"
                 if nz and step < 10 else "")
        where.append(f"Zone {p['rank']} of {p['of']}{extra}")
    b15 = c.get("entry_block")
    if b15 and step >= 9:
        where.append(f"🎯 New 15m POI ({b15['type']}): {fmt(b15['bottom'], ref)} - {fmt(b15['top'], ref)}")
    if step < 10:
        where.append(f"Next: {next_rule(step, side)}")
        where.append("No entry, stop or take profit yet: they come once price is back in the new 15m POI.")
    # block 3: the trade - only when price is back in the new 15m POI (rule 10)
    trade = []
    pl = r.get("plan")
    if levels_ready(r) and kind == "entry_hit":
        b = c["entry_block"]
        trade = [f"Entry: {fmt(pl['entry'], ref)} (block {fmt(b['bottom'], ref)} - {fmt(b['top'], ref)})",
                 f"Stop loss: {fmt(pl['stop'], ref)} (with room past the sweep and the spread)",
                 f"Take profit (exit): {fmt(pl['tp'], ref)}",
                 f"Draw on liquidity: {fmt(pl['t2'], ref)}",
                 f"Reward: 1:{pl['rr_tp']} (1:{pl['rr2']} to the draw)",
                 f"Cancel if a candle body closes past {fmt(pl['invalidation'], ref)}"]
        if pl.get("stop_zone") is not None and pl.get("rr_zone"):
            trade.append(f"Safer stop covering the whole zone: {fmt(pl['stop_zone'], ref)} "
                         f"(reward 1:{pl['rr_zone']})")
        if pl.get("weak"):
            trade.append(f"⚠️ Reward under your 1:{pl.get('min_rr', 3)} minimum, skip it")
        ll = lot_line(r, pl["entry"], pl["stop"])
        if ll:
            trade.append(ll)
    # block 4: chart check
    check = []
    v = r.get("vision")
    if v:
        icon = {"take": "👁✅", "wait": "👁⏳", "skip": "👁⛔"}[v["verdict"]]
        check.append(f"{icon} Chart check: {v['verdict'].upper()} - {v['summary']}")
        if r.get("lessons_used"):
            n = r["lessons_used"]
            check.append(f"📚 Checked against {n} lesson{'s' if n > 1 else ''} you taught me")
        check += [f"   • {prob}" for prob in v.get("problems", [])[:2]]
        if v["verdict"] != "take" and step >= 4:
            # the bot isn't sure: it asks you, and your answer becomes a lesson
            check.append("🤔 My rules and my chart check don't agree here. Is this the order block "
                         "you'd pick? Swipe-reply with your chart and tell me, and I'll learn it.")
    # block 5: warnings, short
    notes = []
    if step == 6 and (r.get("conf") or {}).get("sweep_path") == "bos_origin":
        notes.append("✅ BOS-origin swing was swept after POI mitigation and price closed back inside the OB; the validation step was skipped and the bot is checking for failure to swing")
    if p.get("fvg_merged"):
        notes.append("ℹ️ Refined to the 1H order block and merged with a nearby small 1H FVG")
    liq = r.get("liquidity") or {}
    target = liq.get("next_target")
    if target:
        notes.append(f"💧 Next liquidity: {target['pool_side']} at {fmt(target['level'], ref)} "
                     f"({target['kind']}, {target['timeframe']}) — {target['likelihood']} likelihood")
        ev = target["evidence"]
        notes.append("Evidence: Daily " + ("supports" if ev["daily_context_supports"] else "does not support") +
                     "; structure " + ("supports" if ev["structure_supports"] else "does not support") +
                     "; recent delivery " + ("supports" if ev["recent_delivery_supports"] else "does not support") +
                     ("; opposing break/displacement present" if ev["opposing_structure_or_displacement"] else "") +
                     ("; a nearer internal pool comes first" if ev["internal_pool_before_this_target"] else ""))
        if target.get("invalidation_level") is not None:
            notes.append(f"Target invalidation: structure fails beyond {fmt(target['invalidation_level'], ref)}")
        notes.append("Confirmation: first mitigation, its sweep, 15M failure to swing, 15M CISD, then price back in the new 15M POI; a sweep alone is not an entry")
    elif liq:
        notes.append("💧 No clear high/moderate next liquidity target; the directional read is mixed or weak")
    ps = liq.get("poi_sweep")
    if ps:
        evidence = "; ".join(ps.get("evidence") or []) or "insufficient evidence"
        notes.append(f"POI BOS-origin sweep: {ps['likelihood']} likelihood · {evidence}")
        if ps.get("state") == "swept_origin_and_closed_back_inside_ob":
            notes.append(f"✅ POI sweep observed: BOS-origin {ps['pool_side']} at "
                         f"{fmt(ps['origin_level'], ref)} was taken and price closed back inside the OB; "
                         f"{ps.get('post_sweep_read') or 'reversal is not confirmed'}")
        elif ps.get("state") == "origin_taken_without_close_back_inside_ob":
            notes.append(f"⚠️ BOS-origin level {fmt(ps['origin_level'], ref)} was taken without a close back inside the OB; no reversal confirmation")
        elif ps.get("state") == "in_ob_waiting_for_origin_sweep":
            notes.append(f"👀 In the OB; watching for a sweep of the BOS-origin {ps['pool_side']} at "
                         f"{fmt(ps['origin_level'], ref)} and a close back inside")
        elif ps.get("state") == "price_inside_ob_candle_unconfirmed":
            notes.append("👀 Current price is inside the OB; waiting for the 15M candle to close before confirming entry")
        elif ps.get("state") == "visited_ob_without_origin_sweep":
            notes.append(f"ℹ️ POI was visited, but the BOS-origin {ps['pool_side']} at "
                         f"{fmt(ps['origin_level'], ref)} has not been swept")
        if ps.get("required_confirmation"):
            notes.append("Required confirmation: " + ps["required_confirmation"])
    if p.get("swept_liquidity"):
        notes.append("💪 Strong order block: it swept liquidity")
    if p.get("watch_fvg") and step < 8:
        g0, g1 = sorted(p["watch_fvg"])
        notes.append(f"👀 Big fair value gap at {fmt(g0, ref)} - {fmt(g1, ref)}: watch for a reaction "
                     f"there. Your entry zone stays the order block.")
    if p.get("secondary"):
        notes.append(f"ℹ️ No order block to watch, so this is a {p.get('kind', 'supply/demand zone')}")
    if p.get("broken_before"):
        k = p["broken_before"]
        notes.append(f"ℹ️ Price broke through {k} nearer zone{'s' if k > 1 else ''} with no confirmation")
    if structure_tf in ("H6", "H8"):
        notes.append(f"ℹ️ 4H structure was unclear; using {tfname[structure_tf]} for structure. POI remains {poi_tf}.")
    if (r.get("conf") or {}).get("tf") == "M30":
        notes.append("ℹ️ The sweep showed on the 30-minute chart")
    for sn in r.get("side_notes") or []:
        notes.append("ℹ️ " + sn)
    if c.get("type") == "accumulation":
        notes.append("📦 Accumulation entry: price went sideways in the zone on the 1-hour, "
                     "then broke out your way. Stop sits past the whole sideways range")
    if p.get("tapped_before"):
        notes.append("⚠️ Price already used this zone once, so it's weaker")
    if t.get("choch_against"):
        notes.append("⚠️ One break against the trend on the big chart: could be a trap")
    # block 6: background in one or two lines
    bg = []
    daily = t.get("daily_direction") or "unclear"
    structure = t.get("structure") or "unclear"
    structure_tf = t.get("structure_tf") or t.get("zone_tf") or "H4"
    alignment = "aligned" if t.get("aligned") else "not aligned / unclear"
    tline = f"Daily last leg: {daily} · {structure_tf} structure: {structure} ({alignment})"
    if p.get("range_high") is not None:
        half = "premium" if side == "sell" else "discount"
        tline += (f" · Trading range: {fmt(p['range_low'], ref)} - {fmt(p['range_high'], ref)}, "
                  f"zone in the {half}{' (extreme)' if p.get('extreme') else ''}")
    bg.append(tline)
    if t.get("source"):
        bg.append(f"Prices from {t['source']}")

    blocks = [top, where, trade, check, notes, bg, [DISCLAIMER]]
    full = "\n\n".join("\n".join(x) for x in blocks if x)
    short = "\n".join(top[:1] + where[:2] + (trade[:3] if trade else where[2:3]))
    return full, short


def _status_line(r):
    """Two short lines for one market."""
    side = _side(r)
    ref = r["price"]
    p, step = r["poi"], r["conf"]["step"]
    zone = f"{fmt(p['bottom'], ref)} - {fmt(p['top'], ref)}"
    if step >= 10 and levels_ready(r):
        return f"🟢 {r['name']} {side.upper()} · READY, price is back in the 15m POI\nZone {zone}"
    if step >= 9:
        b = r["conf"].get("entry_block") or {}
        poi15 = f" · 15m POI {fmt(b['bottom'], ref)} - {fmt(b['top'], ref)}" if b else ""
        return (f"🟠 {r['name']} {side.upper()} · waiting for price to come back to the new 15m POI\n"
                f"Zone {zone}{poi15}")
    icon = "🟠" if step >= 7 else "🟡" if step >= 4 else "⏳"
    strong = " · 💪 swept liquidity" if p.get("swept_liquidity") else ""
    line = (f"{icon} {r['name']} {side.upper()} · {rules_passed(step)} of {TOTAL} rules{strong}\n"
            f"Zone {zone} · next: {next_rule(step, side)}")
    if step == 6 and r["conf"].get("sweep_path") == "bos_origin":
        line += "\nBOS-origin sweep route: first-mitigation validation skipped; waiting for failure to swing"
    if p.get("watch_fvg"):
        g0, g1 = sorted(p["watch_fvg"])
        line += f"\nWatch the big gap {fmt(g0, ref)} - {fmt(g1, ref)} for a reaction"
    return line


def daily_structure_aligned(r):
    """Confluence label only; this is not a measured trade probability."""
    return bool(r["trend"].get("aligned"))


def high_probability(r):
    """Backward-compatible name for the Daily/structure alignment filter."""
    return daily_structure_aligned(r)


def watch_lists(results):
    """(high probability setups, worth watching) - both valid, live setups only."""
    live = [r for r in results if "conf" in r and r.get("valid") and r["status"] != "SKIP"
            and not r["poi"]["dead"]]
    live.sort(key=lambda r: (-r["conf"]["step"], not r["poi"].get("swept_liquidity")))
    hp = [r for r in live if daily_structure_aligned(r)]
    watch = [r for r in live if not daily_structure_aligned(r) and r["conf"]["step"] >= 2]
    return hp, watch


def summary(results, unresolved, tz="Africa/Lagos"):
    hp, watch = watch_lists(results)
    closed_mk = [r["name"] for r in results if r.get("status") == "market closed"]
    out = [f"📊 Setup Guard · {now_local(tz)}"]
    out.append("✅ DAILY + STRUCTURE ALIGNED\n\n" + ("\n\n".join(_status_line(r) for r in hp)
                                          if hp else "None right now."))
    if watch:
        out.append("👀 WORTH WATCHING (not ready yet)\n\n" + "\n\n".join(_status_line(r) for r in watch[:8]))
    others = len({r["name"] for r in results}) - len({r["name"] for r in hp + watch}) - len(closed_mk)
    tail = []
    if others > 0:
        tail.append(f"{others} other market{'s' if others != 1 else ''}: nothing worth your time.")
    if closed_mk:
        tail.append(f"😴 Closed: {', '.join(closed_mk)}")
    if unresolved:
        tail.append("Not watched: " + ", ".join(unresolved))
    if tail:
        out.append("\n".join(tail))
    out.append(DISCLAIMER)
    return "\n\n".join(out)


def watch_digest(results):
    """The short 'worth watching' message: pairs with a valid zone that aren't
    high probability or ready yet. Returns (text, signature) or (None, '')."""
    _, watch = watch_lists(results)
    watch = [r for r in watch if r["conf"]["step"] < 9][:8]
    if not watch:
        return None, ""
    sig = "|".join(sorted(f"{r['name']}:{r['direction']}:{r['conf']['step']}" for r in watch))
    text = ("👀 Worth watching (not ready yet)\n\n" + "\n\n".join(_status_line(r) for r in watch)
            + "\n\nDaily direction and structure do not align yet. These are watch-only, not entry signals.")
    return text, sig


async def run(test=False):
    with open(os.path.join(ROOT, "config.yml")) as f:
        cfg = yaml.safe_load(f)
    state = load_state()
    sent_list = list(state["sent"])
    sent = set(sent_list)
    cmds, state["tg_offset"] = notify.telegram_commands(state.get("tg_offset", 0))
    want_status = test or any(c in ("status", "/status", "check", "scan") for c in cmds)

    results, unresolved = [], []
    src = cfg.get("data_source") or "oanda"
    mt5 = make_feed(cfg.get("mt5")) if src == "mt5" else None
    oanda = OandaFeed() if src in ("mt5", "oanda") else None
    async with Feed() as feed:
        active = await feed.symbols()
        for wanted in cfg["markets"]:
            code, _ = resolve(wanted, active)
            if not code and not (oanda and oanda.ready and instrument(wanted)) \
                    and not (mt5 and broker_symbol(wanted, cfg.get("mt5") or {})):
                unresolved.append(wanted)
                continue
            try:
                results += await scan_market(feed, code, wanted, cfg, oanda, mt5)
            except Exception as e:  # one bad market must not stop the rest
                results.append({"name": wanted, "status": "error", "reason": str(e)[:120]})

    tz = "Africa/Lagos"
    out = Outbox(cfg, state)
    out.flush()

    # lot size: contract details per market, with live USD rates from this scan
    rates = usd_rates({r["name"]: r["price"] for r in results if r.get("price")})
    for r in results:
        if "conf" in r:
            r["spec"] = spec_for(r["name"], cfg.get("contract_specs") or {}, rates)
            if r["spec"] is not None and r.get("spread") and not r["spec"].get("spread"):
                r["spec"]["spread"] = r["spread"]
            r["account"] = cfg["account"]

    # journal: follow the trades that triggered, tell you when they win or lose
    jcfg = cfg.get("journal") or {}
    if jcfg.get("enabled", True):
        finished = journal.update(state, {r["name"]: r["m15"] for r in results if "m15" in r})
        for t in finished:
            if t["status"] in ("win", "loss") or jcfg.get("tell_missed"):
                out.send(journal.result_message(t, fmt))

    # daily loss limit: after N losses today, stop for the day
    limit = cfg.get("daily_loss_limit") or 0
    today = str(pd.Timestamp.now(tz=tz).date())
    stopped = bool(limit) and journal.losses_today(state, tz) >= limit
    if stopped and state.get("stop_day") != today:
        if out.send(f"🛑 {limit} losing trades today. Stop for today, Bestie. "
                    f"READY alerts are paused until tomorrow; the bot keeps watching."):
            state["stop_day"] = today

    if unresolved and not state.get("unresolved_reported"):
        if notify.send("ℹ️ These markets are not on the free Deriv feed, so they are not watched: "
                       + ", ".join(unresolved)):
            state["unresolved_reported"] = True

    counts = state.setdefault("alert_counts", {})
    cap = int(cfg.get("max_repeat_alerts", MAX_REPEATS))
    for r in results:
        if "conf" not in r:
            continue
        key = zone_key(r)
        if r["poi"]["dead"] or not r["valid"]:
            if any(s.startswith(key + "|") for s in sent) and f"{key}|invalidated" not in sent \
                    and cfg["alerts"].get("invalidated") and r["poi"]["dead"]:
                full, short = message(r, "invalidated")
                if out.send(full, short):
                    sent.add(f"{key}|invalidated"); sent_list.append(f"{key}|invalidated")
            continue
        kind = alert_for(r)
        left = repeats_left(counts, key, kind, r["conf"]["step"], cap)
        if cfg.get("alerts_high_probability_only", True) and not daily_structure_aligned(r):
            continue  # legacy setting: only Daily/structure-aligned setups get their own alert
        visit = r["conf"].get("t0", "")
        tag = f"{key}|{kind}|{visit}"
        if not kind or tag in sent or not cfg["alerts"].get(kind):
            continue
        if not left:
            continue  # already told you this 3 times while price sits in the zone
        if stopped and kind in ("cisd", "ready", "entry_hit"):
            continue  # daily loss limit hit: no new trades today
        vcfg = cfg.get("vision") or {}
        if vcfg.get("enabled") and kind in (vcfg.get("check_on") or ["cisd", "ready"]):
            try:
                from .vision import review
                from . import lessons
                taught = lessons.for_market(lessons.load(cfg), r["name"])
                r["lessons_used"] = len(taught)
                r["vision"] = review(r["name"], r["direction"], r["frames"], r["poi"], r.get("plan"),
                                     r["trend"], tempfile.gettempdir(),
                                     provider=vcfg.get("provider"), gemini_model=vcfg.get("gemini_model"),
                                     lessons=taught)
            except Exception as e:  # the chart check must never stop an alert
                print("chart check error:", e)
                r["vision"] = None
            if r["vision"] and r["vision"]["verdict"] == "skip" and vcfg.get("hold_if_skip"):
                print(f"chart check held back {tag}: {r['vision']['summary']}")
                sent.add(tag); sent_list.append(tag)
                continue
        photo = None
        try:  # every alert gets the bot's marked-up 4H + 1H chart
            from . import markup
            photo = markup.draw(r, os.path.join(tempfile.gettempdir(), markup.safe_name(r["name"]) + ".png"))
        except Exception as e:
            print("chart error:", e)
        full, short = message(r, kind)
        if out.send(full, short, photo):  # only remember alerts that really reached you
            sent.add(tag); sent_list.append(tag)
            count_alert(counts, key, kind)
            journal.log_alert(state, r["name"], r["direction"], kind)
            if kind == "entry_hit" and levels_ready(r):
                journal.add_trade(state, r)

    # one short 'worth watching' list, when it changes (at most every 2 hours)
    if cfg.get("worth_watching", True):
        text, sig = watch_digest(results)
        last = pd.Timestamp(state.get("watch_at") or "2000-01-01", tz="UTC")
        if text and sig != state.get("watch_sig") and \
                pd.Timestamp.now(tz="UTC") - last >= pd.Timedelta(hours=2):
            if out.send(text):
                state["watch_sig"], state["watch_at"] = sig, str(pd.Timestamp.now(tz="UTC"))

    # weekly journal summary (Sunday evening), or any time you send "journal"
    week = journal.week_id(tz)
    local = pd.Timestamp.now(tz=tz)
    if jcfg.get("enabled", True) and (
            any(c in ("journal", "/journal", "week", "/week") for c in cmds)
            or (local.weekday() == 6 and local.hour >= 18 and state.get("weekly_sent") != week)):
        if notify.telegram(journal.weekly_summary(state, tz)) and local.weekday() == 6:
            state["weekly_sent"] = week
    try:
        journal.write_csv(state, os.path.join(ROOT, "journal.csv"))
        from . import snapshot  # for the Telegram chat bot
        snapshot.write(os.path.join(ROOT, "latest.json"), results, summary(results, unresolved))
        publish_charts(results, os.path.join(ROOT, "charts_out"))
    except Exception as e:  # never let these files stop a scan
        print("journal/snapshot file error:", e)

    if want_status:
        text = summary(results, unresolved)
        vcfg = cfg.get("vision") or {}
        if test and vcfg.get("enabled"):
            try:
                from .vision import self_test
                line = self_test(results, tempfile.gettempdir(), vcfg.get("provider"), vcfg.get("gemini_model"))
            except Exception as e:
                line = f"👁 Chart check did NOT work: {type(e).__name__}: {str(e)[:100]}"
            print(line)
            text += "\n\n" + line
        notify.telegram(text)
        print(text)

    state["sent"] = sent_list
    save_state(state)


def main():
    asyncio.run(run(test="--test" in sys.argv))


if __name__ == "__main__":
    main()

