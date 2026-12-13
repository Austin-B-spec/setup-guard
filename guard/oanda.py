"""OANDA prices - the same feed your chart on thefreechart.com shows
(symbol OANDA:XAGUSD etc.), so the levels in alerts match what you see.

Needs a free OANDA demo (practice) account and its API token, saved in the
GitHub secret OANDA_API_TOKEN. Markets OANDA doesn't have (Deriv synthetics,
most crypto) still come from Deriv.

Candles use OANDA's own day: a new daily candle opens at 5 PM New York time,
and 4-hour candles line up with it - the same way OANDA charts draw them.
"""
import os
import re

import pandas as pd
import requests

HOSTS = {"practice": "https://api-fxpractice.oanda.com", "live": "https://api-fxtrade.oanda.com"}
GRAN = {"D1": "D", "H4": "H4", "H1": "H1", "M15": "M15"}

# Names you use -> OANDA instrument codes (indices differ from the plain pair rule)
SPECIAL = {
    "us tech 100": "NAS100_USD", "nasdaq": "NAS100_USD",
    "germany 40": "DE30_EUR", "dax": "DE30_EUR",
    "uk 100": "UK100_GBP", "ftse": "UK100_GBP",
    "us 30": "US30_USD", "us30": "US30_USD",
    "dxy": None,  # OANDA has no dollar index
}


def instrument(name: str):
    """'XAGUSD' -> 'XAG_USD', 'GBP/JPY' -> 'GBP_JPY', 'US Tech 100' -> 'NAS100_USD'.
    Returns None when OANDA doesn't carry it (e.g. Volatility 75 Index)."""
    key = name.lower().strip()
    if key in SPECIAL:
        return SPECIAL[key]
    s = re.sub(r"[^A-Z]", "", name.upper())
    if len(s) == 6 and not re.search(r"\d", name):
        if s[:3] in ("BTC", "ETH"):
            return None  # crypto stays on Deriv
        return f"{s[:3]}_{s[3:]}"
    return None


class OandaFeed:
    def __init__(self, token=None, env=None):
        self.token = token or os.getenv("OANDA_API_TOKEN", "")
        self.host = HOSTS.get(env or os.getenv("OANDA_ENV", "practice"), HOSTS["practice"])

    @property
    def ready(self) -> bool:
        return bool(self.token)

    def candles(self, inst: str, tf: str, count: int) -> pd.DataFrame:
        r = requests.get(
            f"{self.host}/v3/instruments/{inst}/candles",
            headers={"Authorization": f"Bearer {self.token}"},
            params={"granularity": GRAN[tf], "count": min(count, 5000), "price": "M",
                    "dailyAlignment": 17, "alignmentTimezone": "America/New_York"},
            timeout=30)
        r.raise_for_status()
        rows = [{"time": c["time"], "open": c["mid"]["o"], "high": c["mid"]["h"],
                 "low": c["mid"]["l"], "close": c["mid"]["c"]} for c in r.json().get("candles", [])]
        df = pd.DataFrame(rows, columns=["time", "open", "high", "low", "close"])
        if df.empty:
            return df
        df["time"] = pd.to_datetime(df["time"], utc=True)
        for col in ("open", "high", "low", "close"):
            df[col] = df[col].astype(float)
        return df.sort_values("time").reset_index(drop=True)
