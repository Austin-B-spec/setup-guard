"""Prices from YOUR MetaTrader 5 account - whichever broker you're logged into.

IC Markets today, Exness or Goat Funded Trader tomorrow: change the login and
the broker name in config.yml, the bot follows.
Candles then match your MT5 chart exactly (same broker prices, same candle
times), because they ARE your broker's candles.

Two ways to reach your MT5 account:

1. "metaapi" (for the GitHub robot, laptop can be off)
   MetaApi.cloud logs into your MT5 account in the cloud and hands the bot
   your broker's candles. Secrets: METAAPI_TOKEN, METAAPI_ACCOUNT_ID
   (and METAAPI_REGION if your account isn't in new-york).
   To switch broker: add the new MT5 login on MetaApi and change
   METAAPI_ACCOUNT_ID. No code change.

2. "terminal" (when the guard runs on a Windows PC or VPS with MT5 open)
   Uses the official MetaTrader5 Python package, which reads from whatever
   account the MT5 app on that computer is logged into. Only works on Windows.

Broker symbol names differ (Exness adds "m": XAUUSDm; indices have their own
names), so config.yml -> mt5 -> symbol_suffix / symbol_map sets them.
"""
import os
import re

import pandas as pd
import requests

TF_METAAPI = {"D1": "1d", "H4": "4h", "H1": "1h", "M15": "15m"}


def _norm(s):
    return re.sub(r"[^a-z0-9]", "", s.lower())


def broker_settings(mt5cfg: dict) -> dict:
    """The symbol settings of the broker picked in config.yml (mt5 -> broker),
    from the presets under mt5 -> brokers. Top-level symbol_suffix/symbol_map
    still work and win."""
    preset = dict(((mt5cfg.get("brokers") or {}).get(mt5cfg.get("broker")) or {}))
    for k in ("symbol_suffix", "symbol_map"):
        if k in mt5cfg:
            preset[k] = mt5cfg[k]
    return preset


def broker_symbol(name: str, mt5cfg: dict):
    """Your name for a market -> the symbol on your broker's MT5.
    symbol_map wins; otherwise 6-letter pairs/metals get the suffix added.
    Returns None when we can't tell (add it to symbol_map)."""
    mt5cfg = broker_settings(mt5cfg)
    smap = mt5cfg.get("symbol_map") or {}
    if name in smap:
        return smap[name] or None
    plain = re.sub(r"[^A-Z]", "", name.upper())
    if len(plain) == 6 and not re.search(r"\d", name):
        return plain + (mt5cfg.get("symbol_suffix") or "")
    return None


class MetaApiFeed:
    def __init__(self, token=None, account=None, region=None):
        self.token = token or os.getenv("METAAPI_TOKEN", "")
        self.account = account or os.getenv("METAAPI_ACCOUNT_ID", "")
        region = region or os.getenv("METAAPI_REGION", "new-york")
        self.host = f"https://mt-market-data-client-api-v1.{region}.agiliumtrade.ai"

    @property
    def ready(self):
        return bool(self.token and self.account)

    def candles(self, symbol: str, tf: str, count: int) -> pd.DataFrame:
        r = requests.get(
            f"{self.host}/users/current/accounts/{self.account}/historical-market-data/"
            f"symbols/{symbol}/timeframes/{TF_METAAPI[tf]}/candles",
            headers={"auth-token": self.token, "Accept": "application/json"},
            params={"limit": min(count, 1000)}, timeout=60)
        r.raise_for_status()
        df = pd.DataFrame(r.json(), columns=None)
        if df.empty:
            return pd.DataFrame(columns=["time", "open", "high", "low", "close"])
        df["time"] = pd.to_datetime(df["time"], utc=True)
        for col in ("open", "high", "low", "close"):
            df[col] = df[col].astype(float)
        return df[["time", "open", "high", "low", "close"]].sort_values("time").reset_index(drop=True)


class TerminalFeed:
    """Reads the MT5 app running on this (Windows) computer."""

    def __init__(self):
        self.mt5 = None
        try:
            import MetaTrader5 as mt5  # Windows only
            if mt5.initialize():
                self.mt5 = mt5
        except Exception as e:
            print("MT5 terminal not available:", e)

    @property
    def ready(self):
        return self.mt5 is not None

    def candles(self, symbol: str, tf: str, count: int) -> pd.DataFrame:
        m = self.mt5
        tfs = {"D1": m.TIMEFRAME_D1, "H4": m.TIMEFRAME_H4, "H1": m.TIMEFRAME_H1, "M15": m.TIMEFRAME_M15}
        m.symbol_select(symbol, True)
        rates = m.copy_rates_from_pos(symbol, tfs[tf], 0, count)
        if rates is None or len(rates) == 0:
            raise RuntimeError(f"MT5 has no candles for {symbol}: {m.last_error()}")
        df = pd.DataFrame(rates)
        df["time"] = pd.to_datetime(df["time"], unit="s", utc=True)  # broker server time
        return df[["time", "open", "high", "low", "close"]].astype(
            {"open": float, "high": float, "low": float, "close": float})


def make_feed(mt5cfg: dict):
    """The MT5 feed set in config.yml, or None when it isn't set up yet."""
    if not mt5cfg or not mt5cfg.get("enabled"):
        return None
    feed = TerminalFeed() if mt5cfg.get("connect") == "terminal" else MetaApiFeed()
    return feed if feed.ready else None
