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
from .confirm import confirm
from .wording import TOTAL, next_rule, now_local, rules_passed, zone_problems
from .data import Feed, resolve
from .plan import build_plan, estimate_rr, planned_levels  # noqa: F401
from .mt5feed import broker_symbol, make_feed
from .oanda import OandaFeed, instrument
from .poi import check_manual_zone, find_poi, read_trend

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE_FILE = os.path.join(ROOT, "state.json")
COUNTS = {"D1": 150, "H4": 300, "H1": 400, "M15": 400}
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
    return {9: "READY", 10: "READY - IN ENTRY"}.get(step, "NEARLY READY" if step in (7, 8) else "WAIT")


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
    price = float(m15_all["close"].iloc[-1])

    trend = read_trend(d1, h4)
    trend["source"] = source
    results = []
    zones = []
    if trend["bias"] and not trend["choppy"]:
        p = find_poi(trend["direction"], d1, h4, h1)
        if p:
            p["source"] = "auto"
            zones.append((trend["direction"], p))
    for z in (cfg.get("manual_zones") or {}).get(name, []):
        mz = check_manual_zone(z["direction"], z, h4)
        auto = find_poi(z["direction"], d1, h4, h1)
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
        return [{"name": name, "status": "SKIP", "reason": reason, "trend": trend, "price": price}]

    for direction, poi in zones:
        conf = confirm(direction, m15, poi) if not poi["dead"] else {"step": 0, "notes": []}
        r = {"name": name, "code": code or name, "direction": direction, "trend": trend, "poi": poi,
             "conf": conf, "price": price, "m15": m15_all,
             "frames": {"D1": d1, "H4": h4, "H1": h1, "M15": m15_all}}
        failed = [k for k, ok in poi["checks"].items() if not ok]
        r["valid"] = poi["valid"] and not poi["dead"]
        r["status"] = "SKIP" if not r["valid"] else verdict(conf["step"])
        if poi["dead"]:
            r["reason"] = "the zone broke (a 4-hour candle closed through it)"
        elif failed:
            r["reason"] = "zone isn't valid: " + zone_problems(poi["checks"])
        elif cfg.get("only_high_probability") and trend.get("trend") and not trend.get("aligned"):
            r["valid"], r["status"] = False, "SKIP"
            r["reason"] = "low probability: structure and trend disagree"
        if conf["step"] >= 9:
            spec = (cfg.get("contract_specs") or {}).get(name, {})
            r["plan"] = build_plan(direction, conf, poi, h4, spec, cfg["account"],
                                   cfg.get("min_reward_risk", 3))
            if r["plan"]["weak"]:  # your smallest reward is 3x the risk: no READY under that
                r["valid"], r["status"] = False, "SKIP"
                r["reason"] = (f"reward to the take profit is {r['plan']['rr_tp']}x the risk, "
                               f"under your {r['plan']['min_rr']}x minimum")
        results.append(r)
    return results


def zone_key(r):
    p = r["poi"]
    return f"{r['name']}|{r['direction']}|{p['top']:.5f}|{p['bottom']:.5f}"


def alert_for(r):
    step = r["conf"]["step"]
    return {2: "new_zone", 3: "approaching", 4: "in_zone", 5: "sweep", 6: "sweep", 7: "sweep",
            8: "cisd", 9: "ready", 10: "entry_hit"}.get(step)


def _side(r):
    return r["direction"].lower()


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

    if kind in ("ready", "entry_hit"):
        title = (f"{head} {r['name']} {side.upper()} - READY, all 9 rules passed"
                 if kind == "ready" else
                 f"{head} {r['name']} {side.upper()} - price is at your entry now")
    elif kind == "new_zone":
        title = f"{head} {r['name']} {side.upper()} - new zone found, waiting for price to come to it"
    else:
        title = f"{head} {r['name']} {side.upper()} - {passed} of {TOTAL} rules passed"

    lines = [title]
    if step < 9:
        lines.append(f"Waiting for: {next_rule(step, side)}")
    lines.append(f"📍 POI zone (price must come here first): {zone} | Price now: {fmt(ref)}")
    if step < 9:
        h4 = (r.get("frames") or {}).get("H4")
        spread = ((r.get("spec") or {}).get("spread")) or 0
        pv = planned_levels(r["direction"], p, h4, spread)
        if pv:
            stop_where = "above" if side == "sell" else "below"
            lines += [f"Entry zone: {zone} (exact entry comes after the 15-min confirmation)",
                      f"Stop loss: {fmt(pv['stop'], ref)} (just {stop_where} the zone, planned)"]
            if pv["tp"] is not None:
                lines.append(f"Take profit (exit): {fmt(pv['tp'], ref)} "
                             f"(last level before the draw on liquidity, planned)")
            if pv["draw"] is not None:
                lines.append(f"Draw on liquidity: {fmt(pv['draw'], ref)}")
            if pv["rr_tp"]:
                lines.append(f"Reward: about 1:{pv['rr_tp']} (planned)")
    lines.append(f"Trend: {t.get('bias') or '?'}"
                 f" on the {'daily' if t.get('tf') == 'D1' else '4-hour' if t.get('tf') == 'H4' else t.get('tf')} chart")
    if p.get("tapped_before"):
        lines.append("⚠️ Price already used this zone once, so it's weaker")
    if t.get("choch_against"):
        lines.append("⚠️ One break against the trend on the big chart - could be a trap or a turn")
    if t.get("trend"):
        if t.get("aligned"):
            lines.append(f"✅ High probability: trend and structure both point {t['trend']}")
        else:
            lines.append(f"⚠️ Low probability: structure is {t.get('structure')} but the trend is "
                         f"{t['trend']} (Varis still trades these, but they lose more often)")
    if p.get("range_high") is not None:
        side_half = "premium (top half)" if side == "sell" else "discount (bottom half)"
        star = " - at the extreme, best price" if p.get("extreme") else ""
        lines.append(f"Trading range: {fmt(p['range_low'], ref)} - {fmt(p['range_high'], ref)}, "
                     f"zone is in the {side_half}{star}")
    v = r.get("vision")
    if v:
        icon = {"take": "👁✅", "wait": "👁⏳", "skip": "👁⛔"}[v["verdict"]]
        lines.append(f"{icon} Chart check ({v.get('by', 'AI')} looked at the charts): "
                     f"{v['verdict'].upper()} - {v['summary']}")
        for prob in v.get("problems", [])[:3]:
            lines.append(f"   • {prob}")
    if t.get("source"):
        lines.append(f"Prices from {t['source']}")

    pl = r.get("plan")
    if pl and kind in ("ready", "entry_hit"):
        b = c["entry_block"]
        lines += ["",
                  f"Entry: {fmt(pl['entry'], ref)}",
                  f"Entry zone: {fmt(b['bottom'], ref)} - {fmt(b['top'], ref)} (the 15-min entry block)",
                  f"Stop loss: {fmt(pl['stop'], ref)} (tighter option {fmt(pl['stop_tight'], ref)})",
                  f"Take profit (exit): {fmt(pl['tp'], ref)} (last level before the draw on liquidity)",
                  f"Draw on liquidity: {fmt(pl['t2'], ref)}",
                  f"Reward: 1:{pl['rr_tp']} (1:{pl['rr2']} if you hold to the draw)",
                  f"Cancel if a 15-min candle body closes beyond {fmt(pl['invalidation'], ref)}"]
        if pl.get("weak"):
            lines.append(f"⚠️ Reward is under {pl.get('min_rr', 3)}x the risk - under your minimum, skip it")
        if pl.get("risk_warning"):
            lines.append("⚠️ " + pl["risk_warning"])
        elif pl.get("lot"):
            lines.append(f"Lot size {pl['lot']} = about ${pl['risk_money']} at risk")

    full = "\n".join(lines + [DISCLAIMER])
    short = "\n".join(lines[:3])
    return full, short


def _status_line(r):
    side = _side(r)
    ref = r["price"]
    p, step = r["poi"], r["conf"]["step"]
    zone = f"{fmt(p['bottom'], ref)} - {fmt(p['top'], ref)}"
    if r["status"] == "SKIP":
        why = r.get("reason") or "doesn't pass the rules"
        return f"⛔ {r['name']} {side.upper()}: skip - {why}"
    passed = rules_passed(step)
    if step >= 10:
        return f"🔵 {r['name']} {side.upper()}: READY, price is at the entry now (zone {zone})"
    if step >= 9:
        return f"🟢 {r['name']} {side.upper()}: READY, all 9 rules passed (zone {zone})"
    icon = "🟠" if step >= 7 else "🟡" if step >= 4 else "⏳"
    return (f"{icon} {r['name']} {side.upper()}: {passed} of {TOTAL} rules passed\n"
            f"    Waiting for: {next_rule(step, side)}\n"
            f"    Zone {zone} | price now {fmt(ref)}")


def summary(results, unresolved, tz="Africa/Lagos"):
    with_setup = [r for r in results if "conf" in r]
    order = lambda r: (0 if r["status"] != "SKIP" else 1, -r["conf"]["step"])
    active = sorted([r for r in with_setup if r["status"] != "SKIP"], key=order)
    skipped = [r for r in with_setup if r["status"] == "SKIP"]
    closed_mk = [r["name"] for r in results if r.get("status") == "market closed"]
    no_setup = [r for r in results if "conf" not in r and r.get("status") != "market closed"]

    out = [f"📊 Setup Guard - {now_local(tz)}", ""]
    if active:
        out.append("WATCHING (best first):")
        out += [_status_line(r) for r in active]
    else:
        out.append("No setups in progress right now.")
    if skipped:
        out += ["", "SKIPPED:"] + [_status_line(r) for r in skipped]
    if no_setup:
        out += ["", "NO SETUP: " + ", ".join(
            r["name"] + (f" ({r['reason']})" if r.get("reason") else "") for r in no_setup)]
    if closed_mk:
        out += ["", f"😴 Closed right now ({len(closed_mk)}): " + ", ".join(closed_mk)]
    if unresolved:
        out += ["", "Not watched (not on Deriv's free feed): " + ", ".join(unresolved)]
    out += ["", DISCLAIMER]
    return "\n".join(out)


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

    if unresolved and not state.get("unresolved_reported"):
        if notify.send("ℹ️ These markets are not on the free Deriv feed, so they are not watched: "
                       + ", ".join(unresolved)):
            state["unresolved_reported"] = True

    for r in results:
        if "conf" not in r:
            continue
        key = zone_key(r)
        if r["poi"]["dead"] or not r["valid"]:
            if any(s.startswith(key + "|") for s in sent) and f"{key}|invalidated" not in sent \
                    and cfg["alerts"].get("invalidated") and r["poi"]["dead"]:
                full, short = message(r, "invalidated")
                if notify.send(full, short):
                    sent.add(f"{key}|invalidated"); sent_list.append(f"{key}|invalidated")
            continue
        kind = alert_for(r)
        visit = r["conf"].get("t0", "")
        tag = f"{key}|{kind}|{visit}"
        if not kind or tag in sent or not cfg["alerts"].get(kind):
            continue
        vcfg = cfg.get("vision") or {}
        if vcfg.get("enabled") and kind in (vcfg.get("check_on") or ["cisd", "ready"]):
            try:
                from .vision import review
                r["vision"] = review(r["name"], r["direction"], r["frames"], r["poi"], r.get("plan"),
                                     r["trend"], tempfile.gettempdir(),
                                     provider=vcfg.get("provider"), gemini_model=vcfg.get("gemini_model"))
            except Exception as e:  # the chart check must never stop an alert
                print("chart check error:", e)
                r["vision"] = None
            if r["vision"] and r["vision"]["verdict"] == "skip" and vcfg.get("hold_if_skip"):
                print(f"chart check held back {tag}: {r['vision']['summary']}")
                sent.add(tag); sent_list.append(tag)
                continue
        photo = None
        if kind in ("ready", "entry_hit"):
            try:
                from .chart import draw
                photo = draw(r["m15"], r["name"], r["poi"], r["conf"], r.get("plan"),
                             os.path.join(tempfile.gettempdir(), f"{r['code']}.png"))
            except Exception as e:
                print("chart error:", e)
        full, short = message(r, kind)
        if notify.send(full, short, photo):  # only remember alerts that really reached you
            sent.add(tag); sent_list.append(tag)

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
