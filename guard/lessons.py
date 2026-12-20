"""Lessons Bestie taught the bot on Telegram.

He swipe-replies to an alert with his own chart and a note; the chat bot
(worker/) turns that into a lesson and keeps it. Each scan reads them once and
the chart check gets the ones for that market, so a setup that repeats an old
mistake is flagged. The key comes from the TELEGRAM_BOT_TOKEN secret.
"""
import hashlib
import os

import requests

_CACHE = None


def _key():
    token = (os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip()
    return hashlib.sha256(b"setup-guard-lessons:" + token.encode()).hexdigest() if token else None


def load(cfg):
    """All lessons, read once per run. Empty list when anything is missing or fails."""
    global _CACHE
    if _CACHE is not None:
        return _CACHE
    # lessons kept in config.yml (from our chats) come first, then the Telegram ones
    _CACHE = [dict(l) for l in (cfg.get("lessons") or []) if isinstance(l, dict) and l.get("rule")]
    url, key = (cfg.get("chat_bot_url") or "").rstrip("/"), _key()
    if not url or not key:
        return _CACHE
    try:
        r = requests.get(url + "/lessons", headers={"X-Setup-Guard-Key": key}, timeout=15)
        if r.ok and isinstance(r.json(), list):
            _CACHE = _CACHE + r.json()
    except Exception as e:  # lessons help; they must never stop a scan
        print("lessons: could not read them:", type(e).__name__)
    return _CACHE


def for_market(lessons, name, limit=8):
    """Lessons for this market plus the ones he gave for any pair, newest last."""
    mine = [l for l in lessons if not l.get("market") or l.get("market") == name]
    return mine[-limit:]


def as_prompt(lessons):
    if not lessons:
        return ""
    lines = [f"- {l.get('market') or 'any pair'}{(' ' + l['tf']) if l.get('tf') else ''}: "
             f"{l.get('rule')}" + (f" (it got wrong: {l['wrong']})" if l.get("wrong") else "")
             for l in lessons]
    return ("Bestie corrected the bot before. Follow his lessons; if this setup repeats one of "
            "these mistakes, say 'skip' and name the lesson:\n" + "\n".join(lines) + "\n")
