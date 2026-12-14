"""Trade journal: every alert is logged, and every setup that reaches READY is
followed on later scans until it wins (take profit first) or loses (stop loss
first). A weekly Telegram summary gives the win rate. Also: a daily loss limit.

Stored in state.json ("journal", "alert_log") and written to journal.csv so
you can read it on GitHub.
"""
import csv
import os
from datetime import datetime, timedelta, timezone

import pandas as pd

WAIT_HOURS = 48  # a READY setup that never fills in 2 days is "missed"


def _now():
    return datetime.now(timezone.utc)


def log_alert(state, name, direction, kind, when=None):
    log = state.setdefault("alert_log", [])
    log.append({"time": (when or _now()).isoformat(timespec="minutes"), "market": name,
                "side": direction, "alert": kind})
    state["alert_log"] = log[-500:]


def add_trade(state, r, when=None):
    """Start following a READY setup."""
    pl = r.get("plan") or {}
    if pl.get("entry") is None or pl.get("stop") is None or pl.get("tp") is None:
        return None
    tid = f"{r['name']}|{r['direction']}|{pl['entry']:.5f}|{pl['stop']:.5f}"
    trades = state.setdefault("journal", [])
    if any(t["id"] == tid for t in trades):
        return None
    t = {"id": tid, "market": r["name"], "side": r["direction"],
         "opened": (when or _now()).isoformat(timespec="minutes"),
         "entry": pl["entry"], "stop": pl["stop"], "tp": pl["tp"],
         "reward": pl.get("rr_tp"), "status": "waiting", "filled": None,
         "closed": None, "result_r": None}
    trades.append(t)
    return t


def _walk(t, m15):
    """Move one trade forward through new 15-min candles. Returns the new
    status if it changed to win/loss/missed."""
    sell = t["side"] == "sell"
    start = pd.Timestamp(t["filled"] or t["opened"])
    if start.tzinfo is None:
        start = start.tz_localize("UTC")
    bars = m15[m15["time"] > start]
    for _, b in bars.iterrows():
        hi, lo, at = float(b["high"]), float(b["low"]), b["time"]
        if t["status"] == "waiting":
            hit_tp = lo <= t["tp"] if sell else hi >= t["tp"]
            filled = hi >= t["entry"] if sell else lo <= t["entry"]
            if filled:
                t["status"], t["filled"] = "open", at.isoformat()
                # same candle can also hit stop - judged from the next candles on
                continue
            if hit_tp:  # ran to target without filling the entry
                t["status"], t["closed"] = "missed", at.isoformat()
                return "missed"
        elif t["status"] == "open":
            stop = hi >= t["stop"] if sell else lo <= t["stop"]
            tp = lo <= t["tp"] if sell else hi >= t["tp"]
            if stop:  # stop first when both happen in one candle (the safe count)
                t["status"], t["closed"], t["result_r"] = "loss", at.isoformat(), -1.0
                return "loss"
            if tp:
                t["status"], t["closed"] = "win", at.isoformat()
                t["result_r"] = t.get("reward")
                return "win"
    if t["status"] == "waiting" and _now() - pd.Timestamp(t["opened"]).to_pydatetime().replace(
            tzinfo=timezone.utc) > timedelta(hours=WAIT_HOURS):
        t["status"], t["closed"] = "missed", _now().isoformat(timespec="minutes")
        return "missed"
    return None


def update(state, candles_by_market):
    """Follow every open trade. Returns the trades that just finished."""
    done = []
    for t in state.get("journal", []):
        if t["status"] not in ("waiting", "open"):
            continue
        m15 = candles_by_market.get(t["market"])
        if m15 is None or m15.empty:
            continue
        if _walk(t, m15):
            done.append(t)
    return done


def result_message(t, fmt):
    side = t["side"].upper()
    if t["status"] == "win":
        return (f"✅ WIN: {t['market']} {side} hit take profit {fmt(t['tp'], t['entry'])} "
                f"(+{t.get('result_r') or '?'}R)\nEntry {fmt(t['entry'])}, stop {fmt(t['stop'], t['entry'])}. "
                f"Logged in your journal.")
    if t["status"] == "loss":
        return (f"❌ LOSS: {t['market']} {side} hit the stop loss {fmt(t['stop'], t['entry'])} (-1R)\n"
                f"Entry {fmt(t['entry'])}, take profit was {fmt(t['tp'], t['entry'])}. Logged in your journal.")
    return (f"⏭ MISSED: {t['market']} {side} never reached your entry {fmt(t['entry'])}. "
            f"Not counted as a win or loss.")


def _local_date(iso, tz):
    return pd.Timestamp(iso).tz_convert(tz).date() if pd.Timestamp(iso).tzinfo else \
        pd.Timestamp(iso).tz_localize("UTC").tz_convert(tz).date()


def losses_today(state, tz="Africa/Lagos"):
    today = pd.Timestamp.now(tz=tz).date()
    return sum(1 for t in state.get("journal", [])
               if t["status"] == "loss" and t.get("closed") and _local_date(t["closed"], tz) == today)


def weekly_summary(state, tz="Africa/Lagos", now=None):
    """The last 7 days: alerts, trades, wins, losses, win rate, total R."""
    now = now or _now()
    since = now - timedelta(days=7)
    recent = [t for t in state.get("journal", [])
              if t.get("closed") and pd.Timestamp(t["closed"]).to_pydatetime().replace(tzinfo=timezone.utc)
              >= since]
    wins = [t for t in recent if t["status"] == "win"]
    losses = [t for t in recent if t["status"] == "loss"]
    missed = [t for t in recent if t["status"] == "missed"]
    alerts = [a for a in state.get("alert_log", [])
              if pd.Timestamp(a["time"]).to_pydatetime().replace(tzinfo=timezone.utc) >= since]
    taken = len(wins) + len(losses)
    rate = f"{round(100 * len(wins) / taken)}%" if taken else "-"
    total_r = round(sum(t.get("result_r") or 0 for t in wins + losses), 1)
    lines = ["📒 Your trading week (last 7 days)",
             f"Alerts sent: {len(alerts)}",
             f"Setups that triggered: {taken}  (wins {len(wins)}, losses {len(losses)})",
             f"Win rate: {rate}",
             f"Total: {'+' if total_r >= 0 else ''}{total_r}R  (1R = what you risk per trade)",
             f"Missed (never filled): {len(missed)}"]
    best = max(wins, key=lambda t: t.get("result_r") or 0, default=None)
    if best:
        lines.append(f"Best: {best['market']} {best['side'].upper()} +{best.get('result_r')}R")
    still = [t for t in state.get("journal", []) if t["status"] in ("waiting", "open")]
    if still:
        lines.append(f"Still open: {', '.join(t['market'] + ' ' + t['side'].upper() for t in still)}")
    return "\n".join(lines)


def week_id(tz="Africa/Lagos", now=None):
    t = pd.Timestamp(now or _now()).tz_convert(tz)
    y, w, _ = t.isocalendar()
    return f"{y}-W{w:02d}"


def write_csv(state, path):
    cols = ["opened", "market", "side", "entry", "stop", "tp", "reward", "status",
            "filled", "closed", "result_r"]
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for t in state.get("journal", []):
            w.writerow(t)
