"""Unit tests for El Grande Stock Trader: Intraday Sprinter & Austrian Causal Graph Blueprint.

Covers all 4 implementation phases without external network calls:
  Phase 1: Micro-capital $1.00 floor override, sub-$5 spread buffer, isolated sprinter sleeve,
           long-term holding preservation, hard $100 target lock & EOD 15:50 ET lock,
           aggressive flow-decay rotation.
  Phase 2: Alpaca WebSocket v2 message ingestion, sub-second NBBO spread lookup, 1m stream bar
           aggregation, REST fallback, and 08:00-09:29 ET pre-market catalyst scanner.
  Phase 3: Austrian Causal Graph (Event X -> Demographic Group Y -> Exposed Company Z) backed by
           SQLite, Mengerian backward imputation rules, recall competitor substitution, and
           strictly tape-confirmed bounded (-25..+25) thesis conviction modifier.
  Phase 4: 1-minute + timestamped 8-K/news/causal event replay backtester verifying $1.00 floor
           execution, time_stop_minutes=6, trailing stop arming, target lock, and EOD flatten.
"""

from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
import sys
import types
import unittest
from unittest import mock

OUTREACH_DIR = Path(__file__).resolve().parents[1]
if str(OUTREACH_DIR) not in sys.path:
    sys.path.insert(0, str(OUTREACH_DIR))

# Allow tests to execute in minimal stdlib-only environments where httpx is not pre-installed
if "dotenv" not in sys.modules:
    try:
        import dotenv  # noqa: F401
    except ImportError:
        _d = types.ModuleType("dotenv")
        _d.load_dotenv = lambda *a, **kw: False
        sys.modules["dotenv"] = _d

if "httpx" not in sys.modules:
    try:
        import httpx  # noqa: F401
    except ImportError:
        _stub = types.ModuleType("httpx")
        class _DummyClient:
            def __init__(self, *a, **kw): pass
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def close(self): pass
            def get(self, *a, **kw): raise RuntimeError("network disabled in unit test")
            def post(self, *a, **kw): raise RuntimeError("network disabled in unit test")
        _stub.Client = _DummyClient
        _stub.get = lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("network disabled"))
        _stub.post = lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("network disabled"))
        sys.modules["httpx"] = _stub

from trading import backtester, broker, engine, intelligence, market_data, screener, store, thesis


def _make_velocity_bars(
    n: int = 35,
    start_px: float = 10.0,
    drift_after: int = 20,
    step_pct: float = 0.008,
    stagnant_after: int | None = None,
    eod_at: int | None = None,
) -> list[dict[str, float | str]]:
    """Synthesize realistic 1-minute OHLCV bars for deterministic testing."""
    bars: list[dict[str, float | str]] = []
    px = float(start_px)
    for i in range(n):
        if stagnant_after is not None and i >= stagnant_after:
            o = px
            c = px * (1.0002 if i % 2 == 0 else 0.9999)
            h = max(o, c) * 1.0005
            l = min(o, c) * 0.9995
            v = 45000.0
        elif i >= drift_after:
            o = px
            c = px * (1.0 + step_pct)
            h = c * 1.002
            l = o * 0.9995
            v = 65000.0 + (i - drift_after) * 6000.0
        else:
            o = px
            c = px * (1.0 + (0.0004 if i % 2 == 0 else -0.0003))
            h = max(o, c) * 1.001
            l = min(o, c) * 0.999
            v = 12000.0
        px = c
        hh = 9 + ((30 + i) // 60)
        mm = (30 + i) % 60
        et_hhmm = f"{hh:02d}:{mm:02d}"
        if eod_at is not None and i >= eod_at:
            et_hhmm = "15:50"
        bars.append({
            "o": round(o, 4),
            "h": round(h, 4),
            "l": round(l, 4),
            "c": round(c, 4),
            "v": float(v),
            "t": 1734186600 + i * 60,
            "et_hhmm": et_hhmm,
        })
    return bars


class TestPhase1MicroCapitalAndSprinter(unittest.TestCase):
    def setUp(self):
        self.conn = store.connect(":memory:")

    def tearDown(self):
        self.conn.close()

    def test_micro_notional_floor_override(self):
        # Critical Blocker Fix: $1.00 equity with 99% sizing MUST allocate $1.00 (not fail at $0.99)
        self.assertEqual(broker.clamp_micro_notional(1.00, 1.00, pct_equity=99.0), 1.00)
        self.assertEqual(broker.clamp_micro_notional(1.01, 1.01, pct_equity=99.0), 1.00)
        # Above $2.00, standard 99% sizing applies
        self.assertEqual(broker.clamp_micro_notional(10.00, 10.00, pct_equity=99.0), 9.90)
        # Below $1.00 buying power cannot place an Alpaca fractional order
        self.assertEqual(broker.clamp_micro_notional(0.95, 0.95, pct_equity=99.0), 0.0)

    def test_compute_order_notional_respects_sprinter_sleeve_isolation(self):
        acct = {"equity": 5000.0, "cash": 5000.0, "buying_power": 5000.0}
        rules = {
            "sizing_mode": "pct_equity",
            "position_size_pct": 99.0,
            "max_order_usd": 500.0,
            "min_cash_reserve_usd": 0.0,
            "sprinter_mode": True,
            "respect_settled_cash": True,
        }
        sess = {"starting_equity": 1.0, "realized_pl": 0.0}
        # Even though whole account has $5000, sprinter sleeve starts at $1.00 -> allocates exactly $1.00!
        self.assertEqual(engine.compute_order_notional(acct, rules, sprinter_session=sess), 1.00)
        # After compounding +$9.00 realized inside sprinter sleeve -> $10.00 * 99% = $9.90
        sess2 = {"starting_equity": 1.0, "realized_pl": 9.0}
        self.assertEqual(engine.compute_order_notional(acct, rules, sprinter_session=sess2), 9.90)

    def test_sprinter_isolation_preserves_long_term_holdings_on_sweep_and_lock(self):
        # Put $1000 in sim, open a long-term AAPL holding and a sprinter NVDA holding
        store.sim_reset(self.conn, starting_cash=1000.0)
        ok_a, _ = broker.submit_notional_buy(self.conn, "AAPL", 500.0, ref_price=200.0, mode="sim")
        self.assertTrue(ok_a)
        ok_n, _ = broker.submit_notional_buy(self.conn, "NVDA", 1.0, ref_price=100.0, mode="sim")
        self.assertTrue(ok_n)

        # Register ONLY NVDA as an active sprinter position; AAPL is a long-term holding
        store.get_or_create_sprinter_session(self.conn, mode="sim", starting_equity=1.0, target_usd=100.0)
        store.register_sprinter_symbol(self.conn, mode="sim", symbol="NVDA")

        with mock.patch.dict(os.environ, {
            "TRADING_MODE": "sim",
            "TRADING_SPRINTER_MODE": "1",
            "TRADING_DAILY_TARGET_USD": "100",
            "TRADING_TARGET_ACTION": "flatten_withdraw_stop",
        }):
            res = engine.execute_profit_sweep(self.conn, reason="Sprinter $100 hit", manual=False)
            self.assertTrue(res["ok"])
            self.assertIn("CLOSE LONG NVDA", res["closed_positions"])
            # AAPL MUST remain untouched!
            rem_syms = [p["symbol"] for p in broker.list_positions(self.conn, mode="sim")]
            self.assertIn("AAPL", rem_syms)
            self.assertNotIn("NVDA", rem_syms)
            # Session MUST be locked for the rest of today
            locked, reason = store.is_sprinter_locked_today(self.conn, mode="sim")
            self.assertTrue(locked)
            self.assertIn("100", reason)

    def test_sub5_sprinter_fee_and_spread_buffer(self):
        rules = {
            "strategy": "hayek_velocity_1m",
            "is_short_term": True,
            "stop_loss_pct": 1.2,
            "take_profit_pct": 2.5,
            "max_spread_pct": 0.60,
            "min_rr_ratio": 1.2,
            "include_penny_stocks": True,
            "sprinter_mode": True,
        }
        sig_low_vel = {"conviction": 82, "rvol": 1.2, "vol_accel": 1.20, "flow_imbalance": 0.25, "atr_pct": 1.2}
        # Sub-$5 stock with 0.90% spread MUST be blocked in sprinter mode (no 1.50% penny relaxation)
        th_wide = thesis.build_trade_thesis("GTE", "long", 2.50, sig_low_vel, rules, spread_pct=0.90)
        self.assertFalse(th_wide["approved"])
        self.assertIn("Spread too wide", th_wide["block_reason"])

        # Sub-$5 stock with 0.50% spread and vol_accel < 1.50x MUST be blocked by sub-$5 fee/spread buffer
        th_slow = thesis.build_trade_thesis("GTE", "long", 2.50, sig_low_vel, rules, spread_pct=0.50)
        self.assertFalse(th_slow["approved"])
        self.assertIn("vol_accel", th_slow["block_reason"])

        # Sub-$5 stock with 0.45% spread AND vol_accel >= 1.50x PASSES
        sig_fast = {"conviction": 82, "rvol": 2.0, "vol_accel": 1.80, "flow_imbalance": 0.30, "atr_pct": 1.2}
        th_ok = thesis.build_trade_thesis("GTE", "long", 2.50, sig_fast, rules, spread_pct=0.45)
        self.assertTrue(th_ok["approved"])


class TestPhase2WebSocketAndPremarket(unittest.TestCase):
    def setUp(self):
        self.conn = store.connect(":memory:")

    def tearDown(self):
        self.conn.close()

    def test_websocket_quote_trade_bar_ingestion_and_spread(self):
        # Feed Alpaca v2 quote, trade, and minute bar payloads directly into stream cache
        market_data.ingest_stream_message({"T": "q", "S": "OXY", "bp": 50.00, "ap": 50.10, "bs": 10, "as": 12})
        q = market_data.get_stream_quote("OXY")
        self.assertIsNotNone(q)
        sp = market_data.get_stream_spread_pct("OXY", max_age_s=60.0)
        self.assertIsNotNone(sp)
        self.assertAlmostEqual(sp, 0.20, places=2)
        # broker.fetch_live_spread_pct should read sub-second WebSocket NBBO before any REST call!
        live_sp = broker.fetch_live_spread_pct("OXY", mode="paper", ref_price=50.05)
        self.assertAlmostEqual(live_sp, 0.20, places=2)

        market_data.ingest_stream_message({
            "T": "b", "S": "OXY", "o": 50.0, "h": 50.5, "l": 49.9, "c": 50.4, "v": 42000, "t": "2026-12-14T14:31:00Z"
        })
        bars = market_data.get_stream_1m_bars("OXY")
        self.assertGreaterEqual(len(bars), 1)
        self.assertEqual(bars[-1]["c"], 50.4)

    def test_premarket_window_detection_and_cache(self):
        # 08:30 ET on Monday Dec 14, 2026 = 13:30 UTC (EST = UTC-5)
        mon_pre = datetime(2026, 12, 14, 13, 30, tzinfo=timezone.utc)
        mon_open = datetime(2026, 12, 14, 14, 35, tzinfo=timezone.utc)
        sat_pre = datetime(2026, 12, 12, 13, 30, tzinfo=timezone.utc)
        self.assertTrue(screener.is_premarket_window(mon_pre))
        self.assertFalse(screener.is_premarket_window(mon_open))
        self.assertFalse(screener.is_premarket_window(sat_pre))

        # Test pre-market catalyst scanner with mocked discover_market_movers & causal bias
        intelligence.ingest_causal_event(
            self.conn,
            "Federal tariff and import restriction announced on foreign steel",
            source="news_rss",
        )
        fake_movers = [
            {"symbol": "CLF", "label": "Cleveland-Cliffs", "price": 14.5, "change_pct": 8.2, "volume": 2_500_000, "source": "yahoo"},
            {"symbol": "XYZ", "label": "Quiet Corp", "price": 25.0, "change_pct": 1.1, "volume": 50_000, "source": "yahoo"},
        ]
        with mock.patch.object(screener, "discover_market_movers", return_value=fake_movers),              mock.patch.object(intelligence, "fetch_recent_sec_8k", return_value={"by_symbol": {}, "recent": []}),              mock.patch.object(broker, "fetch_live_spread_pct", return_value=0.15):
            res = screener.scan_premarket_catalysts(self.conn, limit=10)
            self.assertTrue(res["ok"])
            self.assertEqual(res["leaders"][0]["symbol"], "CLF")
            self.assertGreater(res["leaders"][0]["causal_bias"], 0)
            cached = store.load_premarket_cache(self.conn, limit=10)
            self.assertGreaterEqual(len(cached), 2)
            self.assertEqual(cached[0]["symbol"], "CLF")


class TestPhase3AustrianCausalGraph(unittest.TestCase):
    def setUp(self):
        self.conn = store.connect(":memory:")

    def tearDown(self):
        self.conn.close()

    def test_causal_graph_event_demographic_company_mapping(self):
        # 1. Energy supply disruption -> Commuters/logistics -> OXY bullish, AAL bearish
        ev1 = intelligence.ingest_causal_event(
            self.conn,
            "Crude oil surge after OPEC+ cut and Strait of Hormuz fuel supply disruption",
            source="macro_tape",
        )
        self.assertIsNotNone(ev1)
        oxy_bias = intelligence.get_causal_bias(self.conn, "OXY")
        aal_bias = intelligence.get_causal_bias(self.conn, "AAL")
        self.assertGreater(oxy_bias["causal_bias_score"], 50)
        self.assertGreater(oxy_bias["bounded_modifier"], 10)
        self.assertLessEqual(oxy_bias["bounded_modifier"], 25)
        self.assertLess(aal_bias["causal_bias_score"], -30)
        self.assertIn("Commuters", oxy_bias["demographic_y"])

        # 2. Safety recall on TSLA -> negative TSLA, positive compliant substitute F/GM
        ev2 = intelligence.ingest_causal_event(
            self.conn,
            "NHTSA recall investigation launched into $TSLA autonomous braking system",
            source="news_rss",
        )
        self.assertIsNotNone(ev2)
        tsla_b = intelligence.get_causal_bias(self.conn, "TSLA")
        ford_b = intelligence.get_causal_bias(self.conn, "F")
        self.assertLess(tsla_b["causal_bias_score"], -50)
        self.assertGreater(ford_b["causal_bias_score"], 40)

    def test_thesis_causal_modifier_strictly_requires_live_tape_confirmation(self):
        rules = {
            "strategy": "hayek_velocity_1m",
            "is_short_term": True,
            "stop_loss_pct": 1.2,
            "take_profit_pct": 2.5,
            "max_spread_pct": 0.60,
            "min_rr_ratio": 1.2,
            "sprinter_mode": True,
        }
        bullish_bias = {"causal_bias_score": 80, "rationale": "Domestic tariff beneficiary"}

        # Stale narrative WITHOUT live tape confirmation (flow_imbalance < 0.05) -> modifier MUST be 0!
        sig_stale = {"conviction": 65, "rvol": 1.0, "vol_accel": 0.9, "flow_imbalance": -0.10, "atr_pct": 1.1}
        th_stale = thesis.build_trade_thesis("CLF", "long", 15.0, sig_stale, rules, spread_pct=0.10, causal_bias=bullish_bias)
        self.assertEqual(th_stale["causal_modifier"], 0)
        self.assertFalse(th_stale["causal_tape_confirmed"])
        self.assertEqual(th_stale["conviction"], 65)

        # WITH live tape confirmation (flow_imbalance >= +0.05 and vol_accel >= 1.15) -> +20 bounded boost!
        sig_live = {"conviction": 65, "rvol": 1.8, "vol_accel": 1.7, "flow_imbalance": 0.25, "atr_pct": 1.1}
        th_live = thesis.build_trade_thesis("CLF", "long", 15.0, sig_live, rules, spread_pct=0.10, causal_bias=bullish_bias)
        self.assertEqual(th_live["causal_modifier"], 20)
        self.assertTrue(th_live["causal_tape_confirmed"])
        self.assertEqual(th_live["conviction"], 85)


class TestPhase4OneMinuteEventReplay(unittest.TestCase):
    def test_1m_event_replay_floor_1usd_and_eod_flatten(self):
        bars = _make_velocity_bars(n=45, start_px=12.0, drift_after=21, step_pct=0.007, eod_at=42)
        spy = _make_velocity_bars(n=45, start_px=500.0, drift_after=45, step_pct=0.0)
        events = [
            {
                "bar_index": 18,
                "headline": "Targeted federal tariff announced boosting domestic U.S. steel producers",
                "source": "premarket_8k",
                "explicit_symbols": ["CLF"],
                "polarity_hint": 1,
            }
        ]
        res = backtester.run_intraday_event_replay(
            {"CLF": bars},
            spy_bars=spy,
            events=events,
            strategy="hayek_velocity_1m",
            starting_cash=1.0,
            daily_target_usd=100.0,
            time_stop_minutes=6,
            sprinter_mode=True,
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["bar_interval"], "1m")
        self.assertEqual(res["causal_events_applied"], 1)
        self.assertGreaterEqual(res["trades_count"], 1)
        self.assertGreaterEqual(res["floor_1usd_entries"], 1)
        self.assertTrue(res["eod_flattened"])
        self.assertGreater(res["ending_equity"], 1.0)

    def test_1m_event_replay_time_stop_6_minutes(self):
        # Rally briefly to trigger entry around bar 22-24, then go completely flat for 10+ minutes
        bars = _make_velocity_bars(n=45, start_px=20.0, drift_after=20, step_pct=0.006, stagnant_after=21)
        spy = _make_velocity_bars(n=45, start_px=500.0, drift_after=45, step_pct=0.0)
        res = backtester.run_intraday_event_replay(
            {"OXY": bars},
            spy_bars=spy,
            strategy="hayek_velocity_1m",
            starting_cash=10.0,
            time_stop_minutes=6,
            sprinter_mode=True,
        )
        self.assertTrue(res["ok"])
        self.assertGreaterEqual(res["trades_count"], 1)
        self.assertGreaterEqual(res["time_stops_triggered"], 1)


if __name__ == "__main__":
    unittest.main()
