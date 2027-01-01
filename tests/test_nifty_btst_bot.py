import contextlib
import io
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

import nifty_btst_bot as bot


class BotApiTests(unittest.TestCase):
    def test_target_expiry_skips_past_and_same_day_contracts(self):
        today = datetime.now(bot.IST).date()
        next_expiry = today + timedelta(days=7)
        contracts = {
            "data": [
                {"expiry": (today - timedelta(days=7)).isoformat()},
                {"expiry": today.isoformat()},
                {"expiry": next_expiry.isoformat()},
            ]
        }
        with patch.object(bot, "upstox_get", return_value=contracts):
            self.assertEqual(bot.get_target_expiry(), next_expiry.isoformat())

    def test_target_expiry_errors_when_no_future_contract_exists(self):
        today = datetime.now(bot.IST).date()
        with patch.object(bot, "upstox_get", return_value={"data": [{"expiry": today.isoformat()}]}):
            with self.assertRaisesRegex(RuntimeError, "no option expiry after"):
                bot.get_target_expiry()

    def test_strike_selection_tolerates_missing_ltp_and_converts_numeric_strings(self):
        chain = [
            {
                "strike_price": 25000,
                "call_options": {"market_data": {"ltp": None}},
                "put_options": {"market_data": {"ltp": "60"}},
            }
        ]
        ce, pe = bot.find_closest_strikes(chain)
        self.assertIsNone(ce)
        self.assertEqual(pe["strike"], 25000)
        self.assertEqual(pe["ref_price"], 60.0)

    def test_upstox_http_error_includes_status_and_response_error(self):
        response = unittest.mock.Mock(status_code=401, text='{"message":"Unauthorized"}')
        response.json.return_value = {"message": "Unauthorized"}
        output = io.StringIO()
        with patch.object(bot, "UPSTOX_TOKEN", "test-token"), patch.object(
            bot.requests, "get", return_value=response
        ), contextlib.redirect_stdout(output):
            with self.assertRaisesRegex(RuntimeError, "HTTP 401: Unauthorized"):
                bot.upstox_get("https://api.upstox.com/test", {})
        self.assertIn("HTTP 401 response error: Unauthorized", output.getvalue())

    def test_upstox_rejects_non_object_json(self):
        response = unittest.mock.Mock(status_code=200, text="[]")
        response.json.return_value = []
        with patch.object(bot, "UPSTOX_TOKEN", "test-token"), patch.object(
            bot.requests, "get", return_value=response
        ):
            with self.assertRaisesRegex(RuntimeError, "HTTP 200: \\[\\]"):
                bot.upstox_get("https://api.upstox.com/test", {})

    def test_telegram_error_description_is_logged(self):
        response = unittest.mock.Mock(status_code=401, text="unauthorized")
        response.json.return_value = {"ok": False, "description": "Unauthorized"}
        output = io.StringIO()
        with patch.object(bot, "BOT_TOKEN", "test-token"), patch.object(
            bot, "CHAT_ID", "test-chat"
        ), patch.object(bot.requests, "post", return_value=response), contextlib.redirect_stdout(output):
            bot.send_telegram("test")
        self.assertIn("HTTP 401: Unauthorized", output.getvalue())

    def test_telegram_rejects_non_object_json_without_crashing(self):
        response = unittest.mock.Mock(status_code=200, text="[]")
        response.json.return_value = []
        output = io.StringIO()
        with patch.object(bot, "BOT_TOKEN", "test-token"), patch.object(
            bot, "CHAT_ID", "test-chat"
        ), patch.object(bot.requests, "post", return_value=response), contextlib.redirect_stdout(output):
            bot.send_telegram("test")
        self.assertIn("Telegram sendMessage failed: HTTP 200: []", output.getvalue())

    def test_missing_upstox_token_is_reported_without_crashing(self):
        output = io.StringIO()
        with (
            patch.object(bot, "UPSTOX_TOKEN", None),
            patch.object(bot, "BOT_TOKEN", None),
            patch.object(bot, "CHAT_ID", None),
            patch.object(bot, "send_telegram") as send_telegram,
            patch.dict(os.environ, {"GITHUB_EVENT_NAME": "workflow_dispatch"}),
            contextlib.redirect_stdout(output),
        ):
            bot.run_bot()
        self.assertIn("UPSTOX_ACCESS_TOKEN: missing", output.getvalue())
        send_telegram.assert_called_once_with(
            "ℹ️ *BTST manual run:* not run because UPSTOX_ACCESS_TOKEN is missing."
        )

    def test_missing_telegram_credentials_do_not_abort_monitoring(self):
        with (
            patch.object(bot, "UPSTOX_TOKEN", "test-token"),
            patch.object(bot, "BOT_TOKEN", None),
            patch.object(bot, "CHAT_ID", None),
            patch.object(bot, "datetime") as mock_datetime,
            patch.object(bot, "load_state", return_value={}),
            patch.dict(os.environ, {"GITHUB_EVENT_NAME": "schedule", "BOT_PHASE": "morning"}),
        ):
            mock_datetime.now.return_value = bot.IST.localize(
                datetime(2027, 1, 4, 10, 0)
            )
            bot.run_bot()

    def test_empty_intraday_candle_response_is_not_a_current_session(self):
        with patch.object(bot, "UPSTOX_TOKEN", "test-token"), patch.object(
            bot, "upstox_get", return_value={"data": {"candles": []}}
        ):
            self.assertFalse(bot.has_current_session_candle())

    def test_intraday_candle_freshness_uses_ist_session_date(self):
        today = datetime.now(bot.IST).date()

        class Clock(datetime):
            current = bot.IST.localize(
                datetime.combine(today, datetime.min.time()).replace(hour=10, minute=2)
            )

            @classmethod
            def now(cls, tz=None):
                return cls.current.astimezone(tz) if tz else cls.current

        with (
            patch.object(bot, "datetime", Clock),
            patch.object(bot, "UPSTOX_TOKEN", "test-token"),
            patch.object(
                bot,
                "upstox_get",
                return_value={
                    "data": {
                        "candles": [
                            [f"{today.isoformat()}T10:00:00+05:30", 1, 1, 1, 1, 1, 0]
                        ]
                    }
                },
            ),
        ):
            self.assertTrue(bot.has_current_session_candle())

            Clock.current += timedelta(minutes=10)
            self.assertFalse(bot.has_current_session_candle())

    def test_scheduled_run_handles_holiday_data_and_temporary_api_errors(self):
        class Clock:
            current = bot.IST.localize(datetime(2027, 1, 7, 10, 0))

            @classmethod
            def now(cls, tz=None):
                return cls.current.astimezone(tz) if tz else cls.current

        output = io.StringIO()
        with (
            patch.object(bot, "datetime", Clock),
            patch.object(bot, "UPSTOX_TOKEN", "test-token"),
            patch.object(bot, "BOT_TOKEN", "test-token"),
            patch.object(bot, "CHAT_ID", "test-chat"),
            patch.object(bot, "load_state", return_value={}),
            patch.object(bot, "has_current_session_candle", side_effect=[False, RuntimeError("temporary Upstox timeout")]),
            patch.object(bot, "get_target_expiry") as get_expiry,
            patch.object(bot, "send_telegram") as send_telegram,
            patch.dict(os.environ, {"BOT_PHASE": "morning", "GITHUB_EVENT_NAME": "schedule"}),
            contextlib.redirect_stdout(output),
        ):
            bot.run_bot()
            bot.run_bot()

        self.assertIn("treating the session as closed", output.getvalue())
        self.assertIn("Initial market data fetch failed", output.getvalue())
        self.assertIn("RuntimeError: temporary Upstox timeout", output.getvalue())
        get_expiry.assert_not_called()
        send_telegram.assert_not_called()

    def test_failed_btst_exit_retains_trade_for_retry(self):
        trade = {
            "expiry": "2027-01-07",
            "strike": 25000,
            "type": "CE",
            "entry_price": 60.0,
            "sl": 30.0,
        }
        state = {"active_trade": trade, "trade_date": "2027-01-01"}
        with (
            patch.object(bot, "get_option_chain", return_value=[]),
            patch.object(bot, "send_telegram") as send_telegram,
            patch.object(bot, "save_state") as save_state,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            bot.send_btst_exit(state)

        self.assertEqual(state["active_trade"], trade)
        save_state.assert_not_called()
        send_telegram.assert_called_once()

    def test_manual_run_reports_status_without_a_signal(self):
        trade_day = datetime.now(bot.IST).date()
        while trade_day.weekday() != 3:
            trade_day += timedelta(days=1)

        class Clock:
            current = bot.IST.localize(
                datetime.combine(trade_day, datetime.min.time()).replace(hour=16)
            )

            @classmethod
            def now(cls, tz=None):
                return cls.current.astimezone(tz) if tz else cls.current

        messages = []
        with tempfile.TemporaryDirectory() as tmp:
            with (
                patch.object(bot, "STATE_FILE", os.path.join(tmp, "btst_state.json")),
                patch.object(bot, "datetime", Clock),
                patch.object(bot, "UPSTOX_TOKEN", "test-token"),
                patch.object(bot, "BOT_TOKEN", "test-token"),
                patch.object(bot, "CHAT_ID", "test-chat"),
                patch.object(bot, "get_target_expiry", return_value="2027-01-07"),
                patch.object(bot, "get_option_chain", return_value=[]),
                patch.object(bot, "check_telegram_commands"),
                patch.object(bot, "send_telegram", side_effect=messages.append),
                patch.dict(
                    os.environ,
                    {"BOT_PHASE": "morning", "GITHUB_EVENT_NAME": "workflow_dispatch"},
                ),
            ):
                bot.run_bot()
        self.assertEqual(len(messages), 1)
        self.assertIn("BTST manual run", messages[0])
        self.assertIn("No BTST signal was monitored", messages[0])

    def test_afternoon_phase_restores_morning_watchlist(self):
        trade_day = datetime.now(bot.IST).date()
        while trade_day.weekday() != 3:
            trade_day += timedelta(days=1)

        class Clock:
            current = bot.IST.localize(
                datetime.combine(trade_day, datetime.min.time()).replace(hour=11, minute=59, second=45)
            )

            @classmethod
            def now(cls, tz=None):
                return cls.current.astimezone(tz) if tz else cls.current

        def advance_clock(_):
            if os.getenv("BOT_PHASE") == "morning":
                Clock.current += timedelta(seconds=30)
            else:
                Clock.current = Clock.current.replace(hour=15, minute=31, second=0)

        with tempfile.TemporaryDirectory() as tmp:
            state_file = os.path.join(tmp, "btst_state.json")
            with (
                patch.object(bot, "STATE_FILE", state_file),
                patch.object(bot, "datetime", Clock),
                patch.object(bot, "UPSTOX_TOKEN", "test-token"),
                patch.object(bot, "BOT_TOKEN", "test-token"),
                patch.object(bot, "CHAT_ID", "test-chat"),
                patch.object(bot, "get_target_expiry", return_value="2027-01-05"),
                patch.object(bot, "get_option_chain", return_value=[]),
                patch.object(bot, "has_current_session_candle", return_value=True),
                patch.object(bot, "send_telegram") as send_telegram,
                patch.object(bot, "check_telegram_commands"),
                patch.object(bot.time, "sleep", side_effect=advance_clock),
                patch.dict(os.environ, {"BOT_PHASE": "morning", "GITHUB_EVENT_NAME": "schedule"}),
            ):
                with contextlib.redirect_stdout(io.StringIO()):
                    bot.run_bot()
                send_telegram.assert_not_called()
                self.assertEqual(bot.load_state()["watchlist"]["date"], trade_day.isoformat())

                Clock.current = Clock.current.replace(hour=12, minute=0, second=0)
                with (
                    patch.dict(os.environ, {"BOT_PHASE": "afternoon"}),
                    patch.object(bot, "get_target_expiry") as get_expiry,
                    contextlib.redirect_stdout(io.StringIO()) as output,
                ):
                    bot.run_bot()
                get_expiry.assert_not_called()
                self.assertIn("Restored today's watchlist", output.getvalue())


if __name__ == "__main__":
    unittest.main()
