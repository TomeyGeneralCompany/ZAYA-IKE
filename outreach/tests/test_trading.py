"""End-to-end unit tests for El Grande Stock Trader.

Covers both:
- Short-term 5-minute 2-way intraday trading (LONG & SHORT, live mover screener,
  leveraged/inverse ETFs, $1 -> $100 fractional % compounding, trailing stop-loss,
  Alpaca shortable/ETB checks)
- Long-term daily strategies (SMA momentum, RSI mean-reversion, Dividend DCA,
  hard risk guardrails, circuit breaker, UI secret masking, companion feed)
"""

from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

OUTREACH_DIR = Path(__file__).resolve().parent.parent
DESK_DIR = OUTREACH_DIR.parent / "integrations" / "all_by_devoll"
for p in (str(OUTREACH_DIR), str(DESK_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)


class TradingTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self._orig_env = dict(os.environ)
        os.environ["OUTLEAD_HOME"] = str(self.tmp / "outreach")
        os.environ["OUTLEAD_ENV_FILE"] = str(self.tmp / "cfg" / "desk.env")
        os.environ["SMTP_EMAIL"] = "owner@tomeygeneral.example"
        os.environ["SMTP_APP_PASSWORD"] = "app-pass-1234"
        os.environ["ACQ_ALERT_EMAIL"] = "owner@tomeygeneral.example"
        os.environ["TRADING_MODE"] = "sim"
        os.environ["TRADING_STRATEGY"] = "momentum_sma"
        os.environ["TRADING_DISCOVER_MOVERS"] = "0"
        os.environ["TRADING_USE_LIVE_INTEL"] = "0"
        os.environ["TRADING_SIZING_MODE"] = "fixed_usd"
        os.environ["TRADING_MAX_ORDER_USD"] = "500"
        os.environ["TRADING_MIN_CASH_RESERVE_USD"] = "5000"
        os.environ["TRADING_MAX_POSITIONS"] = "4"
        os.environ["TRADING_MAX_DAILY_ORDERS"] = "5"
        os.environ["TRADING_DAILY_LOSS_LIMIT_PCT"] = "2.0"
        os.environ["TRADING_STOP_LOSS_PCT"] = "5.0"
        os.environ["TRADING_TAKE_PROFIT_PCT"] = "10.0"
        os.environ["TRADING_TRAILING_STOP_PCT"] = "0.0"
        os.environ["TRADING_FLATTEN_EOD"] = "0"
        (self.tmp / "outreach").mkdir(parents=True, exist_ok=True)
        (self.tmp / "cfg").mkdir(parents=True, exist_ok=True)

        import config
        from storage import store as base_store

        self._orig_cfg_db = config.DB_PATH
        self._orig_store_db = base_store.DB_PATH
        config.DB_PATH = self.tmp / "outreach" / "leads.db"
        base_store.DB_PATH = config.DB_PATH

        import office_settings

        self._orig_home_cfg = office_settings.HOME_CONFIG
        office_settings.HOME_CONFIG = self.tmp / "cfg" / "desk.env"

    def tearDown(self) -> None:
        import config
        from storage import store as base_store
        import office_settings

        office_settings.HOME_CONFIG = self._orig_home_cfg
        config.DB_PATH = self._orig_cfg_db
        base_store.DB_PATH = self._orig_store_db
        os.environ.clear()
        os.environ.update(self._orig_env)
        if hasattr(config, "reload_runtime_settings"):
            config.reload_runtime_settings()
        self._tmp.cleanup()

    def test_indicators_and_three_strategies(self) -> None:
        from trading import market_data

        # Gentle uptrend with mild pullback so price > SMA20 > SMA50 and RSI in 40..68
        uptrend = [100.0 + i * 0.5 for i in range(45)] + [122.0, 121.0, 122.5, 121.8, 123.0, 122.2, 123.5, 122.8, 124.0, 123.4]
        sig_mom = market_data.evaluate_signal(uptrend, strategy="momentum_sma")
        self.assertEqual(sig_mom["signal"], "BUY")
        self.assertGreater(sig_mom["sma20"], sig_mom["sma50"])

        # Clear downtrend triggers SELL on momentum_sma
        downtrend = [150.0 - i * 0.8 for i in range(55)]
        sig_down = market_data.evaluate_signal(downtrend, strategy="momentum_sma")
        self.assertEqual(sig_down["signal"], "SELL")

        # Oversold dip near SMA50 triggers BUY on mean_reversion_rsi
        dip = [100.0 + i * 0.4 for i in range(42)] + [117.0, 116.5, 116.0, 115.2, 114.6, 114.0, 113.4, 112.9, 112.4, 112.0, 111.5, 111.2, 110.9]
        sig_mr = market_data.evaluate_signal(dip, strategy="mean_reversion_rsi")
        self.assertEqual(sig_mr["signal"], "BUY")
        self.assertLessEqual(sig_mr["rsi14"], 36.0)

        # Dividend DCA buys on non-overbought days
        sig_dca = market_data.evaluate_signal(uptrend, strategy="dividend_dca")
        self.assertEqual(sig_dca["signal"], "BUY")

    def test_hard_risk_guardrails_and_circuit_breaker(self) -> None:
        from trading import engine, store as trading_store

        conn = trading_store.connect()
        try:
            rules = engine.active_rules()
            acct = {"connected": True, "cash": 5200.0, "buying_power": 5200.0, "equity": 25000.0, "day_pl_pct": 0.0}

            # 1. Exceeds max_order_usd ($500)
            ok, reason = engine.check_buy_guardrails(conn, symbol="SPY", notional_usd=750.0, account=acct, positions=[], rules=rules)
            self.assertFalse(ok)
            self.assertIn("Max Position Order", reason)

            # 2. Would breach protected cash reserve floor ($5,000)
            ok2, reason2 = engine.check_buy_guardrails(conn, symbol="SPY", notional_usd=300.0, account=acct, positions=[], rules=rules)
            self.assertFalse(ok2)
            self.assertIn("Cash Reserve Floor", reason2)

            # 3. Daily loss circuit breaker (-2.5% <= -2.0%)
            acct_loss = {"connected": True, "cash": 20000.0, "buying_power": 20000.0, "equity": 24375.0, "day_pl_pct": -2.5}
            ok3, reason3 = engine.check_buy_guardrails(conn, symbol="SPY", notional_usd=250.0, account=acct_loss, positions=[], rules=rules)
            self.assertFalse(ok3)
            self.assertIn("Circuit Breaker", reason3)

            # 4. Max open positions reached (4/4)
            acct_ok = {"connected": True, "cash": 20000.0, "buying_power": 20000.0, "equity": 25000.0, "day_pl_pct": 0.2}
            four_pos = [{"symbol": s} for s in ("SPY", "QQQ", "VOO", "SCHD")]
            ok4, reason4 = engine.check_buy_guardrails(conn, symbol="AAPL", notional_usd=250.0, account=acct_ok, positions=four_pos, rules=rules)
            self.assertFalse(ok4)
            self.assertIn("Max Open Positions", reason4)
        finally:
            conn.close()

    def test_simulator_autopilot_stoploss_alpaca_and_ui(self) -> None:
        from sequencer.mailer import SendResult
        from trading import broker, engine, store as trading_store
        from webui.app import app

        conn = trading_store.connect()
        try:
            # Verify seeded default watchlist & default $100 simulator account, then reset to $25k for legacy test
            wl = trading_store.list_watchlist(conn)
            self.assertGreaterEqual(len(wl), 6)
            acct0 = broker.get_account(conn, mode="sim")
            self.assertEqual(acct0["equity"], 1.0)
            trading_store.sim_reset(conn, 25000.0)
            self.assertEqual(broker.get_account(conn, mode="sim")["equity"], 25000.0)

            # Buy SPY in simulator & ensure AAPL is on watchlist for legacy momentum BUY test
            trading_store.upsert_watchlist_symbol(conn, "AAPL", "Apple Inc.")
            trading_store.sim_buy(conn, "SPY", 500.0, 500.0)  # 1 share @ $500
            uptrend_aapl = [100.0 + i * 0.5 for i in range(45)] + [122.0, 121.0, 122.5, 121.8, 123.0, 122.2, 123.5, 122.8, 124.0, 123.4]
            dropped_spy = [500.0] * 50 + [460.0]

            def _fake_closes(sym, client=None):
                if sym == "SPY":
                    return dropped_spy, "nasdaq"
                if sym == "AAPL":
                    return uptrend_aapl, "yahoo"
                return [100.0] * 55, "yahoo"

            os.environ["TRADING_AUTOPILOT_ENABLED"] = "1"
            with patch("trading.market_data.fetch_daily_closes", side_effect=_fake_closes), \
                 patch("sequencer.mailer.send_email", return_value=SendResult(status="sent")) as m_mail:
                tick = engine.run_tick(conn, force=True, ignore_market_hours=True)
                self.assertTrue(tick["ok"])
                self.assertTrue(tick["ran"])
                self.assertGreaterEqual(tick["orders"], 2)  # SELL SPY stop-loss + BUY AAPL
                self.assertTrue(any("CLOSE LONG SPY" in o and "Stop-Loss" in o for o in tick["order_list"]), tick["order_list"])
                self.assertTrue(any("BUY AAPL" in o for o in tick["order_list"]))
                self.assertEqual(m_mail.call_count, 1)

            # Verify Alpaca Paper REST routing & symbol-scoped position close
            os.environ["ALPACA_API_KEY"] = "PKTEST12345"
            os.environ["ALPACA_API_SECRET"] = "SECRETTEST12345"
            mock_buy_resp = MagicMock(status_code=200)
            mock_buy_resp.json.return_value = {"id": "alp-ord-1", "status": "accepted", "qty": "2.0", "filled_avg_price": "125.0"}
            with patch("httpx.post", return_value=mock_buy_resp) as m_post:
                ok_b, info_b = broker.submit_notional_buy(conn, "AAPL", 250.0, ref_price=125.0, mode="paper")
                self.assertTrue(ok_b)
                self.assertEqual(info_b["broker_order_id"], "alp-ord-1")
                self.assertIn("paper-api.alpaca.markets/v2/orders", m_post.call_args[0][0])

            mock_cls_resp = MagicMock(status_code=200, text='{"id":"alp-cls-1","status":"accepted"}', headers={"content-type": "application/json"})
            mock_cls_resp.json.return_value = {"id": "alp-cls-1", "status": "accepted", "qty": "2.0"}
            with patch("httpx.delete", return_value=mock_cls_resp) as m_del:
                ok_c, _ = broker.close_position(conn, "AAPL", ref_price=125.0, mode="paper")
                self.assertTrue(ok_c)
                self.assertEqual(m_del.call_count, 1)
                self.assertIn("/v2/positions/AAPL", m_del.call_args[0][0])
                self.assertEqual(m_del.call_args[1]["params"], {"cancel_orders": "true"})
        finally:
            conn.close()

        # Verify Flask /trading UI, settings masking, watchlist API, and /api/acquisitions/companion feed
        client = app.test_client()
        r_set = client.post("/api/trading/settings", json={
            "mode": "sim",
            "strategy": "dividend_dca",
            "max_order_usd": "300",
            "min_cash_reserve_usd": "2000",
            "max_positions": "bad",
            "alpaca_api_key": "PK_HIDDEN_KEY",
            "alpaca_api_secret": "SUPER_SECRET_VALUE",
        })
        self.assertEqual(r_set.status_code, 200)
        self.assertTrue(r_set.get_json()["ok"])

        r_page = client.get("/trading")
        self.assertEqual(r_page.status_code, 200)
        self.assertIn(b"Stock Trader", r_page.data)
        self.assertNotIn(b"SUPER_SECRET_VALUE", r_page.data)
        self.assertNotIn(b"PK_HIDDEN_KEY", r_page.data)

        r_wl = client.post("/api/trading/watchlist", json={"symbol": "VTI", "label": "Total US Market"})
        self.assertEqual(r_wl.status_code, 200)
        self.assertEqual(r_wl.get_json()["symbol"], "VTI")

        r_comp = client.get("/api/acquisitions/companion")
        self.assertEqual(r_comp.status_code, 200)
        comp = r_comp.get_json()
        self.assertTrue(comp["ok"])
        self.assertIn("trading", comp)
        self.assertEqual(comp["trading"]["mode"], "sim")
        self.assertGreater(comp["trading"]["equity"], 20000.0)

    def test_v23_short_term_intraday_shorting_trailing_stop_and_one_dollar_compounding(self) -> None:
        from sequencer.mailer import SendResult
        from trading import broker, engine, market_data, screener, store as trading_store
        from webui.app import app

        # 1. Verify screener filters SPAC warrants & includes leveraged/inverse ETFs
        yahoo_payload = {
            "finance": {
                "result": [{
                    "quotes": [
                        {"symbol": "STNG", "shortName": "Scorpio Tankers Inc", "regularMarketPrice": 62.5, "regularMarketChangePercent": 8.4, "regularMarketVolume": 1500000},
                        {"symbol": "EVRLW", "shortName": "Bad Warrant", "regularMarketPrice": 2.1, "regularMarketChangePercent": 25.0, "regularMarketVolume": 900000},
                        {"symbol": "FRO", "shortName": "Frontline plc", "regularMarketPrice": 24.0, "regularMarketChangePercent": -6.2, "regularMarketVolume": 2200000},
                    ]
                }]
            }
        }
        mock_y = MagicMock(status_code=200)
        mock_y.json.return_value = yahoo_payload
        with patch("trading.screener._fetch_alpaca_movers", return_value=[]), \
             patch("httpx.Client.get", return_value=mock_y):
            movers = screener.discover_market_movers(limit=20, include_leveraged=True)
        syms = [m["symbol"] for m in movers]
        self.assertIn("STNG", syms)
        self.assertIn("FRO", syms)
        self.assertNotIn("EVRLW", syms)  # 5-letter warrant filtered out
        self.assertIn("SQQQ", syms)      # 3x inverse ETF included

        # 2. Verify 5-min intraday 2-way LONG & SHORT signals (intraday_scalp_both, orb_breakout, vwap_reversion)
        bull_closes = [100.0, 100.2, 99.9, 100.1, 100.3, 100.0]
        px = 100.3
        for i in range(30):
            px += 0.45 if i % 3 != 1 else -0.35
            bull_closes.append(round(px, 2))
        bull_bars = [
            {"o": c - 0.1, "h": c + 0.2, "l": c - 0.2, "c": c, "v": 450000.0 if i >= 33 else 100000.0}
            for i, c in enumerate(bull_closes)
        ]
        sig_long = market_data.evaluate_intraday_signal(bull_bars, strategy="intraday_scalp_both", allow_short=True)
        self.assertEqual(sig_long["signal"], "BUY")
        self.assertGreaterEqual(sig_long["conviction"], 55)
        sig_orb_long = market_data.evaluate_intraday_signal(bull_bars, strategy="orb_breakout", allow_short=True)
        self.assertEqual(sig_orb_long["signal"], "BUY")

        bear_closes = [100.0, 99.8, 100.1, 99.9, 99.7, 100.0]
        px = 99.7
        for i in range(30):
            px += -0.45 if i % 3 != 1 else 0.35
            bear_closes.append(round(px, 2))
        bear_bars = [
            {"o": c + 0.1, "h": c + 0.2, "l": c - 0.2, "c": c, "v": 450000.0 if i >= 33 else 100000.0}
            for i, c in enumerate(bear_closes)
        ]
        sig_short = market_data.evaluate_intraday_signal(bear_bars, strategy="intraday_scalp_both", allow_short=True)
        self.assertEqual(sig_short["signal"], "SHORT")
        self.assertLessEqual(sig_short["conviction"], -55)
        sig_orb_short = market_data.evaluate_intraday_signal(bear_bars, strategy="orb_breakout", allow_short=True)
        self.assertEqual(sig_orb_short["signal"], "SHORT")

        # VWAP reversion extreme flush snapback LONG
        flush_bars = [{"o": 100.0, "h": 100.3, "l": 99.7, "c": 100.0, "v": 100000.0} for _ in range(30)]
        for drop in (99.0, 97.8, 96.5, 95.0, 93.2, 91.0):
            flush_bars.append({"o": drop + 0.5, "h": drop + 0.6, "l": drop - 0.2, "c": drop, "v": 250000.0})
        sig_rev = market_data.evaluate_intraday_signal(flush_bars, strategy="vwap_reversion", allow_short=True)
        self.assertEqual(sig_rev["signal"], "BUY")

        # 3. $1.00 -> $100 Challenge via /api/trading/sim/reset + fractional SHORT + compounding + trailing stop
        client = app.test_client()
        r_rst = client.post("/api/trading/sim/reset", json={"amount": 1.0})
        self.assertEqual(r_rst.status_code, 200)
        self.assertEqual(r_rst.get_json()["amount"], 1.0)

        r_set = client.post("/api/trading/settings", json={
            "mode": "sim",
            "strategy": "intraday_scalp_both",
            "allow_short": "1",
            "discover_movers": "0",
            "use_live_intel": "0",
            "include_leveraged": "1",
            "sizing_mode": "pct_equity",
            "position_size_pct": "50",
            "max_order_usd": "500",
            "min_cash_reserve_usd": "0",
            "max_positions": "5",
            "max_daily_orders": "20",
            "stop_loss_pct": "3.0",
            "take_profit_pct": "25.0",
            "trailing_stop_pct": "2.0",
            "daily_loss_limit_pct": "10.0",
            "flatten_eod": "0",
            "pdt_guard": "0",
            "poll_seconds": "60",
        })
        self.assertEqual(r_set.status_code, 200)

        conn = trading_store.connect()
        try:
            # Verify $1.00 fractional SHORT entry profits when stock drops 10% ($10 -> $9) -> equity grows to $1.10!
            ok_sh, info_sh = broker.submit_short_entry(conn, "FRO", 1.0, ref_price=10.0, mode="sim")
            self.assertTrue(ok_sh)
            self.assertEqual(info_sh["side"], "short")
            trading_store.update_watchlist_quote(conn, "FRO", last_price=9.0, change_pct=-10.0, sma20=9.5, sma50=9.8, rsi14=32.0, signal="SHORT", reason="Drop")
            acct_up = broker.get_account(conn, mode="sim")
            self.assertAlmostEqual(acct_up["equity"], 1.10, places=2)
            pos_list = broker.list_positions(conn, mode="sim")
            self.assertEqual(pos_list[0]["side"], "short")
            self.assertGreater(pos_list[0]["unrealized_pl"], 0.0)

            # Seed trough at $9.00 (+10% gain on short), then bounce price to $9.25 (+2.78% adverse > 2% trailing stop)
            trading_store.update_position_peak(conn, "FRO", "short", 9.0)
            bounce_bars = [{"o": 9.25, "h": 9.3, "l": 9.2, "c": 9.25, "v": 100000.0} for _ in range(36)]

            def _fake_intraday(sym, interval="5m", client=None):
                if sym == "FRO":
                    return bounce_bars, "yahoo_5m"
                if sym == "NVDA":
                    return bull_bars, "yahoo_5m"
                if sym == "SQQQ":
                    return bear_bars, "yahoo_5m"
                return [{"o": 100.0, "h": 100.1, "l": 99.9, "c": 100.0, "v": 50000.0} for _ in range(36)], "yahoo_5m"

            trading_store.upsert_watchlist_symbol(conn, "FRO", "Frontline")
            trading_store.upsert_watchlist_symbol(conn, "NVDA", "NVIDIA")
            trading_store.upsert_watchlist_symbol(conn, "SQQQ", "3x Inverse QQQ")
            os.environ["TRADING_AUTOPILOT_ENABLED"] = "1"
            with patch("trading.market_data.fetch_intraday_bars", side_effect=_fake_intraday), \
                 patch("sequencer.mailer.send_email", return_value=SendResult(status="sent")):
                tick = engine.run_tick(conn, force=True, ignore_market_hours=True)
                self.assertTrue(tick["ok"])
                self.assertTrue(any("CLOSE SHORT FRO" in o and "Trailing Stop" in o for o in tick["order_list"]), tick["order_list"])
                # After covering FRO at $5.20, equity is ~$1.48 and engine enters NVDA LONG (~$1.00 floor)
                self.assertTrue(any("BUY NVDA" in o or "SHORT SQQQ" in o for o in tick["order_list"]), tick["order_list"])

            # Verify Alpaca shortable/ETB check & whole-share rounding on direct short
            os.environ["ALPACA_API_KEY"] = "PKTEST12345"
            os.environ["ALPACA_API_SECRET"] = "SECRETTEST12345"
            mock_asset = MagicMock(status_code=200)
            mock_asset.json.return_value = {"tradable": True, "shortable": True, "easy_to_borrow": True}
            mock_short_ord = MagicMock(status_code=200)
            mock_short_ord.json.return_value = {"id": "alp-sh-1", "status": "accepted", "qty": "3", "filled_avg_price": "20.0"}
            with patch("httpx.get", return_value=mock_asset), patch("httpx.post", return_value=mock_short_ord) as m_post:
                ok_alp_sh, info_alp_sh = broker.submit_short_entry(conn, "FRO", 65.0, ref_price=20.0, mode="paper")
                self.assertTrue(ok_alp_sh)
                self.assertEqual(info_alp_sh["broker_order_id"], "alp-sh-1")
                sent_body = m_post.call_args[1]["json"]
                self.assertEqual(sent_body["side"], "sell")
                self.assertEqual(sent_body["qty"], "3")
        finally:
            conn.close()

        # Verify manual SHORT order API & rendered v0.23 UI controls
        trading_store_conn = trading_store.connect()
        try:
            trading_store.sim_reset(trading_store_conn, 50.0)
            trading_store.upsert_watchlist_symbol(trading_store_conn, "TSLA", "Tesla")
            trading_store.update_watchlist_quote(
                trading_store_conn, "TSLA", last_price=200.0, change_pct=-4.2,
                sma20=205.0, sma50=210.0, rsi14=38.0, signal="SHORT", reason="Breakdown",
                vwap=204.0, rvol=2.1, atr_pct=3.4, conviction=-75,
            )
        finally:
            trading_store_conn.close()

        r_sh = client.post("/api/trading/order", json={"symbol": "TSLA", "side": "short", "notional_usd": "10"})
        self.assertEqual(r_sh.status_code, 200)
        self.assertTrue(r_sh.get_json()["ok"])

        r_html = client.get("/trading")
        self.assertEqual(r_html.status_code, 200)
        self.assertIn(b"$1 Challenge", r_html.data)
        self.assertIn(b"SHORT-TERM 5M", r_html.data)
        self.assertIn(b"Cover Short", r_html.data)


    def test_v24_hayek_price_discovery_and_100_dollar_auto_sweep(self) -> None:
        from sequencer.mailer import SendResult
        from trading import broker, engine, market_data, store as trading_store
        from webui.app import app

        # 1. Verify Hayekian Price-Discovery model (real local dispersion vs macro drift & noise chop)
        bull = [{"o": 100.0, "h": 100.2, "l": 99.8, "c": 100.0, "v": 100000.0} for _ in range(25)]
        px = 100.0
        for i in range(8):
            px += 0.45
            bull.append({"o": px - 0.35, "h": px + 0.05, "l": px - 0.40, "c": px, "v": 300000.0 if i >= 4 else 150000.0})
        sig_l = market_data.evaluate_intraday_signal(
            bull, strategy="hayek_price_discovery", allow_short=True, bench_ret_short=0.1, bench_ret_session=0.2
        )
        self.assertEqual(sig_l["signal"], "BUY")
        self.assertGreaterEqual(sig_l["conviction"], 80)

        # Strip out top-down macro drift when SPY rallied equally -> HOLD
        sig_macro = market_data.evaluate_intraday_signal(
            bull, strategy="hayek_price_discovery", allow_short=True, bench_ret_short=3.6, bench_ret_session=3.8
        )
        self.assertEqual(sig_macro["signal"], "HOLD")

        # Strong downward local dispersion -> SHORT
        bear = [{"o": 100.0, "h": 100.2, "l": 99.8, "c": 100.0, "v": 100000.0} for _ in range(25)]
        px = 100.0
        for i in range(8):
            px -= 0.45
            bear.append({"o": px + 0.35, "h": px + 0.40, "l": px - 0.05, "c": px, "v": 300000.0 if i >= 4 else 150000.0})
        sig_s = market_data.evaluate_intraday_signal(
            bear, strategy="hayek_price_discovery", allow_short=True, bench_ret_short=-0.1, bench_ret_session=-0.1
        )
        self.assertEqual(sig_s["signal"], "SHORT")
        self.assertLessEqual(sig_s["conviction"], -80)

        # Corrupted/noisy chop rejected -> HOLD
        chop = [{"o": 100.0, "h": 101.0, "l": 99.0, "c": 100.0 + (0.6 if i % 2 == 0 else -0.6), "v": 150000.0} for i in range(30)]
        sig_c = market_data.evaluate_intraday_signal(chop, strategy="hayek_price_discovery", allow_short=True)
        self.assertEqual(sig_c["signal"], "HOLD")

        # 2. Configure Hayek + $100 auto-flatten & profit sweep via /api/trading/settings
        client = app.test_client()
        r_set = client.post("/api/trading/settings", json={
            "mode": "sim",
            "strategy": "hayek_price_discovery",
            "allow_short": "1",
            "discover_movers": "0",
            "use_live_intel": "0",
            "sizing_mode": "pct_equity",
            "position_size_pct": "50",
            "max_order_usd": "500",
            "min_cash_reserve_usd": "0",
            "daily_target_usd": "100.0",
            "target_reset_base_usd": "1.0",
            "target_action": "flatten_sweep_pause",
        })
        self.assertEqual(r_set.status_code, 200)
        self.assertTrue(r_set.get_json()["ok"])

        # 3. $1.00 -> $105.00 triggers auto-flatten + $104.00 Profit Vault sweep + same-day lock!
        conn = trading_store.connect()
        try:
            acct0 = broker.get_account(conn, mode="sim")
            self.assertEqual(acct0["equity"], 1.0)
            ok_b, _ = broker.submit_notional_buy(conn, "STNG", 1.0, ref_price=1.0, mode="sim")
            self.assertTrue(ok_b)
            trading_store.upsert_watchlist_symbol(conn, "STNG", "Scorpio Tankers")

            bars_105 = [{"o": 105.0, "h": 105.5, "l": 104.5, "c": 105.0, "v": 200000.0} for _ in range(30)]
            bars_spy = [{"o": 500.0, "h": 500.2, "l": 499.8, "c": 500.0, "v": 100000.0} for _ in range(30)]

            def _fake_bars(sym, interval="5m", client=None):
                return (bars_105, "yahoo_5m") if sym == "STNG" else (bars_spy, "yahoo_5m")

            os.environ["SMTP_EMAIL"] = "owner@tomeygeneral.example"
            os.environ["SMTP_APP_PASSWORD"] = "app-pass-1234"
            os.environ["ACQ_ALERT_EMAIL"] = "owner@tomeygeneral.example"
            os.environ["TRADING_AUTOPILOT_ENABLED"] = "1"
            with patch("trading.market_data.fetch_intraday_bars", side_effect=_fake_bars), \
                 patch("sequencer.mailer.send_email", return_value=SendResult(status="sent")) as m_mail:
                t1 = engine.run_tick(conn, force=True, ignore_market_hours=True)
                self.assertTrue(t1.get("target_hit"))
                self.assertAlmostEqual(t1["sweep"]["swept_usd"], 104.0, places=2)
                self.assertEqual(len(broker.list_positions(conn, mode="sim")), 0)
                self.assertAlmostEqual(broker.get_account(conn, mode="sim")["cash"], 1.0, places=2)
                self.assertAlmostEqual(trading_store.total_swept_profit(conn, mode="sim"), 104.0, places=2)
                self.assertEqual(m_mail.call_count, 1)

                # Subsequent tick same day stays locked/flat
                t2 = engine.run_tick(conn, force=True, ignore_market_hours=True)
                self.assertTrue(t2.get("target_locked"))
                self.assertEqual(t2["orders"], 0)
        finally:
            conn.close()

        # 4. Verify UI & companion feed surface Hayek + Swept Profit Vault + manual /api/trading/sweep
        r_html = client.get("/trading")
        self.assertEqual(r_html.status_code, 200)
        self.assertIn(b"Hayekian Price-Discovery", r_html.data)
        self.assertIn(b"Swept Profit Vault", r_html.data)
        self.assertIn(b"$104.00", r_html.data)

        r_comp = client.get("/api/acquisitions/companion")
        comp = r_comp.get_json()
        self.assertTrue(comp["ok"])
        self.assertAlmostEqual(comp["trading"]["vault_total_usd"], 104.0, places=2)
        self.assertTrue(comp["trading"]["target_hit_today"])

        r_sw = client.post("/api/trading/sweep")
        self.assertEqual(r_sw.status_code, 200)
        self.assertTrue(r_sw.get_json()["ok"])


    def test_v25_live_intelligence_sec_macro_catalyst_veto_and_backtester(self) -> None:
        from trading import backtester, intelligence, market_data, store as trading_store
        from webui.app import app

        intelligence.clear_caches()

        # 1. Headline catalyst scoring (FDA approval / buyout vs bankruptcy / offering)
        sc_bull, hl_b = intelligence.score_headline_text(["Company wins FDA approval and raises guidance"])
        self.assertGreaterEqual(sc_bull, 30)
        self.assertIn("FDA approval", hl_b)

        sc_bear, _ = intelligence.score_headline_text(["Firm files Chapter 11 bankruptcy after SEC investigation"])
        self.assertLessEqual(sc_bear, -35)

        # 2. Cross-asset Hayekian macro-sector tailwind mapping
        oil_up_macro = {"oil_change_pct": 3.5, "vix": 17.0, "vix_change_pct": -1.0, "tnx_change_pct": 0.2}
        tw_oil, note_oil = intelligence.compute_macro_sector_tailwind("STNG", "Energy", "Marine Transportation", oil_up_macro)
        self.assertGreaterEqual(tw_oil, 10)
        self.assertIn("Oil tailwind", note_oil)

        stress_macro = {"oil_change_pct": -2.5, "vix": 27.5, "vix_change_pct": 14.0, "tnx_change_pct": 3.0}
        tw_sqqq, _ = intelligence.compute_macro_sector_tailwind("SQQQ", "", "", stress_macro)
        self.assertGreaterEqual(tw_sqqq, 10)

        # 3. SEC EDGAR Form 8-K parser (distress item 1.03 vs material agreement 1.01)
        sec_payload = {
            "hits": {
                "hits": [
                    {"_source": {"display_names": ["Alpha Tankers (ATNK) (CIK 000111)"], "items": ["1.01", "2.02"], "file_date": "2026-12-06"}},
                    {"_source": {"display_names": ["Distressed Corp (DSTR) (CIK 000222)"], "items": ["1.03", "3.01"], "file_date": "2026-12-06"}},
                ]
            }
        }
        mock_sec = MagicMock(status_code=200)
        mock_sec.json.return_value = sec_payload
        with patch("httpx.Client.get", return_value=mock_sec):
            sec_res = intelligence.fetch_recent_sec_8k()
        self.assertIn("ATNK", sec_res["by_symbol"])
        self.assertGreater(sec_res["by_symbol"]["ATNK"]["score"], 0)
        self.assertLessEqual(sec_res["by_symbol"]["DSTR"]["score"], -30)

        # 4. Hard Fundamental Catalyst Veto inside Hayekian Price-Discovery
        bull = [{"o": 100.0, "h": 100.2, "l": 99.8, "c": 100.0, "v": 100000.0} for _ in range(25)]
        px = 100.0
        for i in range(8):
            px += 0.45
            bull.append({"o": px - 0.35, "h": px + 0.05, "l": px - 0.40, "c": px, "v": 300000.0 if i >= 4 else 150000.0})

        # Normal bull + short-squeeze fuel -> BUY
        sig_ok = market_data.evaluate_intraday_signal(
            bull, strategy="hayek_price_discovery", allow_short=True, intel_score=14, squeeze_fuel=True
        )
        self.assertEqual(sig_ok["signal"], "BUY")

        # Same bull chart but severe distress/offering/bankruptcy filing (-30) -> VETOED!
        sig_veto = market_data.evaluate_intraday_signal(
            bull, strategy="hayek_price_discovery", allow_short=True, intel_score=-30
        )
        self.assertEqual(sig_veto["signal"], "HOLD")
        self.assertIn("distress-veto", sig_veto["reason"])

        # 5. Real-Data Walk-Forward Backtester & /api/trading/backtest + /api/trading/intel + /trading UI
        # Build 65-bar trend + pullback series for deterministic backtest
        spy_bars = [{"o": 500.0, "h": 500.2, "l": 499.8, "c": 500.0, "v": 100000.0} for _ in range(65)]
        nvda_bars = [{"o": 100.0, "h": 100.2, "l": 99.8, "c": 100.0, "v": 100000.0} for _ in range(30)]
        p_val = 100.0
        for i in range(20):
            p_val += 0.55
            nvda_bars.append({"o": p_val - 0.4, "h": p_val + 0.1, "l": p_val - 0.45, "c": p_val, "v": 350000.0})
        for i in range(15):
            p_val -= 0.45
            nvda_bars.append({"o": p_val + 0.3, "h": p_val + 0.35, "l": p_val - 0.1, "c": p_val, "v": 250000.0})

        def _fake_hist(sym, interval="5m", client=None):
            return (spy_bars, "yahoo_5m") if sym == "SPY" else (nvda_bars, "yahoo_5m")

        conn = trading_store.connect()
        try:
            trading_store.save_macro_state(
                conn,
                {"regime": "RISK_OFF", "vix": 22.4, "vol_stop_mult": 1.15, "signals": {"vix": {"label": "Cboe VIX", "price": 22.4, "change_pct": 6.0}}},
                sec_res["recent"],
            )
            with patch("trading.market_data.fetch_intraday_bars", side_effect=_fake_hist):
                bt = backtester.run_real_data_backtest(
                    conn, symbols=["NVDA"], strategy="hayek_price_discovery", starting_cash=100.0
                )
            self.assertTrue(bt["ok"])
            self.assertGreaterEqual(bt["bars_replayed"], 30)
            self.assertGreaterEqual(bt["trades_count"], 1)
        finally:
            conn.close()

        client = app.test_client()
        with patch("trading.market_data.fetch_intraday_bars", side_effect=_fake_hist):
            r_bt = client.post("/api/trading/backtest", json={"symbols": ["NVDA"], "strategy": "hayek_price_discovery", "starting_cash": 100})
        self.assertEqual(r_bt.status_code, 200)
        self.assertTrue(r_bt.get_json()["ok"])

        r_intel = client.get("/api/trading/intel")
        self.assertEqual(r_intel.status_code, 200)
        self.assertEqual(r_intel.get_json()["macro"]["regime"], "RISK_OFF")

        r_html = client.get("/trading")
        self.assertEqual(r_html.status_code, 200)
        self.assertIn(b"REGIME: RISK_OFF", r_html.data)
        self.assertIn(b"Real-Data Historical Backtester", r_html.data)
        self.assertIn(b"Alpha Tankers", r_html.data)


    def test_v26_thesis_gate_time_stop_rotation_brackets_and_feedback_loop(self) -> None:
        from datetime import datetime, timedelta
        from trading import broker, engine, store as trading_store, thesis
        from webui.app import app

        os.environ["TRADING_MODE"] = "sim"
        os.environ["TRADING_STRATEGY"] = "hayek_price_discovery"
        os.environ["TRADING_DISCOVER_MOVERS"] = "0"
        os.environ["TRADING_USE_LIVE_INTEL"] = "0"
        os.environ["TRADING_SIZING_MODE"] = "pct_equity"
        os.environ["TRADING_POSITION_SIZE_PCT"] = "90"
        os.environ["TRADING_MAX_ORDER_USD"] = "500"
        os.environ["TRADING_MIN_CASH_RESERVE_USD"] = "0"
        os.environ["TRADING_MAX_POSITIONS"] = "1"
        os.environ["TRADING_MAX_DAILY_ORDERS"] = "20"
        os.environ["TRADING_STOP_LOSS_PCT"] = "2.5"
        os.environ["TRADING_TAKE_PROFIT_PCT"] = "6.0"
        os.environ["TRADING_TRAILING_STOP_PCT"] = "0.0"
        os.environ["TRADING_MIN_RR_RATIO"] = "1.8"
        os.environ["TRADING_MAX_SPREAD_PCT"] = "0.60"
        os.environ["TRADING_TIME_STOP_MINUTES"] = "25"
        os.environ["TRADING_ROTATE_ENABLED"] = "1"
        os.environ["TRADING_USE_BRACKET_ORDERS"] = "1"
        os.environ["TRADING_RESPECT_SETTLED_CASH"] = "1"
        os.environ["TRADING_DAILY_TARGET_USD"] = "100.0"
        os.environ["TRADING_FLATTEN_EOD"] = "0"

        rules = engine.active_rules()

        # 1. Mandatory Pre-Trade Thesis: approval + plain 1-sentence justification + spread/RR hard blocks
        th_ok = thesis.build_trade_thesis(
            "STNG", "long", 62.50,
            {"conviction": 88, "rvol": 2.6, "atr_pct": 1.4},
            rules, spread_pct=0.08, intel_score=16, catalyst_summary="Oil tailwind (+3.4%)", sector="Energy",
        )
        self.assertTrue(th_ok["approved"])
        self.assertGreaterEqual(th_ok["rr_ratio"], 1.8)
        self.assertGreater(th_ok["expected_value_pct"], 0.0)
        self.assertGreater(th_ok["target_price"], 62.50)
        self.assertLess(th_ok["stop_price"], 62.50)
        self.assertIn("LONG STNG @ $62.50 -> target $", th_ok["thesis_text"])
        self.assertIn("R/R", th_ok["thesis_text"])

        th_wide = thesis.build_trade_thesis(
            "ILLQ", "long", 12.00,
            {"conviction": 88, "rvol": 2.6, "atr_pct": 1.4},
            rules, spread_pct=1.45,
        )
        self.assertFalse(th_wide["approved"])
        self.assertIn("Spread too wide", th_wide["block_reason"])

        th_weak = thesis.build_trade_thesis(
            "WEAK", "long", 50.00,
            {"conviction": 51, "rvol": 0.6, "atr_pct": 1.2},
            rules, spread_pct=0.05, intel_score=-15,
        )
        self.assertFalse(th_weak["approved"])
        self.assertIn("R/R", th_weak["block_reason"])

        # 2. Settled-cash guard respects non-marginable settled cash on cash accounts
        cash_acct = {"cash": 500.0, "buying_power": 500.0, "settled_cash": 12.50, "equity": 500.0, "account_type": "cash"}
        self.assertLessEqual(engine.compute_order_notional(cash_acct, rules), 12.50)

        # 3. Alpaca exchange-native bracket order payload (whole shares) + fractional fallback (<1 share)
        os.environ["ALPACA_API_KEY"] = "PK_TEST"
        os.environ["ALPACA_API_SECRET"] = "SK_TEST"
        posted_payloads = []
        def _fake_alpaca_post(url, headers=None, json=None, timeout=None):
            posted_payloads.append(json)
            resp = MagicMock(status_code=200)
            resp.json.return_value = {"id": "ord-1", "status": "accepted", "filled_qty": json.get("qty", "0.02"), "filled_avg_price": "50.0"}
            return resp
        conn = trading_store.connect()
        try:
            with patch("httpx.post", side_effect=_fake_alpaca_post):
                ok_br, info_br = broker.submit_notional_buy(
                    conn, "STNG", 120.0, ref_price=50.0, mode="paper",
                    take_profit_price=53.50, stop_loss_price=48.80, use_bracket=True,
                )
                self.assertTrue(ok_br)
                self.assertEqual(info_br["order_class"], "bracket")
                self.assertEqual(posted_payloads[-1]["order_class"], "bracket")
                self.assertEqual(posted_payloads[-1]["take_profit"]["limit_price"], "53.50")
                self.assertEqual(posted_payloads[-1]["stop_loss"]["stop_price"], "48.80")

                # $1.00 fractional order falls back cleanly to simple notional market order
                ok_fr, info_fr = broker.submit_notional_buy(
                    conn, "NVDA", 1.0, ref_price=120.0, mode="paper",
                    take_profit_price=128.0, stop_loss_price=117.0, use_bracket=True,
                )
                self.assertTrue(ok_fr)
                self.assertEqual(info_fr["order_class"], "simple")
                self.assertEqual(posted_payloads[-1]["notional"], "1.00")

            # 4. Time-Stop exits stagnant intraday position held >= 25m with < +0.5% P&L & logs closed trade
            trading_store.sim_reset(conn, 10.0)
            trading_store.upsert_watchlist_symbol(conn, "SLUG", "Sluggish Corp")
            trading_store.sim_buy(conn, "SLUG", 9.0, 100.0)
            old_ts = (datetime.now() - timedelta(minutes=30)).isoformat(timespec="seconds")
            trading_store.save_position_context(
                conn, "SLUG", side="long", entry_price=100.0, setup_tag="hayek_price_discovery",
                sector="Tech", session_bucket="open_hour", target_price=105.0, stop_price=98.0,
                est_minutes=30, conviction=65, thesis_text="LONG SLUG test", opened_at=old_ts,
            )
            trading_store.update_watchlist_quote(
                conn, "SLUG", last_price=100.10, change_pct=0.1, sma20=100.0, sma50=100.0,
                rsi14=50.0, signal="HOLD", reason="Flat", conviction=10,
            )
            with patch("trading.engine.scan_watchlist", return_value={"scanned": 1, "buys": 0, "shorts": 0, "sells": 0, "errors": 0, "movers_discovered": 0, "items": []}):
                t_ts = engine.run_tick(conn, force=True, ignore_market_hours=True)
            self.assertTrue(any("Time-Stop" in o for o in t_ts["order_list"]))
            self.assertEqual(len(broker.list_positions(conn, mode="sim")), 0)
            closed_all = trading_store.list_closed_trades(conn, mode="sim")
            self.assertGreaterEqual(len(closed_all), 1)
            self.assertIn("Time-Stop", closed_all[0]["exit_reason"])

            # 5. Active Capital Rotation: divest 15m stagnant position (conv 45) to enter conv 92 mover
            trading_store.sim_reset(conn, 10.0)
            trading_store.upsert_watchlist_symbol(conn, "STAL", "Stalled Co")
            trading_store.upsert_watchlist_symbol(conn, "ROCK", "Rocket Shipping")
            trading_store.sim_buy(conn, "STAL", 9.5, 50.0)
            mid_ts = (datetime.now() - timedelta(minutes=15)).isoformat(timespec="seconds")
            trading_store.save_position_context(
                conn, "STAL", side="long", entry_price=50.0, setup_tag="hayek_price_discovery",
                sector="Tech", session_bucket="open_hour", target_price=52.5, stop_price=49.0,
                est_minutes=25, conviction=45, thesis_text="LONG STAL", opened_at=mid_ts,
            )
            trading_store.update_watchlist_quote(
                conn, "STAL", last_price=50.05, change_pct=0.1, sma20=50.0, sma50=50.0,
                rsi14=50.0, signal="HOLD", reason="Stalled", conviction=45,
            )
            trading_store.update_watchlist_quote(
                conn, "ROCK", last_price=25.0, change_pct=7.2, sma20=24.0, sma50=23.5,
                rsi14=62.0, signal="BUY", reason="Hayek breakout", rvol=2.8, atr_pct=1.5,
                conviction=92, intel_score=18, catalyst_summary="Oil tailwind (+3.2%)", sector="Energy",
            )
            with patch("trading.engine.scan_watchlist", return_value={"scanned": 2, "buys": 1, "shorts": 0, "sells": 0, "errors": 0, "movers_discovered": 0, "items": []}):
                t_rot = engine.run_tick(conn, force=True, ignore_market_hours=True)
            self.assertTrue(any("ROTATE OUT LONG STAL -> ROCK" in o for o in t_rot["order_list"]))
            self.assertTrue(any("BUY ROCK" in o and "target $" in o for o in t_rot["order_list"]))
            held_now = [p["symbol"] for p in broker.list_positions(conn, mode="sim")]
            self.assertEqual(held_now, ["ROCK"])
            ctx_rock = trading_store.get_position_context(conn, "ROCK")
            self.assertIn("LONG ROCK @ $25.00 -> target $", ctx_rock["thesis_text"])

            # 6. Closed-Trade Feedback Loop: 6 consecutive losses auto-throttle bucket
            for idx in range(6):
                trading_store.record_closed_trade(
                    conn, mode="sim", symbol=f"LOS{idx}", side="long",
                    setup_tag="orb_breakout", sector="Tech", session_bucket="midday",
                    entry_price=100.0, exit_price=97.0, qty=1.0,
                    pnl_usd=-3.0, pnl_pct=-3.0, r_multiple=-1.2, hold_minutes=12.0,
                    exit_reason="Stop-Loss", thesis_text="test",
                )
            fb_bad = trading_store.performance_feedback(
                conn, mode="sim", setup_tag="orb_breakout", sector="Tech", session_bucket="midday"
            )
            self.assertTrue(fb_bad["throttled"])
            self.assertLess(fb_bad["multiplier"], 0.90)
            th_blocked = thesis.build_trade_thesis(
                "TEST", "long", 50.0, {"conviction": 90, "rvol": 2.5, "atr_pct": 1.4},
                {**rules, "strategy": "orb_breakout"}, perf_feedback=fb_bad, session_bucket="midday",
            )
            self.assertFalse(th_blocked["approved"])
            self.assertIn("auto-throttle", th_blocked["block_reason"])
        finally:
            conn.close()

        client = app.test_client()
        r_perf = client.get("/api/trading/performance")
        self.assertEqual(r_perf.status_code, 200)
        pj = r_perf.get_json()
        self.assertTrue(pj["ok"])
        self.assertGreaterEqual(pj["summary"]["total_trades"], 7)

        r_html = client.get("/trading")
        self.assertEqual(r_html.status_code, 200)
        self.assertIn(b"Closed-Trade Edge &amp; Self-Tuning Feedback Loop", r_html.data)
        self.assertIn(b"Mandatory Trade Thesis", r_html.data)


    def test_v27_high_velocity_1m_long_only_small_cap_rollover_and_full_100_pullout(self) -> None:
        from sequencer.mailer import SendResult
        from trading import broker, engine, market_data, screener, store as trading_store
        from webui.app import app

        # 1. Clean defaults check: High-Velocity 1m Long-Only Small-Cap Sequential & full $100 pull-out
        for k in list(os.environ.keys()):
            if k.startswith("TRADING_"):
                os.environ.pop(k, None)
        d_rules = engine.active_rules()
        self.assertEqual(d_rules["strategy"], "hayek_velocity_1m")
        self.assertEqual(d_rules["bar_interval"], "1m")
        self.assertFalse(d_rules["allow_short"])
        self.assertTrue(d_rules["small_cap_focus"])
        self.assertEqual(d_rules["max_positions"], 1)
        self.assertGreaterEqual(d_rules["max_daily_orders"], 500)
        self.assertEqual(d_rules["position_size_pct"], 99.0)
        self.assertEqual(d_rules["poll_seconds"], 15)
        self.assertEqual(d_rules["target_reset_base_usd"], 0.0)
        self.assertEqual(d_rules["target_action"], "flatten_withdraw_stop")

        # 2. Small-cap long-only screener ranks fast sub-$25 small-cap gainers first & skips losers
        yh_payload = {
            "finance": {
                "result": [{
                    "quotes": [
                        {"symbol": "BIGC", "shortName": "Expensive MegaCap", "regularMarketPrice": 420.0, "regularMarketChangePercent": 5.0, "regularMarketVolume": 2000000},
                        {"symbol": "TINY", "shortName": "Small Cap Shipper", "regularMarketPrice": 6.50, "regularMarketChangePercent": 8.0, "regularMarketVolume": 1500000},
                        {"symbol": "DUMP", "shortName": "Falling Knife", "regularMarketPrice": 4.20, "regularMarketChangePercent": -18.0, "regularMarketVolume": 3000000},
                    ]
                }]
            }
        }
        mock_y = MagicMock(status_code=200)
        mock_y.json.return_value = yh_payload
        with patch("trading.screener._fetch_alpaca_movers", return_value=[]),              patch("httpx.Client.get", return_value=mock_y):
            movers = screener.discover_market_movers(limit=10, include_leveraged=False, long_only=True, small_cap_focus=True)
        self.assertEqual(movers[0]["symbol"], "TINY")

        # 3. 1-Min Hayek Velocity Burst -> BUY; velocity fade -> immediate SELL (never SHORT)
        burst = [{"o": 5.00, "h": 5.02, "l": 4.98, "c": 5.00, "v": 80000.0} for _ in range(20)]
        px = 5.00
        for i in range(6):
            px += 0.06
            burst.append({"o": px - 0.05, "h": px + 0.01, "l": px - 0.05, "c": round(px, 3), "v": 260000.0})
        sig_buy = market_data.evaluate_intraday_signal(burst, strategy="hayek_velocity_1m", allow_short=False)
        self.assertEqual(sig_buy["signal"], "BUY")
        self.assertIn("HAYEK 1M BURST", sig_buy["reason"])

        fade = list(burst)
        for drop in (px - 0.05, px - 0.12, px - 0.20):
            fade.append({"o": drop + 0.06, "h": drop + 0.07, "l": drop - 0.01, "c": round(drop, 3), "v": 220000.0})
        sig_sell = market_data.evaluate_intraday_signal(fade, strategy="hayek_velocity_1m", allow_short=False)
        self.assertEqual(sig_sell["signal"], "SELL")
        self.assertIn("VELOCITY DECAY", sig_sell["reason"])

        # 4. Same-tick sequential rollover: Dollar Harvest (+$1.00) divests SMCP and rolls 99% straight into FAST!
        os.environ["TRADING_MODE"] = "sim"
        os.environ["TRADING_STRATEGY"] = "hayek_velocity_1m"
        os.environ["TRADING_DISCOVER_MOVERS"] = "0"
        os.environ["TRADING_USE_LIVE_INTEL"] = "0"
        os.environ["TRADING_ALLOW_SHORT"] = "0"
        os.environ["TRADING_PER_TRADE_PROFIT_USD"] = "1.0"
        os.environ["TRADING_FLATTEN_EOD"] = "0"
        os.environ["TRADING_AUTOPILOT_ENABLED"] = "1"

        conn = trading_store.connect()
        try:
            trading_store.sim_reset(conn, 2.0)
            trading_store.upsert_watchlist_symbol(conn, "SMCP", "Small Cap A")
            trading_store.upsert_watchlist_symbol(conn, "FAST", "Small Cap B")
            trading_store.sim_buy(conn, "SMCP", 2.0, 2.0)  # 1 share @ $2.00
            # SMCP rises to $3.05 (+$1.05 unrealized P&L >= $1.00 dollar harvest!)
            trading_store.update_watchlist_quote(
                conn, "SMCP", last_price=3.05, change_pct=52.5, sma20=2.5, sma50=2.2,
                rsi14=68.0, signal="HOLD", reason="Popped +$1", conviction=40,
            )
            trading_store.update_watchlist_quote(
                conn, "FAST", last_price=4.00, change_pct=9.0, sma20=3.8, sma50=3.6,
                rsi14=60.0, signal="BUY", reason="Hayek 1m burst", rvol=2.8, atr_pct=1.6, conviction=88,
            )
            with patch("trading.engine.scan_watchlist", return_value={"scanned": 2, "buys": 1, "shorts": 0, "sells": 0, "errors": 0, "movers_discovered": 0, "items": []}):
                tick = engine.run_tick(conn, force=True, ignore_market_hours=True)
            self.assertTrue(any("Dollar Harvest hit" in o for o in tick["order_list"]))
            self.assertTrue(any("BUY FAST" in o for o in tick["order_list"]))
            held = broker.list_positions(conn, mode="sim")
            self.assertEqual([p["symbol"] for p in held], ["FAST"])
            self.assertGreaterEqual(held[0]["market_value"], 3.0)  # Rolled full ~$3.02 straight into FAST!

            # 5. Hard $100 Stop & Full Pull-Out: equity hits $102 -> pulls ALL $102 to Vault ($0.00 cash left) & STOPS Autopilot!
            trading_store.sim_reset(conn, 1.0)
            trading_store.sim_buy(conn, "FAST", 1.0, 1.0)
            bars_102 = [{"o": 102.0, "h": 102.5, "l": 101.5, "c": 102.0, "v": 200000.0} for _ in range(30)]
            bars_spy = [{"o": 500.0, "h": 500.2, "l": 499.8, "c": 500.0, "v": 100000.0} for _ in range(30)]
            os.environ["TRADING_AUTOPILOT_ENABLED"] = "1"
            os.environ["TRADING_TARGET_ACTION"] = "flatten_withdraw_stop"
            os.environ["TRADING_TARGET_RESET_BASE_USD"] = "0.0"

            def _fake_1m(sym, interval="1m", client=None):
                return (bars_102, "yahoo_1m") if sym == "FAST" else (bars_spy, "yahoo_1m")

            with patch("trading.market_data.fetch_intraday_bars", side_effect=_fake_1m),                  patch("sequencer.mailer.send_email", return_value=SendResult(status="sent")):
                t_hit = engine.run_tick(conn, force=True, ignore_market_hours=True)
            self.assertTrue(t_hit.get("target_hit"))
            self.assertTrue(t_hit["sweep"]["autopilot_stopped"])
            self.assertAlmostEqual(t_hit["sweep"]["swept_usd"], 102.0, places=2)
            self.assertAlmostEqual(broker.get_account(conn, mode="sim")["cash"], 0.0, places=2)
            self.assertFalse(engine.active_rules()["enabled"])
        finally:
            conn.close()

        client = app.test_client()
        r_html = client.get("/trading")
        self.assertEqual(r_html.status_code, 200)
        self.assertIn(b"Hayekian 1-Min High-Velocity Sequential", r_html.data)
        self.assertIn(b"Apply High-Velocity $1", r_html.data)



    def test_v29_optional_penny_stocks_and_whole_share_alpaca_fallback(self):
        """v0.29.0: Optional listed penny stocks ($0.50-$5), adaptive spread cap, and automatic Alpaca whole-share qty fallback."""
        from trading import broker, engine, screener, store as trading_store, thesis
        from webui import app as web_app

        # 1. Default rule enables penny stocks as an equal option (without forcing priority over $5+ stocks)
        rules = engine.active_rules()
        self.assertTrue(rules["include_penny_stocks"])

        # 2. Adaptive spread tolerance on sub-$5 stocks (1.0% spread passes if EV > 0, still fails if > 1.50% or penny option OFF)
        sig = {"conviction": 86, "rvol": 2.4, "atr_pct": 2.2, "signal": "BUY"}
        th_ok = thesis.build_trade_thesis("PENY", "long", 1.25, sig, rules, spread_pct=1.00)
        self.assertTrue(th_ok["approved"], f"Expected 1.00% spread on $1.25 runner to pass: {th_ok}")
        th_wide = thesis.build_trade_thesis("PENY", "long", 1.25, sig, rules, spread_pct=1.80)
        self.assertFalse(th_wide["approved"])
        rules_no_penny = dict(rules, include_penny_stocks=False)
        th_off = thesis.build_trade_thesis("PENY", "long", 1.25, sig, rules_no_penny, spread_pct=1.00)
        self.assertFalse(th_off["approved"])

        # 3. Screener honors include_penny_stocks=True ($0.50 floor) vs False ($5.00 floor) and never prioritizes sub-$5 over $5-$25
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "finance": {"result": [{"quotes": [
                {"symbol": "PENY", "regularMarketPrice": 0.85, "regularMarketChangePercent": 12.0, "regularMarketVolume": 900_000, "shortName": "Penny Runner"},
                {"symbol": "THIN", "regularMarketPrice": 0.85, "regularMarketChangePercent": 25.0, "regularMarketVolume": 100_000, "shortName": "Illiquid Trap"},
                {"symbol": "SMCP", "regularMarketPrice": 12.00, "regularMarketChangePercent": 12.0, "regularMarketVolume": 900_000, "shortName": "Small Cap"},
            ]}]}
        }
        fake_cli = MagicMock()
        fake_cli.get.return_value = mock_resp
        movers_on = screener.discover_market_movers(
            limit=10, include_leveraged=False, long_only=True, small_cap_focus=True,
            include_penny_stocks=True, client=fake_cli,
        )
        syms_on = [m["symbol"] for m in movers_on]
        self.assertIn("PENY", syms_on)
        self.assertIn("SMCP", syms_on)
        self.assertNotIn("THIN", syms_on)  # <500k volume sub-$5 trap filtered out
        self.assertLess(syms_on.index("SMCP"), syms_on.index("PENY"))  # equal-gain $12 small-cap ranks ahead of sub-$5

        movers_off = screener.discover_market_movers(
            limit=10, include_leveraged=False, long_only=True, small_cap_focus=True,
            include_penny_stocks=False, client=fake_cli,
        )
        syms_off = [m["symbol"] for m in movers_off]
        self.assertIn("SMCP", syms_off)
        self.assertNotIn("PENY", syms_off)

        # 4. Broker proactively sends whole-share qty for sub-$5 Alpaca orders & falls back on non-fractionable 422
        os.environ["ALPACA_API_KEY"] = "PKTEST123"
        os.environ["ALPACA_API_SECRET"] = "SKTEST456"
        conn = trading_store.connect()
        try:
            posted_payloads = []
            def _fake_post(url, headers=None, json=None, timeout=12.0):
                posted_payloads.append(dict(json or {}))
                resp = MagicMock()
                if "notional" in (json or {}):
                    resp.status_code = 422
                    resp.text = '{"code":40310000,"message":"asset is not fractionable"}'
                    return resp
                resp.status_code = 200
                resp.json.return_value = {
                    "id": "alp-qty-1", "status": "filled",
                    "filled_avg_price": "1.20", "filled_qty": (json or {}).get("qty", "1"),
                }
                return resp

            with patch.object(broker.httpx, "post", side_effect=_fake_post):
                # Sub-$5 with $10 notional -> immediately sends qty=8 (no notional failure needed)
                ok1, info1 = broker.submit_notional_buy(conn, "PENY", 10.0, ref_price=1.20, mode="paper")
                self.assertTrue(ok1)
                self.assertEqual(info1["order_class"], "whole_qty")
                self.assertEqual(posted_payloads[0]["qty"], "8")

                # $6.00 non-fractionable stock with $20 notional -> first tries notional, gets 422, auto-falls back to qty=3
                posted_payloads.clear()
                ok2, info2 = broker.submit_notional_buy(conn, "MIDN", 20.0, ref_price=6.00, mode="paper")
                self.assertTrue(ok2)
                self.assertEqual(info2["order_class"], "whole_qty")
                self.assertEqual(len(posted_payloads), 2)
                self.assertIn("notional", posted_payloads[0])
                self.assertEqual(posted_payloads[1]["qty"], "3")
        finally:
            conn.close()
            os.environ.pop("ALPACA_API_KEY", None)
            os.environ.pop("ALPACA_API_SECRET", None)

        # 5. UI toggle persists TRADING_INCLUDE_PENNY_STOCKS cleanly
        client = web_app.app.test_client()
        r_page = client.get("/trading")
        self.assertEqual(r_page.status_code, 200)
        self.assertIn(b"Listed Penny Stocks ($0.50", r_page.data)
        r_save = client.post("/api/trading/settings", json={"include_penny_stocks": "0"})
        self.assertEqual(r_save.status_code, 200)
        self.assertFalse(engine.active_rules()["include_penny_stocks"])
        r_save2 = client.post("/api/trading/settings", json={"include_penny_stocks": "1"})
        self.assertEqual(r_save2.status_code, 200)
        self.assertTrue(engine.active_rules()["include_penny_stocks"])


if __name__ == "__main__":
    unittest.main()
