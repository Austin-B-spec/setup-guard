"""Lot size for every alert, from your balance and risk %.

value_per_point = money (USD) made or lost per 1.0 price move on 1.0 lot.
- Forex: 1 lot = 100,000 of the first currency, so a 1.0 move is 100,000 of
  the second currency, turned into USD with live prices from this scan.
- Gold 100 oz, silver 5,000 oz (per 1 lot).
- Deriv synthetics have their own contract sizes (below) - check them once in
  your Deriv MT5 Specification window; set your own under contract_specs in
  config.yml if they differ.
"""
import math

SYNTHETIC_SPECS = {
    "Volatility 75 Index": {"value_per_point": 1, "min_lot": 0.001, "lot_step": 0.001},
    "Volatility 50 Index": {"value_per_point": 1, "min_lot": 4, "lot_step": 0.01},
    "Step Index 200": {"value_per_point": 10, "min_lot": 0.1, "lot_step": 0.1},
    "BTCUSD": {"value_per_point": 1, "min_lot": 0.01, "lot_step": 0.01},
    "ETHUSD": {"value_per_point": 1, "min_lot": 0.01, "lot_step": 0.01},
}
METALS = {"XAU": 100, "XAG": 5000}
CCY = {"USD", "EUR", "GBP", "JPY", "CHF", "CAD", "AUD", "NZD", "SGD", "XAU", "XAG"}


def usd_rates(prices: dict) -> dict:
    """USD value of 1 unit of each currency, worked out from the pairs scanned
    this run (e.g. GBPJPY / GBPUSD gives the yen)."""
    rates = {"USD": 1.0}
    pairs = [(n[:3], n[3:], p) for n, p in prices.items()
             if len(n) == 6 and n[:3] in CCY and n[3:] in CCY and p]
    for _ in range(4):
        for a, b, p in pairs:
            if b in rates and a not in rates:
                rates[a] = p * rates[b]
            elif a in rates and b not in rates:
                rates[b] = rates[a] / p
    return rates


def spec_for(name: str, config_specs: dict, rates: dict):
    """Contract details for one market, or None when it can't be worked out."""
    if name in (config_specs or {}):
        return dict(config_specs[name])
    if name in SYNTHETIC_SPECS:
        return dict(SYNTHETIC_SPECS[name])
    if len(name) == 6 and name[:3] in CCY and name[3:] in CCY:
        base, quote = name[:3], name[3:]
        size = METALS.get(base, 100_000)
        if quote not in rates:
            return None
        return {"value_per_point": size * rates[quote], "min_lot": 0.01, "lot_step": 0.01}
    return None


def lot_size(entry, stop, spec, account):
    """(lot, money at risk, warning or None)."""
    if not spec or entry is None or stop is None or not spec.get("value_per_point"):
        return None
    dist = abs(entry - stop)
    if dist <= 0:
        return None
    balance, pct = account.get("balance", 0), account.get("risk_pct", 1)
    want = balance * pct / 100
    vpp = spec["value_per_point"]
    step, mn = spec.get("lot_step", 0.01), spec.get("min_lot", 0.01)
    lot = math.floor(want / (dist * vpp) / step + 1e-9) * step
    if lot < mn:
        loss = mn * dist * vpp
        return (mn, round(loss, 2),
                f"even the smallest lot ({mn:g}) risks ${loss:.2f} = {loss / balance * 100:.0f}% of your account"
                if balance else None)
    lot = round(lot, 3)
    return lot, round(lot * dist * vpp, 2), None
