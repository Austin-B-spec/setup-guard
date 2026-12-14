"""Extra timeframes built from the ones we download, so every price source
gives the same candles: 30-minute from 15-minute, 6-hour and 8-hour from 1-hour.

Varis reads the Daily, 4-hour, 1-hour and 15-minute charts, sometimes the
30-minute. When the 4-hour has no clear structure, the bot also tries the
6-hour and then the 8-hour."""
import pandas as pd

RULES = {"M30": "30min", "H6": "6h", "H8": "8h"}


def resample(df: pd.DataFrame, tf: str) -> pd.DataFrame:
    """Join smaller candles into bigger ones (UTC, starting at midnight)."""
    if df is None or df.empty:
        return df
    s = df.set_index("time").sort_index()
    out = s.resample(RULES[tf], origin="start_day", label="left", closed="left").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last"})
    out = out.dropna().reset_index()
    return out[["time", "open", "high", "low", "close"]]
