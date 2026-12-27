import requests
import time
import json
import os
from datetime import datetime
import pytz

# ================= CONFIG =================
BOT_TOKEN = os.getenv("BOT_TOKEN")
CHAT_ID = os.getenv("CHAT_ID")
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

def send_telegram(msg):
    if not BOT_TOKEN or not CHAT_ID:
        print("Missing BOT_TOKEN or CHAT_ID")
        return
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    try:
        requests.post(url, json={"chat_id": CHAT_ID, "text": msg, "parse_mode": "Markdown"}, timeout=10)
    except Exception as e:
        print(f"Telegram Error: {e}")

def check_telegram_commands(state, expiry=None, ce=None, pe=None):
    global LAST_UPDATE_ID
    if not BOT_TOKEN:
        return
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/getUpdates"
    params = {"offset": LAST_UPDATE_ID + 1, "timeout": 1}
    try:
        res = requests.get(url, params=params, timeout=5).json()
        for item in res.get("result", []):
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
    except Exception as e:
        print(f"Command check error: {e}")

def upstox_headers():
    return {
        "Accept": "application/json",
        "Authorization": f"Bearer {UPSTOX_TOKEN}"
    }

def get_target_expiry():
    url = "https://api.upstox.com/v2/option/contract"
    res = requests.get(url, headers=upstox_headers(), params={"instrument_key": INSTRUMENT_KEY}, timeout=15)
    res.raise_for_status()
    data = res.json().get("data", [])
    expiries = sorted(list({item["expiry"] for item in data if "expiry" in item}))
    today_str = datetime.now(IST).strftime("%Y-%m-%d")
    if expiries and expiries[0] == today_str and len(expiries) > 1:
        return expiries[1]
    return expiries[0]

def get_option_chain(expiry_date):
    url = "https://api.upstox.com/v2/option/chain"
    params = {"instrument_key": INSTRUMENT_KEY, "expiry_date": expiry_date}
    res = requests.get(url, headers=upstox_headers(), params=params, timeout=15)
    res.raise_for_status()
    return res.json().get("data", [])

def find_closest_strikes(chain):
    best_ce, best_pe = None, None
    min_ce_diff, min_pe_diff = 999, 999

    for row in chain:
        strike = int(row.get("strike_price", 0))

        ce_ltp = row.get("call_options", {}).get("market_data", {}).get("ltp", 0)
        if MIN_PREMIUM <= ce_ltp <= MAX_PREMIUM:
            diff = abs(ce_ltp - TARGET_PREMIUM)
            if diff < min_ce_diff:
                min_ce_diff = diff
                best_ce = {"strike": strike, "type": "CE", "ref_price": ce_ltp, "trigger": round(ce_ltp * ENTRY_MULTIPLIER, 2)}

        pe_ltp = row.get("put_options", {}).get("market_data", {}).get("ltp", 0)
        if MIN_PREMIUM <= pe_ltp <= MAX_PREMIUM:
            diff = abs(pe_ltp - TARGET_PREMIUM)
            if diff < min_pe_diff:
                min_pe_diff = diff
                best_pe = {"strike": strike, "type": "PE", "ref_price": pe_ltp, "trigger": round(pe_ltp * ENTRY_MULTIPLIER, 2)}

    return best_ce, best_pe

def get_ltp(chain, strike, opt_type):
    key = "call_options" if opt_type == "CE" else "put_options"
    for row in chain:
        if int(row.get("strike_price", 0)) == strike:
            return row.get(key, {}).get("market_data", {}).get("ltp", 0)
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
        exit_ltp = get_ltp(chain, t["strike"], t["type"]) or 0
        pnl_pts = round(exit_ltp - t["entry_price"], 2)
        send_telegram(
            f"🔔 *BTST EXIT ALERT (9:25 AM)*\n\n"
            f"Option: `NIFTY {t['strike']} {t['type']}` ({t['expiry']})\n"
            f"Entry: ₹{t['entry_price']}\n"
            f"Exit LTP: ₹{exit_ltp}\n"
            f"Est. P&L: `{pnl_pts:+} pts`"
        )
    except Exception:
        send_telegram(
            f"🔔 *BTST EXIT ALERT (9:25 AM)*\n"
            f"Please exit `NIFTY {t['strike']} {t['type']}` manually."
        )
    state["active_trade"] = None
    save_state(state)

def run_bot():
    now = datetime.now(IST)
    weekday = now.weekday()  # 0=Mon, 3=Thu, 4=Fri
    today_str = now.strftime("%Y-%m-%d")
    curr_time = now.strftime("%H:%M")
    state = load_state()

    # MANUAL TEST MODE
    if os.getenv("GITHUB_EVENT_NAME") == "workflow_dispatch" and (weekday not in [3, 4] or curr_time < "09:15" or curr_time >= "15:15"):
        check_telegram_commands(state)
        try:
            expiry = get_target_expiry()
            chain = get_option_chain(expiry)
            ce, pe = find_closest_strikes(chain)
            ce_txt = f"{ce['strike']} CE (₹{ce['ref_price']})" if ce else "None"
            pe_txt = f"{pe['strike']} PE (₹{pe['ref_price']})" if pe else "None"
            send_telegram(
                f"✅ *UPSTOX + TELEGRAM TEST SUCCESSFUL!*\n\n"
                f"Expiry: `{expiry}`\n"
                f"Sample Strikes: `{ce_txt}` | `{pe_txt}`"
            )
        except Exception as e:
            send_telegram(f"⚠️ *Upstox Data Fetch Fail:*\n`{e}`")
        return

    has_overnight = bool(state.get("active_trade") and state.get("trade_date") != today_str)

    if weekday not in [3, 4] and not has_overnight:
        print("No overnight trade and not Thu/Fri. Exiting.")
        return

    if weekday not in [3, 4] and has_overnight:
        while datetime.now(IST).strftime("%H:%M") < "09:25":
            check_telegram_commands(state)
            time.sleep(15)
        send_btst_exit(state)
        return

    while datetime.now(IST).strftime("%H:%M") < "09:20":
        check_telegram_commands(state)
        time.sleep(15)

    try:
        expiry = get_target_expiry()
        chain = get_option_chain(expiry)
        ce, pe = find_closest_strikes(chain)
    except Exception as e:
        send_telegram(f"⚠️ *9:20 AM Upstox Data Fail:*\n`{e}`")
        if has_overnight:
            while datetime.now(IST).strftime("%H:%M") < "09:25":
                time.sleep(15)
            send_btst_exit(state)
        return

    msg = f"📌 *NIFTY ₹60 BTST Watchlist (9:20 AM)*\nExpiry: `{expiry}`\n\n"
    if ce:
        msg += f"🟢 *CE:* `{ce['strike']} CE` | 9:20: ₹{ce['ref_price']} | Buy Above: *₹{ce['trigger']}*\n"
    else:
        msg += "🟢 *CE:* ₹50–₹75 range mein koi strike nahi.\n"
    if pe:
        msg += f"🔴 *PE:* `{pe['strike']} PE` | 9:20: ₹{pe['ref_price']} | Buy Above: *₹{pe['trigger']}*\n"
    else:
        msg += "🔴 *PE:* ₹50–₹75 range mein koi strike nahi.\n"
    send_telegram(msg)

    active_trade = None
    exit_done = not has_overnight

    while datetime.now(IST).strftime("%H:%M") < "15:15":
        curr_hm = datetime.now(IST).strftime("%H:%M")
        check_telegram_commands(state, expiry, ce, pe)

        if not exit_done and curr_hm >= "09:25":
            send_btst_exit(state)
            exit_done = True

        if ce or pe:
            try:
                chain = get_option_chain(expiry)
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
                        save_state(state)
                        break
            except Exception as e:
                print(f"Loop error: {e}")

        time.sleep(30)

if __name__ == "__main__":
    run_bot()
