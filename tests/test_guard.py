import pandas as pd
import pytest

from guard.confirm import confirm
from guard.plan import build_plan
from guard.poi import find_poi, read_trend
from guard.structure import Bos, bos_events, external_pivots, mirror, pivots, trend_from_streak
from guard.oanda import instrument
from guard.mt5feed import broker_symbol, make_feed

FIX = "tests/fixtures/gold_{}.csv"


def load(tf):
    df = pd.read_csv(FIX.format(tf))
    df["time"] = pd.to_datetime(df["time"], utc=True)
    return df.iloc[:-1].reset_index(drop=True)


def bars(rows, start="2026-11-27 00:00"):
    t = pd.date_range(start, periods=len(rows), freq="15min", tz="UTC")
    return pd.DataFrame({"time": t, "open": [r[0] for r in rows], "high": [r[1] for r in rows],
                         "low": [r[2] for r in rows], "close": [r[3] for r in rows]})


ZONE = {"top": 110.0, "bottom": 100.0, "atr_h4": 5.0, "draw": 80.0, "bos_level": 85.0}

# a hand-made sell path through every step
SELL_PATH = [
    (88, 89, 87, 88.5), (88.5, 90, 88, 89.5), (89.5, 92, 89, 91.5), (91.5, 95, 91, 94.5),
    (94.5, 98, 94, 97.5), (97.5, 101, 97, 100.5),            # 5: first touch of the zone
    (100.5, 103, 100, 102.5),                                 # 6: swing high 103
    (102.5, 102.6, 101.2, 101.5), (101.5, 101.8, 101.0, 101.2),  # 7-8: dip, low 101.0
    (101.2, 102.0, 101.1, 101.8),
    (101.8, 106.0, 101.6, 102.4),                             # 10: SWEEP above 103, closes back below
    (102.4, 102.5, 100.2, 100.4),                             # 11: takes out 101.0 = validated
    (100.4, 100.6, 99.5, 99.8), (99.8, 101.5, 99.6, 101.2),   # 12 low 99.5
    (101.2, 104.0, 101.0, 103.5),                             # 14: pullback high 104 < 106
    (103.5, 103.6, 102.0, 102.2), (102.2, 102.3, 100.5, 100.8),  # 15-16 confirm lower high
    (100.8, 100.9, 98.0, 98.3),                               # 17: body closes below 99.5 = CISD
    (98.3, 98.5, 97.0, 97.2), (97.2, 97.8, 96.5, 97.5),
]


def test_gold_trend_is_down_on_daily():
    t = read_trend(load("D1"), load("H4"))
    assert t["bias"] == "down" and t["direction"] == "sell" and not t["choppy"]


def test_gold_supply_zone_matches_manual_read():
    p = find_poi("sell", load("D1"), load("H4"))
    assert p["top"] == pytest.approx(3689.63)
    assert p["valid"] and not p["dead"]
    assert p["tapped_before"]                      # touched on 24 Nov
    assert p["draw"] == pytest.approx(3426.46)     # bottom of the BOS leg


def test_wick_only_break_is_not_bos():
    rows = [(10, 11, 9, 10)] * 3 + [(10, 10.5, 7, 9.5), (9.5, 10, 9, 9.8), (9.8, 10, 9.4, 9.9),
                                    (9.9, 10, 9.6, 9.7), (9.7, 9.9, 6.5, 9.6)]  # wick below 7
    assert not [e for e in bos_events(bars(rows)) if e.dir == "down"]


def test_external_swings_filter_small_internal_4h_pullbacks():
    # Large range boundaries with a small nested zigzag: all local turns remain
    # available as pivots, but only the large legs define external structure.
    rows = [(100, 101, 99, 100)] * 20
    closes = [100, 104, 109, 114, 120, 117, 118, 116, 117, 114, 110, 105, 100, 96, 92, 88, 84, 80, 82, 84]
    df = bars([(x, x + 0.5, x - 0.5, x) for x in closes])
    raw_highs, raw_lows = pivots(df, 1)
    ext_highs, ext_lows = external_pivots(df, 1, min_leg_atr=1.0)
    assert len(raw_highs) > len(ext_highs)
    assert len(raw_lows) > len(ext_lows)
    assert ext_highs and ext_lows


def test_not_reached_zone():
    r = confirm("sell", bars(SELL_PATH[:3]), ZONE)
    assert r["step"] in (2, 3)


def test_sell_path_walks_all_steps():
    seen = {}
    for n in range(6, len(SELL_PATH) + 1):
        seen[n] = confirm("sell", bars(SELL_PATH[:n]), ZONE)["step"]
    assert seen[6] == 4                       # in the zone
    assert seen[11] == 5                      # sweep
    assert seen[12] == 6                      # validated
    r = confirm("sell", bars(SELL_PATH), ZONE)
    assert r["step"] == 9
    assert r["protected"] == 106.0
    assert r["failed_swing"] == 104.0
    assert r["cisd_level"] == 99.5
    assert r["entry_block"]["top"] <= 104.0


def test_entry_hit_and_invalidation():
    hit = SELL_PATH + [(97.5, 100.6, 97.4, 99.0)]
    r = confirm("sell", bars(hit), ZONE)
    assert r["step"] == 10
    broken = SELL_PATH + [(97.5, 104.8, 97.4, 104.5)]  # body closes above failed swing 104
    r = confirm("sell", bars(broken), ZONE)
    assert r["step"] < 9 and any("invalid" in n for n in r["notes"])


def test_buy_is_mirror_of_sell():
    buy_path = [(-o, -l, -h, -c) for o, h, l, c in SELL_PATH]
    zone = {"top": -100.0, "bottom": -110.0, "atr_h4": 5.0, "draw": -80.0, "bos_level": -85.0}
    r = confirm("buy", bars(buy_path), zone)
    assert r["step"] == 9
    assert r["protected"] == -106.0 and r["failed_swing"] == -104.0
    assert r["entry_block"]["bottom"] < r["entry_block"]["top"]


def test_plan_numbers_and_risk_warning():
    r = confirm("sell", bars(SELL_PATH), ZONE)
    h4 = bars([(90, 91, 89, 90), (90, 92, 88, 89), (89, 90, 85, 86), (86, 88, 84, 87), (87, 89, 86, 88)])
    pl = build_plan("sell", r, ZONE, h4, {"value_per_point": 100, "min_lot": 0.01}, {"balance": 100, "risk_pct": 2})
    assert pl["stop"] > 106 and pl["t2"] == 80.0
    assert pl["rr2"] > 2
    assert "risk_warning" in pl                # 0.01 lot on a 7-point stop = $7 > $2


def test_mirror_roundtrip():
    df = bars(SELL_PATH)
    back = mirror(mirror(df))
    assert (back[["open", "high", "low", "close"]].values == df[["open", "high", "low", "close"]].values).all()


def _ev(dirs):
    return [Bos(i, d, 0.0, i) for i, d in enumerate(dirs)]


def test_trend_needs_three_breaks_the_same_way():
    # 4 breaks down = downtrend; then 1 CHoCH + 1 BOS up = bullish STRUCTURE, trend still down
    trend, k = trend_from_streak(_ev(["down"] * 4 + ["up", "up"]))
    assert trend == "down" and k == 4
    # after 3 breaks up the trend itself turns up
    assert trend_from_streak(_ev(["down"] * 4 + ["up"] * 3))[0] == "up"
    assert trend_from_streak(_ev(["up", "down"]))[0] is None


def test_gold_trend_vs_structure_fields():
    t = read_trend(load("D1"), load("H4"))
    assert t["structure"] == "down"
    assert t["aligned"] == (t["trend"] == "down")


def test_true_trading_range_and_premium():
    p = find_poi("sell", load("D1"), load("H4"))
    assert p["range_high"] >= p["top"] - 1e-6          # range high = high that caused the break
    assert p["range_low"] == pytest.approx(p["draw"])  # range low = draw on liquidity
    assert p["checks"]["in_premium"]                   # sell zone sits above the 50% line
    assert (p["top"] + p["bottom"]) / 2 > p["range_eq"]


def test_buy_range_is_mirrored():
    d1, h4 = mirror(load("D1")), mirror(load("H4"))
    p = find_poi("buy", d1, h4)
    assert p["range_low"] < p["range_high"]
    assert (p["top"] + p["bottom"]) / 2 < p["range_eq"]   # buy zone in discount


def test_oanda_names():
    assert instrument("XAGUSD") == "XAG_USD"
    assert instrument("US Tech 100") == "NAS100_USD"
    assert instrument("Volatility 75 Index") is None
    assert instrument("BTCUSD") is None


def test_broker_symbols_follow_the_broker():
    exness = {"symbol_suffix": "m", "symbol_map": {"US Tech 100": "USTECm", "UK 100": ""}}
    assert broker_symbol("XAUUSD", exness) == "XAUUSDm"
    assert broker_symbol("US Tech 100", exness) == "USTECm"
    assert broker_symbol("UK 100", exness) is None              # skipped on MT5
    assert broker_symbol("Volatility 75 Index", exness) is None
    assert broker_symbol("GBPJPY", {"symbol_suffix": ""}) == "GBPJPY"


def test_mt5_off_until_set_up(monkeypatch):
    monkeypatch.delenv("METAAPI_TOKEN", raising=False)
    assert make_feed({"enabled": True, "connect": "metaapi"}) is None
    assert make_feed({"enabled": False}) is None


def test_broker_presets_switch_with_one_name():
    cfg = {"broker": "IC Markets", "brokers": {
        "IC Markets": {"symbol_suffix": "", "symbol_map": {"US Tech 100": "USTEC"}},
        "Exness": {"symbol_suffix": "m", "symbol_map": {"US Tech 100": "USTECm"}}}}
    assert broker_symbol("XAUUSD", cfg) == "XAUUSD"
    assert broker_symbol("US Tech 100", cfg) == "USTEC"
    cfg["broker"] = "Exness"
    assert broker_symbol("XAUUSD", cfg) == "XAUUSDm"
    assert broker_symbol("US Tech 100", cfg) == "USTECm"


def test_config_defaults_to_oanda_with_deriv_fallback(monkeypatch):
    import yaml
    cfg = yaml.safe_load(open("config.yml"))
    assert cfg["data_source"] == "oanda"
    assert cfg["mt5"]["broker"] == "IC Markets"            # ready if he switches to mt5
    assert broker_symbol("XAGUSD", cfg["mt5"]) == "XAGUSD"
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    from guard.vision import review
    assert review("X", "sell", {}, {}, None, {}, "/tmp") is None   # no key = no chart check, no cost


def test_deriv_default_scan_sends_alert(monkeypatch):
    """Free path end to end: Deriv candles in -> Varis rules -> Telegram message out."""
    import asyncio, yaml
    from guard import main
    cfg = yaml.safe_load(open("config.yml"))
    cfg["manual_zones"] = {}          # test the bot's own zone finding
    d1, h4 = load("D1"), load("H4")
    shift = pd.Timestamp.now(tz="UTC") - h4["time"].iloc[-1]   # pretend the market is open now
    d1["time"] += shift
    h4["time"] += shift

    class FakeFeed:
        async def candles(self, code, tf, n):
            return {"D1": d1, "H4": h4, "H1": h4, "M15": h4}[tf]

    res = asyncio.run(main.scan_market(FakeFeed(), "frxXAUUSD", "XAUUSD", cfg))
    r = next(x for x in res if "conf" in x and x["poi"].get("source") == "auto")
    assert r["trend"]["source"] == "Deriv"
    full, short = main.message(r, "in_zone")
    assert "Prices from Deriv" in full and "Trading range" in full
    # before the sweep, failure to swing and CISD: the zone only, no entry/stop/take profit
    assert "POI zone" in full and "POI zone" in short
    assert "Stop loss:" not in full and "Take profit (exit):" not in full
    assert "\n\n" in full                                          # spaced out in blocks
    # after the CISD, and even once the new 15m POI forms: still no levels
    r["conf"] = dict(r["conf"], step=8)
    full8, _ = main.message(r, "cisd")
    assert "Stop loss:" not in full8 and "Entry zone:" not in full8
    assert "they come once price is back in the new 15m POI" in full8
    new, _ = main.message(dict(r, conf=dict(r["conf"], step=2)), "new_zone")
    assert "new zone" in new and "POI zone" in new


def test_under_three_to_one_is_skipped():
    r = confirm("sell", bars(SELL_PATH), ZONE)
    h4 = bars([(90, 91, 89, 90), (90, 92, 88, 89), (89, 90, 85, 86), (86, 88, 84, 87), (87, 89, 86, 88)])
    spec, acct = {"value_per_point": 100, "min_lot": 0.01}, {"balance": 100, "risk_pct": 2}
    pl = build_plan("sell", r, ZONE, h4, spec, acct)              # default minimum is 3x
    assert pl["t2"] == ZONE["draw"]                                # draw on liquidity
    assert ZONE["draw"] <= pl["tp"] <= pl["t1"]                    # TP: last level before the draw
    assert pl["min_rr"] == 3 and pl["weak"] == (pl["rr_tp"] < 3)
    assert build_plan("sell", r, ZONE, h4, spec, acct, min_rr=1)["weak"] is False
    assert build_plan("sell", r, ZONE, h4, spec, acct, min_rr=100)["weak"] is True


def test_reward_is_not_fixed_it_follows_the_draw():
    from guard.plan import estimate_rr
    zone = {"top": 110.0, "bottom": 100.0, "draw": 30.0}
    assert estimate_rr("sell", zone) == 15.0        # far draw -> 1:15
    zone["draw"] = 75.0
    assert estimate_rr("sell", zone) == 6.0         # nearer draw -> 1:6
    buy = {"top": 10.0, "bottom": 0.0, "draw": 40.0}
    assert estimate_rr("buy", buy) == 7.0


def test_take_profit_is_last_level_before_the_draw():
    r = confirm("sell", bars(SELL_PATH), ZONE)                    # entry below 104, draw at 80
    # 4H swing lows at 95 (near) and 84 (last one before the draw at 80)
    h4 = bars([(96, 97, 96, 96), (96, 97, 95, 96.5), (96.5, 97, 96, 96.2),
               (96, 96.5, 88, 89), (89, 90, 84, 85), (85, 88, 85, 87), (87, 88, 86, 87)])
    pl = build_plan("sell", r, ZONE, h4, {}, {"balance": 100, "risk_pct": 2})
    assert pl["tp"] == 84.0 and pl["t2"] == 80.0
    assert pl["rr_tp"] < pl["rr2"]


def test_free_gemini_is_the_default_chart_checker(monkeypatch):
    import yaml
    from guard.vision import pick_provider
    cfg = yaml.safe_load(open("config.yml"))
    assert cfg["vision"]["provider"] == "gemini"
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert pick_provider("gemini") is None                      # no keys = no check
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    assert pick_provider("gemini") == "claude"                  # only the paid key set
    monkeypatch.setenv("GEMINI_API_KEY", "y")
    assert pick_provider("gemini") == "gemini"                  # free key wins
    assert pick_provider("claude") == "claude"                  # unless you pick Claude


def _gold_frames():
    return {"D1": load("D1"), "H4": load("H4"), "H1": load("H4"), "M15": load("H4")}


def test_gemini_looks_at_four_chart_pictures(monkeypatch, tmp_path):
    """The bot sends Gemini the Daily, 4H, 1H and 15m pictures and reads its verdict."""
    import io, json, urllib.request
    from guard import vision
    monkeypatch.setenv("GEMINI_API_KEY", "free-key\n")         # pasted with a newline
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    seen = []

    class Resp(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *a): return False

    def fake_urlopen(req, timeout=0):
        seen.append(req)
        if "gemini-3.8-flash" in req.full_url:       # first model busy -> next free model
            raise urllib.error.HTTPError(req.full_url, 429, "busy", {}, None)
        answer = ('```json\n{"verdict": "wait", "matches_rules": true, "levels_look_right": true, '
                  '"problems": ["no 15m sweep yet"], "summary": "Zone is fine. Wait for the sweep."}\n```')
        return Resp(json.dumps({"candidates": [{"content": {"parts": [{"text": answer}]}}]}).encode())

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    h4 = load("H4")
    hi, lo = float(h4["high"].tail(50).max()), float(h4["low"].tail(50).min())
    poi = {"top": hi, "bottom": hi - (hi - lo) * 0.1, "range_high": hi, "range_low": lo,
           "range_eq": (hi + lo) / 2, "draw": lo}
    v = vision.review("XAUUSD", "sell", _gold_frames(), poi, None, {"trend": "down"}, str(tmp_path))
    assert v["verdict"] == "wait" and v["by"] == "Gemini"
    assert v["problems"] == ["no 15m sweep yet"]
    body = json.loads(seen[-1].data)
    pics = [p for p in body["contents"][0]["parts"] if "inlineData" in p]
    assert len(pics) == 4                                        # Daily, 4H, 1H, 15m
    assert seen[-1].get_header("X-goog-api-key") == "free-key"
    assert "gemini-3.5-flash-lite" in seen[-1].full_url
    assert "1:3" in body["systemInstruction"]["parts"][0]["text"]


def test_gemini_fallback_uses_current_models_and_reports_failure_detail(monkeypatch):
    import io, json, urllib.request
    from guard import vision
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    seen = []

    def unavailable(req, timeout=0):
        seen.append(req.full_url)
        if len(seen) == 1:
            raise TimeoutError("slow")
        body = io.BytesIO(json.dumps({"error": {"message": "temporary capacity issue"}}).encode())
        raise urllib.error.HTTPError(req.full_url, 503, "unavailable", {}, body)

    monkeypatch.setattr(urllib.request, "urlopen", unavailable)
    assert vision._ask_gemini([], "check") is None
    assert [url.rsplit("/models/", 1)[1].split(":", 1)[0] for url in seen] == [
        "gemini-3.8-flash", "gemini-3.5-flash-lite",
    ]
    assert "temporary capacity issue" in vision.LAST_ERROR


def test_bad_gemini_answer_means_no_check(monkeypatch, tmp_path):
    import io, json, urllib.request
    from guard import vision
    monkeypatch.setenv("GEMINI_API_KEY", "k")

    class Resp(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *a): return False

    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=0: Resp(json.dumps(
        {"candidates": [{"content": {"parts": [{"text": "I think it looks nice"}]}}]}).encode()))
    h4 = load("H4")
    hi, lo = float(h4["high"].tail(50).max()), float(h4["low"].tail(50).min())
    poi = {"top": hi, "bottom": hi - 1, "range_high": hi, "range_low": lo, "range_eq": (hi + lo) / 2}
    assert vision.review("XAUUSD", "sell", _gold_frames(), poi, None, {}, str(tmp_path)) is None


def test_self_test_says_plainly_when_no_key(monkeypatch, tmp_path):
    from guard import vision
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    h4 = load("H4")
    hi, lo = float(h4["high"].tail(50).max()), float(h4["low"].tail(50).min())
    r = {"name": "XAUUSD", "direction": "sell", "frames": _gold_frames(), "conf": {}, "valid": True,
         "poi": {"top": hi, "bottom": hi - 1, "range_high": hi, "range_low": lo, "range_eq": (hi + lo) / 2},
         "trend": {}}
    line = vision.self_test([r], str(tmp_path), "gemini")
    assert "did NOT work" in line and "GEMINI_API_KEY" in line


def test_planned_levels_before_the_entry():
    from guard.plan import planned_levels
    h4 = bars([(90, 91, 89, 90), (90, 92, 88, 89), (89, 90, 85, 86), (86, 88, 84, 87), (87, 89, 86, 88)])
    pv = planned_levels("sell", ZONE, h4)
    assert (pv["entry_low"], pv["entry_high"]) == (100.0, 110.0)
    assert pv["stop"] > ZONE["top"]                               # stop just above a sell zone
    assert ZONE["draw"] <= pv["tp"] < ZONE["bottom"]              # TP before the draw
    assert pv["rr_tp"] and pv["rr_tp"] > 1
    buy = {"top": 90.0, "bottom": 80.0, "atr_h4": 5.0, "draw": 120.0}
    pb = planned_levels("buy", buy, None)
    assert pb["stop"] < 80.0 and pb["tp"] == 120.0                # buys mirror it


def test_new_zone_alert_comes_before_price_arrives():
    from guard.main import alert_for
    assert alert_for({"conf": {"step": 2}}) == "new_zone"
    assert alert_for({"conf": {"step": 3}}) == "approaching"


def test_lot_size_per_market():
    from guard.risk import lot_size, spec_for, usd_rates
    rates = usd_rates({"GBPUSD": 1.25, "GBPJPY": 187.5, "USDCAD": 1.4, "XAUUSD": 2400.0})
    assert abs(rates["JPY"] - 1 / 150) < 1e-9 and abs(rates["CAD"] - 1 / 1.4) < 1e-9
    acct = {"balance": 100, "risk_pct": 2}                       # risk $2
    gold = spec_for("XAUUSD", {}, rates)
    assert lot_size(2400, 2410, gold, acct) == (0.01, 10.0,
                                                "even the smallest lot (0.01) risks $10.00 = 10% of your account")
    eu = spec_for("EURUSD", {}, rates)                           # $10 per pip per lot
    assert lot_size(1.1000, 1.0980, eu, acct)[:2] == (0.01, 2.0)
    gj = spec_for("GBPJPY", {}, rates)                           # yen turned into dollars
    assert round(gj["value_per_point"], 2) == round(100000 / 150, 2)
    v75 = spec_for("Volatility 75 Index", {}, rates)
    assert lot_size(1000, 1100, v75, acct)[:2] == (0.02, 2.0)   # Deriv synthetic: $1 per point
    assert spec_for("XYZ", {}, rates) is None


def test_journal_follows_a_trade_to_win_or_loss(monkeypatch):
    from guard import journal
    state = {}
    r = {"name": "XAUUSD", "direction": "sell",
         "plan": {"entry": 100.0, "stop": 105.0, "tp": 85.0, "rr_tp": 3.0}}
    t = journal.add_trade(state, r, when=pd.Timestamp("2026-12-14 08:00", tz="UTC"))
    assert t["status"] == "waiting" and journal.add_trade(state, r) is None   # no doubles
    win = bars([(95, 96, 94, 95), (96, 101, 95, 99), (99, 99, 90, 91), (91, 92, 84, 86)],
               start="2026-12-14 08:15")
    done = journal.update(state, {"XAUUSD": win})
    assert [x["status"] for x in done] == ["win"] and done[0]["result_r"] == 3.0
    assert "WIN" in journal.result_message(done[0], lambda x, ref=None: f"{x:.2f}")

    r2 = {"name": "EURUSD", "direction": "buy",
          "plan": {"entry": 1.10, "stop": 1.09, "tp": 1.14, "rr_tp": 4.0}}
    journal.add_trade(state, r2, when=pd.Timestamp("2026-12-14 08:00", tz="UTC"))
    loss = bars([(1.105, 1.106, 1.099, 1.100), (1.100, 1.101, 1.085, 1.088)], start="2026-12-14 08:15")
    done = journal.update(state, {"EURUSD": loss})
    assert done[0]["status"] == "loss" and done[0]["result_r"] == -1.0

    s = journal.weekly_summary(state, now=pd.Timestamp("2026-12-15", tz="UTC").to_pydatetime())
    assert "wins 1, losses 1" in s and "Win rate: 50%" in s and "+2.0R" in s


def test_daily_loss_limit_counts_todays_losses():
    from guard import journal
    now = pd.Timestamp.now(tz="UTC").isoformat()
    state = {"journal": [{"status": "loss", "closed": now}, {"status": "loss", "closed": now},
                         {"status": "win", "closed": now}]}
    assert journal.losses_today(state) == 2


def test_quiet_hours_hold_then_send(monkeypatch):
    from guard import main
    cfg = {"quiet_hours": {"enabled": True, "start": "22:00", "end": "07:00"}}
    lagos = lambda hm: pd.Timestamp(f"2026-12-14 {hm}", tz="Africa/Lagos")
    assert main.in_quiet_hours(cfg, lagos("23:30")) and main.in_quiet_hours(cfg, lagos("06:59"))
    assert not main.in_quiet_hours(cfg, lagos("07:00")) and not main.in_quiet_hours(cfg, lagos("15:00"))
    assert not main.in_quiet_hours({"quiet_hours": {"enabled": False}}, lagos("23:30"))
    sent = []
    monkeypatch.setattr(main.notify, "send", lambda full, short=None, photo=None: sent.append(full) or True)
    state = {}
    night = main.Outbox(cfg, state, lagos("23:30"))
    assert night.send("READY alert") and sent == [] and len(state["held"]) == 1   # held, not sent
    main.Outbox(cfg, state, lagos("08:00")).flush()
    assert sent[-1] == "READY alert" and state["held"] == []


def test_snapshot_for_the_chat_bot(tmp_path):
    import json
    from guard import snapshot
    h4 = load("H4")
    r = {"name": "XAUUSD", "direction": "sell", "status": "WAIT", "price": 3567.9,
         "conf": {"step": 2}, "valid": True, "trend": {"trend": "down", "aligned": True},
         "poi": {"top": 110.0, "bottom": 100.0, "draw": 80.0, "atr_h4": 5.0}, "frames": {"H4": h4}}
    path = tmp_path / "latest.json"
    snapshot.write(path, [r, {"name": "GBPUSD", "status": "market closed"}], "📊 summary")
    d = json.loads(path.read_text())
    gold = d["markets"]["XAUUSD"][0]
    assert gold["poi_zone"] == [100.0, 110.0]
    assert "planned" not in gold and "trade" not in gold and gold["levels_given"] is False
    assert d["markets"]["GBPUSD"][0]["status"] == "market closed" and d["summary"] == "📊 summary"


def test_marked_up_chart_has_every_mark(tmp_path, monkeypatch):
    """4H POI + 1H sweep, FTS, CISD, entry, SL, TP on one picture."""
    from guard import markup, main
    m = bars(SELL_PATH)
    c = confirm("sell", m, ZONE)
    poi = dict(ZONE, range_high=112.0, range_low=80.0, range_eq=96.0, dead=False)
    pl = build_plan("sell", c, poi, m, {}, {"balance": 100, "risk_pct": 2})
    r = {"name": "Volatility 75 Index", "direction": "sell", "poi": poi, "conf": c, "plan": pl,
         "frames": {"H4": m, "H1": m}}
    texts = []
    real = markup.plt.Axes.annotate
    monkeypatch.setattr(markup.plt.Axes, "annotate",
                        lambda self, t, *a, **k: texts.append(t) or real(self, t, *a, **k))
    out = markup.draw(r, str(tmp_path / "x.png"))
    assert out and (tmp_path / "x.png").stat().st_size > 10000
    assert {"Sweep", "FTS", "CISD"} <= set(texts)
    main.publish_charts([r, {"name": "GBPUSD", "status": "market closed"}], str(tmp_path / "charts"))
    assert (tmp_path / "charts" / "Volatility_75_Index.png").exists()


def test_every_zone_in_the_leg_nearest_first():
    from guard.poi import find_pois
    zones = find_pois("sell", load("D1"), load("H4"))
    assert zones, "should find zones"
    assert any(z["kind"].startswith("order block (extreme)") for z in zones)
    bottoms = [z["bottom"] for z in zones]
    assert bottoms == sorted(bottoms)                      # nearest (lowest) first for a sell
    extreme = next(z for z in zones if z["kind"].startswith("order block (extreme)"))
    assert extreme["top"] == pytest.approx(3689.63)        # same extreme zone as before
    buys = find_pois("buy", mirror(load("D1")), mirror(load("H4")))
    assert [round(-z["top"], 2) for z in buys] == [round(z["bottom"], 2) for z in zones]


def test_broken_zone_moves_on_to_the_next():
    from guard.poi import pick_zone
    z1 = {"top": 2, "bottom": 1, "valid": True, "dead": True, "kind": "fair value gap"}
    z2 = {"top": 4, "bottom": 3, "valid": False, "dead": False, "kind": "order block"}
    z3 = {"top": 6, "bottom": 5, "valid": True, "dead": False, "kind": "order block"}
    z4 = {"top": 8, "bottom": 7, "valid": True, "dead": False, "kind": "order block (extreme)"}
    zone, broken, nxt = pick_zone([z1, z2, z3, z4])
    assert zone is z3 and broken == 1 and nxt is z4        # invalid zone skipped, broken one counted
    assert zone["rank"] == 2 and zone["of"] == 3
    assert pick_zone([z1]) == (None, 1, None)


def test_bigger_candles_built_from_smaller_ones():
    from guard.frames import resample
    t = pd.date_range("2026-12-01 00:00", periods=16, freq="1h", tz="UTC")
    h1 = pd.DataFrame({"time": t, "open": range(16), "high": [x + 5 for x in range(16)],
                       "low": [x - 1 for x in range(16)], "close": [x + 1 for x in range(16)]})
    h8 = resample(h1, "H8")
    assert len(h8) == 2
    assert h8.iloc[0][["open", "high", "low", "close"]].tolist() == [0, 12, -1, 8]
    assert len(resample(h1, "H6")) == 3
    m15 = bars(SELL_PATH)
    m30 = resample(m15, "M30")
    assert len(m30) == 10 and m30["high"].iloc[0] == 90


def test_six_hour_used_only_when_four_hour_is_unclear(monkeypatch):
    import asyncio, yaml
    from guard import main
    cfg = yaml.safe_load(open("config.yml"))
    cfg["manual_zones"] = {}
    d1, h4 = load("D1"), load("H4")
    shift = pd.Timestamp.now(tz="UTC") - h4["time"].iloc[-1]
    d1["time"] += shift
    h4["time"] += shift
    h1 = h4.copy()   # the fake feed's 1-hour builds the 6-hour

    class FakeFeed:
        async def candles(self, code, tf, n):
            return {"D1": d1, "H4": h4, "H1": h1, "M15": h4}[tf]

    real = main.read_trend
    seen = []

    def fake_trend(d, frame):
        gap = frame["time"].diff().median()
        seen.append(gap)
        t = real(d, frame)
        if gap == pd.Timedelta(hours=4):
            t.update(choppy=True)          # pretend the 4-hour has no clear structure
        else:
            t.update(choppy=False, structure_clear=True, structure="down", bias="down",
                     direction="sell")  # a clear fallback read is available
        return t

    monkeypatch.setattr(main, "read_trend", fake_trend)
    res = asyncio.run(main.scan_market(FakeFeed(), "frxXAUUSD", "XAUUSD", cfg))
    assert len(seen) >= 2                               # 4-hour first, then a fallback chart
    assert res[0]["trend"]["structure_tf"] in ("H6", "H8")
    assert res[0]["trend"]["zone_tf"] == "H4"


def test_alert_says_which_zone_and_what_comes_next():
    from guard import main
    r = {"name": "XAUUSD", "direction": "sell", "price": 3600.0, "valid": True,
         "trend": {"bias": "down", "tf": "D1", "zone_tf": "H4", "source": "Deriv"},
         "poi": {"top": 3690.0, "bottom": 3650.0, "rank": 2, "of": 3, "kind": "fair value gap",
                 "broken_before": 1, "next_zone": {"top": 3720.0, "bottom": 3700.0},
                 "checks": {}, "draw": 3420.0, "bos_level": 3500.0, "atr_h4": 20.0},
         "conf": {"step": 4, "notes": [], "tf": "M30"}}
    full, _ = main.message(r, "in_zone")
    assert "Zone 2 of 3" in full and "fair value gap · H4 POI" in full
    assert "broke through 1 nearer zone" in full
    assert "next zone: 3,700.00 - 3,720.00" in full
    assert "30-minute" in full


def test_telegram_tries_again_after_a_dropped_connection(monkeypatch):
    import requests
    from guard import notify
    monkeypatch.setattr(notify, "TG_TOKEN", "x")
    monkeypatch.setattr(notify, "TG_CHAT", "1")
    monkeypatch.setattr(notify.time, "sleep", lambda s: None)
    calls = []

    class Ok:
        ok = True

    def post(url, **kw):
        calls.append(url)
        if len(calls) == 1:
            raise requests.ConnectionError("Connection reset by peer")
        return Ok()

    monkeypatch.setattr(notify.requests, "post", post)
    assert notify.telegram("hello") is True and len(calls) == 2


def test_slow_gemini_moves_to_next_model(monkeypatch):
    from guard import vision
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    tried = []

    class Resp:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self):
            return b'{"candidates":[{"content":{"parts":[{"text":"{\\"verdict\\":\\"wait\\",\\"matches_rules\\":true,\\"levels_look_right\\":true,\\"problems\\":[],\\"summary\\":\\"ok\\"}"}]}}]}'

    def urlopen(req, timeout=None):
        tried.append(req.full_url)
        if len(tried) == 1:
            raise TimeoutError("The read operation timed out")
        return Resp()

    monkeypatch.setattr(vision.urllib.request, "urlopen", urlopen)
    v = vision._ask_gemini([("4H", b"png")], "check", models=["slow-model", "next-model"])
    assert v and v["verdict"] == "wait" and len(tried) == 2


def test_sweep_must_take_first_mitigation_high():
    """Varis: the first touch of the zone is liquidity. A sweep of an old high
    from before price reached the zone doesn't count."""
    rows = [
        (95, 97, 94, 96.5), (96.5, 98, 96, 97.5), (97.5, 99.5, 97, 98.0),   # 2: old high 99.5
        (98.0, 98.5, 96.5, 97.0), (97.0, 98.0, 96.0, 96.5),
        (96.5, 101.0, 96.4, 99.0),        # 5: first touch of the zone, wick takes the OLD 99.5 high
        (99.0, 99.2, 97.5, 98.0), (98.0, 98.4, 97.0, 97.2),
    ]
    c = confirm("sell", bars(rows), {"top": 110.0, "bottom": 100.0, "atr_h4": 5.0})
    assert c["step"] == 4            # in the zone, but grabbing an old high isn't the sweep
    c2 = confirm("sell", bars(SELL_PATH), ZONE)
    assert c2["step"] >= 8 and c2["swept_level"] == 103            # sweeps the first-mitigation high


def _ob_frame(gap_top_of_next):
    """Bar 1 is the order block (last up candle), bar 2 the impulsive drop."""
    rows = [(101, 102, 100, 101), (100, 105, 99, 104), (104, 104.5, 89, 90),
            (90, gap_top_of_next, 85, 86), (86, 87, 84, 85)]
    df = bars(rows)
    df["time"] = pd.date_range("2026-11-27 00:00", periods=len(rows), freq="1h", tz="UTC")
    return df


def test_small_fair_value_gap_joins_the_order_block():
    from guard.poi import _with_small_h1_fvg
    df = _ob_frame(98.5)            # gap 98.5-99 = 0.5, order block 99-105 = 6
    bottom, merged, big = _with_small_h1_fvg(df, df["time"].iloc[1], 105.0, 99.0)
    assert merged and bottom == 98.5 and big is None


def test_big_fair_value_gap_stays_out_of_the_zone():
    from guard.poi import _with_small_h1_fvg
    df = _ob_frame(93.0)            # gap 93-99 = 6, as big as the order block
    bottom, merged, big = _with_small_h1_fvg(df, df["time"].iloc[1], 105.0, 99.0)
    assert not merged and bottom == 99.0     # zone = order block only, kept moderate
    assert big == (93.0, 99.0)               # the big gap is kept to watch for a reaction


def test_fair_value_gap_zones_only_on_an_impulsive_move():
    from guard.poi import _impulsive
    straight = bars([(100 - 3 * i, 101 - 3 * i, 97 - 3 * i, 97.5 - 3 * i) for i in range(10)])
    assert _impulsive(straight, 0, 9)                     # no lower high on the way down
    bumpy = [(100, 101, 97, 98), (98, 99, 95, 96), (96, 97, 93, 94), (94, 95, 92, 93),
             (93, 98, 92.5, 97), (97, 97.5, 94, 95), (95, 96, 91, 92), (92, 92.5, 88, 89),
             (89, 90, 86, 87), (87, 88, 84, 85)]
    assert not _impulsive(bars(bumpy), 0, 9)              # a lower high = structure


def test_gold_zones_are_order_blocks_unless_impulsive():
    from guard.poi import find_pois, _impulsive
    zones = find_pois("sell", load("D1"), load("H4"))
    kinds = {z["kind"] for z in zones}
    assert "fair value gap" not in kinds                  # no plain gap zones any more
    assert all(k.startswith("order block") or k.endswith("(impulsive move)") for k in kinds)


def test_supply_zone_is_a_base_before_a_strong_drop():
    from guard.poi import _supply_zones
    rows = [(100, 101, 99, 100.5), (99.5, 100.3, 99.4, 100.2),           # 1: up candle, full body
            (100.2, 102.0, 100.0, 100.4), (100.4, 101.8, 100.1, 100.6),  # 2-3: base, small bodies
            (100.6, 100.8, 94.0, 94.5),                                  # 4: strong drop below the base
            (94.5, 95, 92, 92.5), (92.5, 93, 90, 90.5)]
    zones = _supply_zones(bars(rows), 0, 6, a=3.0)
    assert zones and zones[0][1] == 102.0 and zones[0][2] == 100.0      # zone = the base, 100-102
    assert _supply_zones(bars(rows), 0, 6, a=1.0) == []                 # too tall for a moderate zone


def test_supply_demand_zone_only_when_no_order_block_works():
    from guard.poi import pick_zone
    ob = {"top": 6, "bottom": 5, "valid": True, "dead": False, "kind": "order block"}
    sd = {"top": 4, "bottom": 3, "valid": True, "dead": False, "kind": "supply zone", "secondary": True}
    assert pick_zone([sd, ob])[0] is ob                                 # order block first, even if farther
    dead_ob = dict(ob, dead=True)
    zone, broken, _ = pick_zone([sd, dead_ob])
    assert zone is sd and broken == 1                                   # falls back to supply/demand


def _setup(name, aligned, step, dead=False):
    return {"name": name, "direction": "sell", "price": 100.0, "valid": True, "status": "WAIT",
            "trend": {"aligned": aligned, "trend": "down", "bias": "down"},
            "poi": {"top": 110.0, "bottom": 105.0, "dead": dead}, "conf": {"step": step}}


def test_only_high_probability_gets_alerts_the_rest_is_worth_watching():
    from guard import main
    rs = [_setup("XAUUSD", True, 9), _setup("GBPJPY", False, 4), _setup("EURUSD", False, 1),
          {"name": "BTCUSD", "status": "SKIP"}]
    hp, watch = main.watch_lists(rs)
    assert [r["name"] for r in hp] == ["XAUUSD"]
    assert [r["name"] for r in watch] == ["GBPJPY"]              # step 1 = nothing worth your time yet
    text, sig = main.watch_digest(rs)
    assert "Worth watching" in text and "GBPJPY" in text and "XAUUSD" not in text
    s = main.summary(rs, [])
    assert s.index("DAILY + STRUCTURE ALIGNED") < s.index("WORTH WATCHING")
    assert "EURUSD" not in s and "nothing worth your time" in s


def test_chart_shows_entry_and_stop_only_after_cisd(tmp_path, monkeypatch):
    from guard import markup
    drawn = []
    monkeypatch.setattr(markup, "_level", lambda ax, y, text, *a, **k: drawn.append(text) if y is not None else None)
    m = load("H4").tail(60).reset_index(drop=True)
    poi = find_poi("sell", load("D1"), load("H4"))
    r = {"name": "XAUUSD", "direction": "sell", "poi": poi, "conf": {"step": 4, "notes": []},
         "frames": {"H4": m, "H1": m}, "trend": {"zone_tf": "H4"}}
    markup.draw(r, str(tmp_path / "a.png"))
    assert not [t for t in drawn if t.split()[0] in ("Entry", "SL", "TP")]   # zone only before the CISD
    r["conf"] = {"step": 9, "notes": []}
    markup.draw(r, str(tmp_path / "b.png"))
    assert not [t for t in drawn if t.split()[0] in ("Entry", "SL", "TP")]   # new 15m POI, price not back
    r["conf"] = {"step": 10, "tf": "M15", "sweep_path": "first_mitigation", "notes": []}
    r["plan"] = {"entry": poi["bottom"], "stop": poi["top"] * 1.01, "tp": poi["draw"]}
    markup.draw(r, str(tmp_path / "c.png"))
    assert any(t.startswith("Entry") for t in drawn) and any(t.startswith("SL") for t in drawn)


def test_zone_is_an_order_block_inside_premium_never_the_whole_half():
    from guard.poi import find_pois, MAX_ZONE_OF_RANGE
    for z in find_pois("sell", load("D1"), load("H4")):
        assert "moderate_size" in z["checks"]
        if z["valid"]:
            assert z["bottom"] > z["range_eq"]                                  # all of it in premium
            assert z["top"] - z["bottom"] <= MAX_ZONE_OF_RANGE * (z["range_high"] - z["range_low"])


def test_order_block_that_swept_liquidity_is_stronger():
    from guard.poi import _swept_liquidity
    rows = [(10, 11, 9, 10.5), (10.5, 12, 10, 11), (11, 11.5, 10, 10.2), (10.2, 10.8, 9.8, 10.0),
            (10.0, 12.5, 9.9, 11.8), (11.8, 12.0, 10.5, 10.6), (10.6, 10.9, 9.0, 9.2)]
    df = bars(rows)
    assert _swept_liquidity(df, 4, 0)            # bar 4 took out the earlier 12.0 high
    assert not _swept_liquidity(bars([r if i != 4 else (10.0, 11.5, 9.9, 11.0) for i, r in enumerate(rows)]), 4, 0)


def test_alert_shows_strength_and_big_gap_to_watch():
    from guard import main
    r = {"name": "XAUUSD", "direction": "sell", "price": 3600.0, "valid": True,
         "trend": {"bias": "down", "tf": "D1", "zone_tf": "H4", "aligned": True, "trend": "down"},
         "poi": {"top": 3690.0, "bottom": 3650.0, "kind": "order block", "checks": {},
                 "swept_liquidity": True, "watch_fvg": (3600.0, 3650.0),
                 "draw": 3420.0, "bos_level": 3500.0, "atr_h4": 20.0},
         "conf": {"step": 4, "notes": []}}
    full, _ = main.message(r, "in_zone")
    assert "Strong order block" in full
    assert "Big fair value gap at 3,600.00 - 3,650.00" in full and "stays the order block" in full


# ---- Varis: accumulation and distribution entry, roomy stop, spread ----
from guard.confirm import accumulation  # noqa: E402

# 1-hour: price comes up into the 100-110 zone, goes sideways 102-106
# (equal highs and equal lows), then a body closes below the range
ACC = [
    (95, 97, 94, 96), (96, 99, 95, 98.5), (98.5, 103, 98, 102.5),
    (102.5, 106, 102, 105.5), (105.5, 105.8, 103, 103.5), (103.5, 104, 102.1, 102.4),
    (102.4, 105, 102.2, 104.8), (104.8, 106, 104, 104.2), (104.2, 104.5, 102, 102.6),
    (102.6, 105.9, 102.4, 105.6), (105.6, 105.7, 103.5, 103.8),
    (103.8, 104, 99, 99.5),   # breakout: body closes below 102
    (99.5, 100, 97, 97.5),
]


def test_accumulation_entry_sell():
    r = accumulation("sell", bars(ACC), ZONE)
    assert r["step"] == 9 and r["type"] == "accumulation"
    assert r["protected"] == 106.0 and r["accumulation_low"] == 102.0
    b = r["entry_block"]
    assert 102 <= b["bottom"] < b["top"] <= 106


def test_accumulation_buy_is_mirror():
    zb = {"top": -100.0, "bottom": -110.0, "atr_h4": 5.0}
    r = accumulation("buy", mirror(bars(ACC)), zb)
    assert r["step"] == 9
    assert r["protected"] == -106.0 and r["accumulation_low"] == -106.0
    assert r["accumulation_high"] == -102.0


def test_no_accumulation_without_breakout():
    assert accumulation("sell", bars(ACC[:11]), ZONE)["step"] < 9


def test_accumulation_invalid_when_back_above():
    rows = ACC + [(97.5, 107, 97, 106.5)]
    assert accumulation("sell", bars(rows), ZONE)["step"] < 9


def test_stop_has_room_and_spread():
    r = confirm("sell", bars(SELL_PATH), ZONE)
    h4 = bars([(90, 91, 89, 90), (90, 92, 88, 89), (89, 90, 85, 86), (86, 88, 84, 87), (87, 89, 86, 88)])
    acct = {"balance": 100, "risk_pct": 2}
    a = build_plan("sell", r, ZONE, h4, {}, acct)
    b = build_plan("sell", r, ZONE, h4, {"spread": 0.3}, acct)
    assert a["stop"] == pytest.approx(r["protected"] + 0.5)   # 0.1 x 4H ATR of room
    assert b["stop"] == pytest.approx(a["stop"] + 0.3)        # plus the spread
    assert a["stop_zone"] == pytest.approx(110.5)             # covers the whole zone


# ---- external vs internal structure (his AUDUSD 4H example) ----
from guard.structure import structural_bos_events  # noqa: E402


def _walk(points, start=100.0):
    """Candles that walk through the given closes, each about 1.0 tall."""
    rows, p = [], start
    for q in points:
        o, c = p, q
        rows.append((o, max(o, c) + 0.2, min(o, c) - 0.2, c))
        p = q
    return rows


def test_small_4h_pullback_is_internal_not_a_lower_high():
    # drop, a tiny 0.6 bounce (internal), lower, a real 4-point rally (external
    # lower high), then a body close under the leg low = break of structure
    closes = ([99, 98, 97, 96, 95, 94, 93, 92] + [92.6, 92.4] +       # tiny bounce
              [91, 90, 89, 88] + [89, 90, 91, 92] +                   # real pullback to 92
              [91, 90, 89, 88, 87.5])
    df = bars(_walk(closes))
    ev = structural_bos_events(df, 1.0)
    downs = [e for e in ev if e.dir == "down"]
    assert downs, "the close under the leg low is a break of structure"
    last = downs[-1]
    assert df["high"].iloc[last.origin_idx] == pytest.approx(92.2)   # the real rally high
    # the tiny bounce at bar 8-9 never becomes a structure point
    assert all(not (8 <= e.origin_idx <= 9) for e in ev)


def test_wick_under_the_low_is_not_a_break():
    closes = [99, 98, 97, 96, 95, 94, 93, 92, 93, 94, 95, 96]
    rows = _walk(closes) + [(96, 96.2, 91.0, 95.5)]   # wick only below 91.8
    assert [e for e in structural_bos_events(bars(rows), 1.0) if e.dir == "down"] == []


def test_vault_round_trip(tmp_path, monkeypatch):
    from guard import vault
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    (tmp_path / "state.json").write_text('{"sent": []}')
    assert vault.main("seal") == 0
    blob = (tmp_path / "state.json.enc").read_bytes()
    assert blob.startswith(b"SGV1:") and b"sent" not in blob
    (tmp_path / "state.json").write_text("changed")
    assert vault.main("open") == 0
    assert (tmp_path / "state.json").read_text() == '{"sent": []}'
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN")
    assert vault.main("seal") == 1          # no key: never saves plain data


def test_lessons_for_market_and_prompt(monkeypatch):
    from guard import lessons
    taught = [{"market": "AUDUSD", "tf": "4H", "rule": "Use the swing-high order block", "wrong": "zone in the impulse"},
              {"market": None, "rule": "Never trade into news"},
              {"market": "XAUUSD", "rule": "gold only"}]
    mine = lessons.for_market(taught, "AUDUSD")
    assert [l["rule"] for l in mine] == ["Use the swing-high order block", "Never trade into news"]
    text = lessons.as_prompt(mine)
    assert "AUDUSD 4H: Use the swing-high order block (it got wrong: zone in the impulse)" in text
    assert "any pair: Never trade into news" in text
    assert lessons.as_prompt([]) == ""
    # no token: never calls out, never fails
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    lessons._CACHE = None
    assert lessons.load({"chat_bot_url": "https://example.invalid"}) == []
    lessons._CACHE = None


def test_lessons_key_matches_the_chat_bot():
    import hashlib
    # same recipe as worker/src/index.js lessonsKey("t")
    assert hashlib.sha256(b"setup-guard-lessons:t").hexdigest() == \
        "f0b4437157bc270bdf8d031b2cb4248b95cf9a3e6afc339c86b17bc95acb5592"


def test_levels_only_when_price_is_back_in_the_new_15m_poi():
    """Bestie's sequence: zone -> first mitigation -> sweep of it -> 15m failure
    to swing -> 15m CISD -> new 15m POI -> price comes back -> THEN entry/SL/TP."""
    from guard import main
    from guard.plan import levels_ready
    plan = {"entry": 101.0, "stop": 106.0, "tp": 80.0, "t2": 78.0, "rr_tp": 4.2, "rr2": 4.6,
            "invalidation": 112.0}
    block = {"type": "FVG", "bottom": 100.0, "top": 102.0, "time": "x"}
    base = {"name": "XAUUSD", "direction": "sell", "price": 98.0, "valid": True, "strict": True,
            "trend": {"trend": "down", "structure": "down", "aligned": True},
            "poi": {"top": 110.0, "bottom": 104.0, "draw": 78.0, "atr_h4": 5.0, "checks": {}},
            "plan": plan}
    for step in (4, 5, 6, 7, 8, 9):
        r = dict(base, conf={"step": step, "tf": "M15", "sweep_path": "first_mitigation",
                             "entry_block": block, "notes": []})
        assert not levels_ready(r), step
        full, short = main.message(r, main.alert_for(r))
        assert "Stop loss:" not in full and "Take profit" not in full and "Entry:" not in full, step
    r9 = dict(base, conf={"step": 9, "tf": "M15", "sweep_path": "first_mitigation",
                          "entry_block": block, "notes": []})
    full9, _ = main.message(r9, "ready")
    assert "New 15m POI" in full9 and "waiting for price to come back" in full9
    r10 = dict(base, conf=dict(r9["conf"], step=10))
    assert levels_ready(r10)
    full10, _ = main.message(r10, "entry_hit")
    assert "Entry: " in full10 and "Stop loss:" in full10 and "Take profit (exit):" in full10
    assert "price is back in your 15m POI" in full10
    # shortcuts never give levels while your strict sequence is on
    for c in ({"tf": "M30", "sweep_path": "first_mitigation"},
              {"tf": "M15", "sweep_path": "bos_origin"},
              {"tf": "H1", "type": "accumulation"}):
        r = dict(base, conf=dict(r9["conf"], step=10, **c))
        assert not levels_ready(r), c
        assert levels_ready(dict(r, strict=False)), c


def test_strict_confirm_ignores_the_bos_origin_shortcut():
    poi = dict(ZONE, range_high=ZONE["top"] - 0.5)
    strict = confirm("sell", bars(SELL_PATH), poi, allow_bos_origin=False)
    assert strict.get("sweep_path") != "bos_origin"


def test_1h_refinement_takes_the_last_up_candle_at_the_high():
    """A 4H up candle that is all rally on the 1-hour: the 1H order block is the
    last up candle before the drop, at the top - not a candle from the middle."""
    from guard.poi import _refine_with_h1
    t0 = pd.Timestamp("2026-12-01 08:00", tz="UTC")
    rows = [(100, 103, 99.5, 102), (102, 105, 101.5, 104), (104, 108, 103.5, 107),
            (107, 111, 106.5, 110), (110, 110.5, 104, 105), (105, 106, 100, 101),
            (101, 102, 97, 98), (98, 99, 95, 96)]
    h1 = pd.DataFrame([{"time": t0 + pd.Timedelta(hours=i), "open": o, "high": h, "low": l, "close": c}
                       for i, (o, h, l, c) in enumerate(rows)])
    got = _refine_with_h1(h1, t0, 111.0, 99.5)
    assert got is not None
    bottom, top, when = got
    assert (bottom, top) == (106.5, 111.0) and when == t0 + pd.Timedelta(hours=3)
    # nothing smaller to refine to: keep the 4H zone
    assert _refine_with_h1(h1, t0, 111.0, 106.6) is None


def test_alert_asks_you_when_the_bot_is_unsure():
    from guard import main
    r = {"name": "XAUUSD", "direction": "sell", "price": 98.0, "valid": True,
         "trend": {"trend": "down"}, "poi": {"top": 110.0, "bottom": 104.0, "checks": {}},
         "conf": {"step": 5, "notes": []},
         "vision": {"verdict": "wait", "summary": "zone looks off", "problems": []}}
    full, _ = main.message(r, "sweep")
    assert "Swipe-reply with your chart" in full
    r["vision"]["verdict"] = "take"
    assert "Swipe-reply with your chart" not in main.message(r, "sweep")[0]


def _v50(tf):
    df = pd.read_csv(f"tests/fixtures/v50_{tf}.csv")
    df["time"] = pd.to_datetime(df["time"], utc=True)
    return df


def test_v50_poi_is_bestie_order_block_not_the_gap():
    """Bestie's own map (Volatility 50, 4H, Dec 20): POI = the order block from the
    pullback high (~72.6) down to where the drop that broke the BOS at 70.78 began
    (~71.3). The gap under it (~70.1 - 70.95) is a note to watch, never the POI."""
    from guard.poi import find_pois, pick_zone
    zones = find_pois("sell", _v50("D1"), _v50("H4"), _v50("H1"))
    z, broken, nxt = pick_zone(zones)
    assert "order block" in z["kind"]
    assert abs(z["top"] - 72.617) < 0.05 and abs(z["bottom"] - 71.344) < 0.05
    assert z["valid"] and not z["dead"]
    g0, g1 = sorted(z["watch_fvg"])
    assert 70.0 < g0 < g1 < 71.0                                     # the gap, shown as a note only
    assert all(not x.get("note_only") or x is not z for x in zones)


def test_config_lessons_reach_the_chart_check(monkeypatch):
    from guard import lessons
    monkeypatch.setattr(lessons, "_CACHE", None)
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    got = lessons.load({"lessons": [{"market": None, "tf": "4H", "rule": "OB is main"}]})
    assert got and got[0]["rule"] == "OB is main"
    assert "OB is main" in lessons.as_prompt(lessons.for_market(got, "Volatility 50 Index"))
    monkeypatch.setattr(lessons, "_CACHE", None)


def test_same_zone_alert_goes_out_at_most_3_times_while_price_sits_in_it():
    """Dec 21: the hand-set gold zone sent the same alert 6 hours in a row.
    Now: 3 times at most while price stays in the zone; leaving resets it."""
    from guard.main import repeats_left, count_alert
    counts, key = {}, "XAUUSD|sell|3689.64000|3649.97000"
    sent = 0
    for hour in range(6):                       # price sits in the zone all night
        if repeats_left(counts, key, "in_zone", 4):
            count_alert(counts, key, "in_zone"); sent += 1
    assert sent == 3
    assert repeats_left(counts, key, "sweep", 5) == 3          # a new step still gets its alert
    repeats_left(counts, key, "approaching", 3)                 # price left the zone
    assert repeats_left(counts, key, "in_zone", 4) == 3         # next visit starts again
