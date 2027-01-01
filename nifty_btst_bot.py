import requests
import time
import json
import os
import traceback
from datetime import date, datetime, timedelta
from urllib.parse import quote
import pytz

# ================= CONFIG =================
BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN") or os.getenv("BOT_TOKEN")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID") or os.getenv("CHAT_ID")
UPSTOX_TOKEN = os.getenv("UPSTOX_ACCESS_TOKEN")
STATE_FILE = "btst_state.json"
IST = pytz.timezone("Asia/Kolkata")
INSTRUMENT_KEY = "NSE_INDEX|Nifty 50"

TARGET_PREMIUM = 60.0
MIN_PREMIUM = 50.0
MAX_PREMIUM = 75.0
ENTRY_MULTIPLIER = 1.50   # +50%
SL_MULTIPLIER = 0.50      # -50%
# ==========================================

LAST_UPDATE_ID = 0

def log_exception(context):
    details = traceback.format_exc()
    for secret in (BOT_TOKEN, CHAT_ID, UPSTOX_TOKEN):
        if secret:
            details = details.replace(secret, "[REDACTED]")
    print(f"[error] {context}\n{details}")

def report_manual_status(message):
    if os.getenv("GITHUB_EVENT_NAME") == "workflow_dispatch":
        send_telegram(f"ℹ️ *BTST manual run:* {message}")

def _telegram_payload(response, operation):
    try:
        payload = response.json()
    except ValueError:
        print(f"Telegram {operation} failed: HTTP {response.status_code}: {response.text}")
        return None

    if not isinstance(payload, dict):
        print(f"Telegram {operation} failed: HTTP {response.status_code}: {response.text}")
        return None
    if response.status_code >= 400 or payload.get("ok") is not True:
        detail = payload.get("description") or response.text
        print(f"Telegram {operation} failed: HTTP {response.status_code}: {detail}")
        return None
    if operation == "sendMessage":
        print("Telegram sendMessage succeeded.")
    return payload

def send_telegram(msg):
    if not BOT_TOKEN or not CHAT_ID:
        print("Telegram not configured: set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID")
        return
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    try:
        response = requests.post(
            url, json={"chat_id": CHAT_ID, "text": msg, "parse_mode": "Markdown"}, timeout=10
        )
        _telegram_payload(response, "sendMessage")
    except requests.RequestException:
        log_exception("Telegram sendMessage request failed")

def check_telegram_commands(state, expiry=None, ce=None, pe=None):
    global LAST_UPDATE_ID
    if not BOT_TOKEN or not CHAT_ID:
        return
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/getUpdates"
    params = {"offset": LAST_UPDATE_ID + 1, "timeout": 1}
    try:
        response = requests.get(url, params=params, timeout=5)
        payload = _telegram_payload(response, "getUpdates")
        if payload is None:
            return
        for item in payload.get("result", []):
            LAST_UPDATE_ID = item["update_id"]
            msg = item.get("message", {})
            if str(msg.get("chat", {}).get("id")) != str(CHAT_ID):
                continue
            text = msg.get("text", "").strip().lower()

            if text == "/status":
                t = state.get("active_trade")
                if t:
                    send_telegram(
                        f"📊 *BOT STATUS: ACTIVE TRADE*\n\n"
                        f"Option: `NIFTY {t['strike']} {t['type']}` ({t['expiry']})\n"
                        f"Entry: ₹{t['entry_price']}\n"
                        f"SL (50%): ₹{t['sl']}\n"
                        f"Exit: Next Trading Day 9:25 AM"
                    )
                else:
                    send_telegram(
                        f"✅ *BOT STATUS: RUNNING*\n"
                        f"Abhi koi active trade nahi hai. Bot +50% breakout monitor kar raha hai."
                    )

            elif text == "/watchlist":
                if expiry and (ce or pe):
                    w_msg = f"📌 *TODAY'S WATCHLIST* (`{expiry}`)\n\n"
                    if ce:
                        w_msg += f"🟢 *CE:* `{ce['strike']} CE` | 9:20: ₹{ce['ref_price']} | Buy Above: *₹{ce['trigger']}*\n"
                    if pe:
                        w_msg += f"🔴 *PE:* `{pe['strike']} PE` | 9:20: ₹{pe['ref_price']} | Buy Above: *₹{pe['trigger']}*\n"
                    send_telegram(w_msg)
                else:
                    send_telegram("📌 Abhi watchlist set nahi hui hai (9:20 AM par update hoti hai).")

            elif text == "/backtest":
                send_telegram(
                    f"📈 *NIFTY ₹60 BTST BACKTEST (Thu + Fri)*\n"
                    f"Period: 2 Years (AlgoTest, 1 Lot)\n\n"
                    f"• *Total Profit:* +₹1,76,566\n"
                    f"• *Win Rate:* 51.63%\n"
                    f"• *Profit Factor:* 2.01\n"
                    f"• *Reward : Risk:* 1.89\n"
                    f"• *Max Drawdown:* -₹22,198\n"
                    f"• *Avg Profit/Trade:* ₹1,154"
                )
    except requests.RequestException:
        log_exception("Telegram getUpdates request failed")

def upstox_headers():
    return {
        "Accept": "application/json",
        "Authorization": f"Bearer {UPSTOX_TOKEN}"
    }

def upstox_get(url, params):
    if not UPSTOX_TOKEN:
        raise RuntimeError("Missing required UPSTOX_ACCESS_TOKEN")
    try:
        response = requests.get(url, headers=upstox_headers(), params=params, timeout=15)
    except requests.RequestException as e:
        print(f"Upstox request failed: {e}")
        raise

    print(f"Upstox GET {url} -> HTTP {response.status_code}")
    try:
        payload = response.json()
    except ValueError:
        detail = response.text or "Response was not valid JSON"
        print(f"Upstox HTTP {response.status_code} response error: {detail}")
        raise RuntimeError(f"Upstox HTTP {response.status_code}: {detail}") from None

    if not isinstance(payload, dict):
        detail = response.text or f"Expected a JSON object, got {type(payload).__name__}"
        print(f"Upstox HTTP {response.status_code} response error: {detail}")
        raise RuntimeError(f"Upstox HTTP {response.status_code}: {detail}")
    if response.status_code >= 400:
        detail = payload.get("errors") or payload.get("message") or response.text
        print(f"Upstox HTTP {response.status_code} response error: {detail}")
        raise RuntimeError(f"Upstox HTTP {response.status_code}: {detail}")
    if payload.get("status") == "error":
        detail = payload.get("errors") or payload.get("message") or payload
        print(f"Upstox API error (HTTP {response.status_code}): {detail}")
        raise RuntimeError(f"Upstox API error (HTTP {response.status_code}): {detail}")
    return payload

def get_option_ltp(row, opt_type):
    key = "call_options" if opt_type == "CE" else "put_options"
    option = row.get(key) or {}
    market_data = option.get("market_data") or {}
    ltp = market_data.get("ltp")
    if ltp is None:
        return 0.0
    try:
        return float(ltp)
    except (TypeError, ValueError) as e:
        raise ValueError(f"Invalid {opt_type} LTP in option chain: {ltp!r}") from e

def get_target_expiry():
    url = "https://api.upstox.com/v2/option/contract"
    payload = upstox_get(url, {"instrument_key": INSTRUMENT_KEY})
    today = datetime.now(IST).date()
    expiries = set()
    contracts = payload.get("data") or []
    if not isinstance(contracts, list):
        raise RuntimeError("Upstox option-contract response data was not a list")
    for item in contracts:
        expiry = item.get("expiry")
        if expiry:
            expiries.add(date.fromisoformat(expiry[:10]))
    future_expiries = sorted(expiry for expiry in expiries if expiry > today)
    print(
        f"[market-data] Option contracts: {len(contracts)} rows; "
        f"{len(future_expiries)} future expiries for {INSTRUMENT_KEY}."
    )
    if not future_expiries:
        raise RuntimeError(f"Upstox returned no option expiry after {today.isoformat()}")
    return future_expiries[0].isoformat()

def has_current_session_candle():
    encoded_key = quote(INSTRUMENT_KEY, safe="")
    url = f"https://api.upstox.com/v3/historical-candle/intraday/{encoded_key}/minutes/1"
    payload = upstox_get(url, {})
    data = payload.get("data") or {}
    if not isinstance(data, dict):
        raise RuntimeError("Upstox intraday-candle response data was not an object")
    candles = data.get("candles") or []
    if not isinstance(candles, list):
        raise RuntimeError("Upstox intraday-candle response candles was not a list")

    now = datetime.now(IST)
    today_candles = []
    for candle in candles:
        if not isinstance(candle, (list, tuple)) or not candle:
            continue
        try:
            timestamp = datetime.fromisoformat(candle[0])
        except (TypeError, ValueError):
            continue
        if timestamp.tzinfo is None:
            timestamp = IST.localize(timestamp)
        else:
            timestamp = timestamp.astimezone(IST)
        if timestamp.date() == now.date() and timestamp <= now:
            today_candles.append(timestamp)

    latest = max(today_candles, default=None)
    is_fresh = latest is not None and now - latest <= timedelta(minutes=5)
    print(
        f"[market-data] Intraday candles for {INSTRUMENT_KEY}: {len(candles)} rows; "
        f"latest current-day candle: {latest.isoformat() if latest else 'none'}; "
        f"current session data: {'fresh' if is_fresh else 'missing or stale'}."
    )
    return is_fresh

def get_option_chain(expiry_date):
    url = "https://api.upstox.com/v2/option/chain"
    params = {"instrument_key": INSTRUMENT_KEY, "expiry_date": expiry_date}
    payload = upstox_get(url, params)
    chain = payload.get("data") or []
    if not isinstance(chain, list):
        raise RuntimeError("Upstox option-chain response data was not a list")
    print(
        f"[market-data] Option chain for {INSTRUMENT_KEY} ({expiry_date}): "
        f"{len(chain)} rows."
    )
    if not chain:
        print("[market-data] Empty option chain; no entries will be monitored.")
    return chain

def find_closest_strikes(chain):
    best_ce, best_pe = None, None
    min_ce_diff, min_pe_diff = 999, 999

    for row in chain:
        strike = int(row.get("strike_price", 0))

        ce_ltp = get_option_ltp(row, "CE")
        if MIN_PREMIUM <= ce_ltp <= MAX_PREMIUM:
            diff = abs(ce_ltp - TARGET_PREMIUM)
            if diff < min_ce_diff:
                min_ce_diff = diff
                best_ce = {"strike": strike, "type": "CE", "ref_price": ce_ltp, "trigger": round(ce_ltp * ENTRY_MULTIPLIER, 2)}

        pe_ltp = get_option_ltp(row, "PE")
        if MIN_PREMIUM <= pe_ltp <= MAX_PREMIUM:
            diff = abs(pe_ltp - TARGET_PREMIUM)
            if diff < min_pe_diff:
                min_pe_diff = diff
                best_pe = {"strike": strike, "type": "PE", "ref_price": pe_ltp, "trigger": round(pe_ltp * ENTRY_MULTIPLIER, 2)}

    return best_ce, best_pe

def get_ltp(chain, strike, opt_type):
    for row in chain:
        if int(row.get("strike_price", 0)) == strike:
            return get_option_ltp(row, opt_type)
    return None

def load_state():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r") as f:
            return json.load(f)
    return {}

def save_state(state):
    with open(STATE_FILE, "w") as f:
        json.dump(state, f, indent=2)

def send_btst_exit(state):
    t = state["active_trade"]
    try:
        chain = get_option_chain(t["expiry"])
        exit_ltp = get_ltp(chain, t["strike"], t["type"])
        if not exit_ltp:
            raise RuntimeError(
                f"No exit quote returned for NIFTY {t['strike']} {t['type']}"
            )
        pnl_pts = round(exit_ltp - t["entry_price"], 2)
        send_telegram(
            f"🔔 *BTST EXIT ALERT (9:25 AM)*\n\n"
            f"Option: `NIFTY {t['strike']} {t['type']}` ({t['expiry']})\n"
            f"Entry: ₹{t['entry_price']}\n"
            f"Exit LTP: ₹{exit_ltp}\n"
            f"Est. P&L: `{pnl_pts:+} pts`"
        )
    except Exception:
        log_exception("BTST exit data fetch failed")
        send_telegram(
            f"🔔 *BTST EXIT ALERT (9:25 AM)*\n"
            f"Please exit `NIFTY {t['strike']} {t['type']}` manually."
        )
        return
    state["active_trade"] = None
    save_state(state)

def run_bot():
    now = datetime.now(IST)
    weekday = now.weekday()  # 0=Mon, 3=Thu, 4=Fri
    today_str = now.strftime("%Y-%m-%d")
    curr_time = now.strftime("%H:%M")
    phase = os.getenv("BOT_PHASE", "single")
    if phase not in {"morning", "afternoon", "single"}:
        raise RuntimeError(f"Unknown BOT_PHASE: {phase}")
    phase_end = {"morning": "12:00", "afternoon": "15:30", "single": "15:15"}[phase]
    state = load_state()
    print(
        f"[startup] NIFTY BTST bot started at {now.strftime('%Y-%m-%d %H:%M:%S %Z')} "
        f"(phase: {phase})"
    )
    for key, configured in (
        ("UPSTOX_ACCESS_TOKEN", UPSTOX_TOKEN),
        ("TELEGRAM_BOT_TOKEN", BOT_TOKEN),
        ("TELEGRAM_CHAT_ID", CHAT_ID),
    ):
        print(f"[config] {key}: {'present' if configured else 'missing'}")
    missing_config = []
    if not UPSTOX_TOKEN:
        missing_config.append("UPSTOX_ACCESS_TOKEN")
    if missing_config:
        message = f"[startup] ERROR: missing required configuration: {', '.join(missing_config)}"
        print(message)
        report_manual_status("not run because UPSTOX_ACCESS_TOKEN is missing.")
        return
    if not BOT_TOKEN or not CHAT_ID:
        print("[startup] Telegram notifications unavailable; market monitoring will continue.")

    # MANUAL TEST MODE
    if os.getenv("GITHUB_EVENT_NAME") == "workflow_dispatch" and (weekday not in [3, 4] or curr_time < "09:15" or curr_time >= "15:15"):
        check_telegram_commands(state)
        try:
            expiry = get_target_expiry()
            chain = get_option_chain(expiry)
            ce, pe = find_closest_strikes(chain)
            ce_txt = f"{ce['strike']} CE (₹{ce['ref_price']})" if ce else "None"
            pe_txt = f"{pe['strike']} PE (₹{pe['ref_price']})" if pe else "None"
            print(f"[watchlist] Expiry {expiry}; CE {ce_txt}; PE {pe_txt}.")
            report_manual_status(
                f"data check completed for expiry {expiry}; sample strikes: {ce_txt} | {pe_txt}. "
                "No BTST signal was monitored outside the active session."
            )
        except Exception:
            log_exception("Manual Upstox data check failed")
            report_manual_status("data check failed; see the workflow log for details.")
        return

    if phase == "morning" and curr_time >= phase_end:
        print(f"[startup] Morning job started at {curr_time}, after its {phase_end} cutoff; skipping.")
        report_manual_status("morning window has ended; no signal was monitored.")
        return
    if phase == "afternoon" and curr_time >= phase_end:
        print(f"[startup] Afternoon job started at {curr_time}, after market close; skipping.")
        report_manual_status("market window has ended; no signal was monitored.")
        return

    has_overnight = bool(state.get("active_trade") and state.get("trade_date") != today_str)

    if phase == "afternoon" and has_overnight:
        print("[resume] Closing an overnight trade not cleared by the morning job.")
        send_btst_exit(state)
        has_overnight = False

    if weekday not in [3, 4] and not has_overnight:
        print("[heartbeat] No overnight trade and not Thu/Fri; no setup monitoring is scheduled today.")
        report_manual_status("no BTST setup is scheduled today; no signal was triggered.")
        return

    if weekday not in [3, 4] and has_overnight:
        while datetime.now(IST).strftime("%H:%M") < "09:25":
            check_telegram_commands(state)
            time.sleep(15)
        send_btst_exit(state)
        report_manual_status("overnight trade exit check completed.")
        return

    if phase == "afternoon":
        watchlist = state.get("watchlist", {})
        if watchlist.get("date") == today_str:
            expiry = watchlist["expiry"]
            ce = watchlist.get("ce")
            pe = watchlist.get("pe")
            print(f"[resume] Restored today's watchlist for expiry {expiry}.")
        else:
            expiry, ce, pe = None, None, None
            print("[resume] No saved watchlist for today; new entries are disabled.")
            if os.getenv("GITHUB_EVENT_NAME") == "workflow_dispatch":
                send_telegram("⚠️ Afternoon job has no saved morning watchlist; continuing active-trade monitoring only.")
    else:
        while datetime.now(IST).strftime("%H:%M") < "09:20":
            check_telegram_commands(state)
            time.sleep(15)

        try:
            if not has_current_session_candle():
                print(
                    "[market-data] No fresh NIFTY candle for today; treating the session as closed "
                    "or data as temporarily unavailable. Skipping new-entry monitoring."
                )
                report_manual_status(
                    "no fresh NIFTY intraday data was available; this may be a market holiday "
                    "or a temporary data delay, so no entry setup was armed."
                )
                return
            expiry = get_target_expiry()
            chain = get_option_chain(expiry)
            ce, pe = find_closest_strikes(chain)
        except Exception:
            log_exception("Initial market data fetch failed")
            report_manual_status("market data could not be fetched; see the workflow log for details.")
            if has_overnight:
                while datetime.now(IST).strftime("%H:%M") < "09:25":
                    time.sleep(15)
                send_btst_exit(state)
            return

        print(
            f"[watchlist] Expiry {expiry}; "
            f"CE {ce if ce else 'no option in premium range'}; "
            f"PE {pe if pe else 'no option in premium range'}"
        )
        msg = f"📌 *NIFTY ₹60 BTST Watchlist (9:20 AM)*\nExpiry: `{expiry}`\n\n"
        if ce:
            msg += f"🟢 *CE:* `{ce['strike']} CE` | 9:20: ₹{ce['ref_price']} | Buy Above: *₹{ce['trigger']}*\n"
        else:
            msg += "🟢 *CE:* ₹50–₹75 range mein koi strike nahi.\n"
        if pe:
            msg += f"🔴 *PE:* `{pe['strike']} PE` | 9:20: ₹{pe['ref_price']} | Buy Above: *₹{pe['trigger']}*\n"
        else:
            msg += "🔴 *PE:* ₹50–₹75 range mein koi strike nahi.\n"
        if os.getenv("GITHUB_EVENT_NAME") == "workflow_dispatch":
            send_telegram(msg)
        state["watchlist"] = {"date": today_str, "expiry": expiry, "ce": ce, "pe": pe}
        save_state(state)

    active_trade = state.get("active_trade") if state.get("trade_date") == today_str else None
    exit_done = not has_overnight

    last_heartbeat = time.monotonic()
    while datetime.now(IST).strftime("%H:%M") < phase_end:
        loop_now = datetime.now(IST)
        curr_hm = loop_now.strftime("%H:%M")
        check_telegram_commands(state, expiry, ce, pe)
        if time.monotonic() - last_heartbeat >= 300:
            print(f"[heartbeat] Monitoring {loop_now.strftime('%Y-%m-%d %H:%M:%S %Z')}; no new setup triggered.")
            last_heartbeat = time.monotonic()

        if not exit_done and curr_hm >= "09:25":
            send_btst_exit(state)
            exit_done = True

        should_monitor = bool(active_trade) or (
            bool(ce or pe) and state.get("trade_closed_date") != today_str
        )
        if should_monitor:
            try:
                chain = get_option_chain(expiry or active_trade["expiry"])
                if not active_trade:
                    for opt in [ce, pe]:
                        if not opt:
                            continue
                        ltp = get_ltp(chain, opt["strike"], opt["type"])
                        if ltp and ltp >= opt["trigger"]:
                            sl = round(ltp * SL_MULTIPLIER, 2)
                            active_trade = {
                                "expiry": expiry,
                                "strike": opt["strike"],
                                "type": opt["type"],
                                "entry_price": ltp,
                                "sl": sl
                            }
                            state["active_trade"] = active_trade
                            state["trade_date"] = today_str
                            save_state(state)
                            send_telegram(
                                f"🚀 *BUY SIGNAL TRIGGERED (+50%)*\n\n"
                                f"Option: `NIFTY {opt['strike']} {opt['type']}` ({expiry})\n"
                                f"Entry Price: *₹{ltp}*\n"
                                f"Stop Loss (50%): *₹{sl}*\n"
                                f"Exit: Next Trading Day 9:25 AM"
                            )
                            break
                else:
                    ltp = get_ltp(chain, active_trade["strike"], active_trade["type"])
                    if ltp and ltp <= active_trade["sl"]:
                        send_telegram(
                            f"🛑 *STOP LOSS HIT (Intraday)*\n\n"
                            f"Option: `NIFTY {active_trade['strike']} {active_trade['type']}`\n"
                            f"SL: ₹{active_trade['sl']} | LTP: ₹{ltp}"
                        )
                        state["active_trade"] = None
                        state["trade_closed_date"] = today_str
                        active_trade = None
                        save_state(state)
            except Exception:
                log_exception("Option monitoring error")

        time.sleep(30)
    save_state(state)
    print(f"[complete] {phase} monitoring finished at {datetime.now(IST).strftime('%H:%M:%S %Z')}.")
    if os.getenv("GITHUB_EVENT_NAME") == "workflow_dispatch":
        triggered = state.get("trade_date") == today_str and state.get("active_trade")
        report_manual_status(
            "a BTST signal is active."
            if triggered
            else "monitoring finished; no BTST signal was triggered."
        )

if __name__ == "__main__":
    run_bot()
