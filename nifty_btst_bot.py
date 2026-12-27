import requests
import time
import json
import os
from datetime import datetime
import pytz

# ================= CONFIG =================
BOT_TOKEN = os.getenv("BOT_TOKEN")
CHAT_ID = os.getenv("CHAT_ID")
STATE_FILE = "btst_state.json"
IST = pytz.timezone("Asia/Kolkata")

TARGET_PREMIUM = 60.0
MIN_PREMIUM = 50.0
MAX_PREMIUM = 75.0
ENTRY_MULTIPLIER = 1.50   # +50%
SL_MULTIPLIER = 0.50      # -50%
# ==========================================

def send_telegram(msg):
    if not BOT_TOKEN or not CHAT_ID:
        print("Missing BOT_TOKEN or CHAT_ID")
        return
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    try:
        requests.post(url, json={"chat_id": CHAT_ID, "text": msg, "parse_mode": "Markdown"}, timeout=10)
    except Exception as e:
        print(f"Telegram Error: {e}")

def get_nse_option_chain():
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
        "Accept": "*/*",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": "https://www.nseindia.com/option-chain"
    }
    session = requests.Session()
    session.get("https://www.nseindia.com", headers=headers, timeout=10)
    time.sleep(1.5)
    res = session.get("https://www.nseindia.com/api/option-chain-indices?symbol=NIFTY", headers=headers, timeout=15)
    res.raise_for_status()
    return res.json()

def select_expiry(expiry_dates):
    today_str = datetime.now(IST).strftime("%d-%b-%Y")
    if expiry_dates[0] == today_str and len(expiry_dates) > 1:
        return expiry_dates[1]
    return expiry_dates[0]

def find_closest_strikes(data, expiry):
    best_ce, best_pe = None, None
    min_ce_diff, min_pe_diff = 999, 999

    for row in data["records"]["data"]:
        if row.get("expiryDate") != expiry:
            continue
        strike = row["strikePrice"]

        if "CE" in row:
            ltp = row["CE"].get("lastPrice", 0)
            if MIN_PREMIUM <= ltp <= MAX_PREMIUM:
                diff = abs(ltp - TARGET_PREMIUM)
                if diff < min_ce_diff:
                    min_ce_diff = diff
                    best_ce = {"strike": strike, "type": "CE", "ref_price": ltp, "trigger": round(ltp * ENTRY_MULTIPLIER, 2)}

        if "PE" in row:
            ltp = row["PE"].get("lastPrice", 0)
            if MIN_PREMIUM <= ltp <= MAX_PREMIUM:
                diff = abs(ltp - TARGET_PREMIUM)
                if diff < min_pe_diff:
                    min_pe_diff = diff
                    best_pe = {"strike": strike, "type": "PE", "ref_price": ltp, "trigger": round(ltp * ENTRY_MULTIPLIER, 2)}

    return best_ce, best_pe

def get_ltp(data, expiry, strike, opt_type):
    for row in data["records"]["data"]:
        if row.get("expiryDate") == expiry and row.get("strikePrice") == strike:
            if opt_type in row:
                return row[opt_type].get("lastPrice", 0)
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
        data = get_nse_option_chain()
        exit_ltp = get_ltp(data, t["expiry"], t["strike"], t["type"]) or 0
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
    state = load_state()

    has_overnight = bool(state.get("active_trade") and state.get("trade_date") != today_str)

    # Agar Monday hai aur koi overnight trade nahi hai, toh band kar do
    if weekday not in [3, 4] and not has_overnight:
        print("No overnight trade and not Thu/Fri. Exiting.")
        return

    # 1. MONDAY EXIT ONLY (9:25 AM)
    if weekday not in [3, 4] and has_overnight:
        while datetime.now(IST).strftime("%H:%M") < "09:25":
            time.sleep(15)
        send_btst_exit(state)
        return

    # 2. THU & FRI: 9:20 AM SETUP
    while datetime.now(IST).strftime("%H:%M") < "09:20":
        time.sleep(15)

    try:
        data = get_nse_option_chain()
        expiry = select_expiry(data["records"]["expiryDates"])
        ce, pe = find_closest_strikes(data, expiry)
    except Exception as e:
        send_telegram(f"⚠️ *9:20 AM NSE Data Fetch Fail:*\n`{e}`")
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

    # 3. LIVE MONITORING (9:20 AM - 3:15 PM)
    active_trade = None
    exit_done = not has_overnight

    while datetime.now(IST).strftime("%H:%M") < "15:15":
        curr_hm = datetime.now(IST).strftime("%H:%M")

        # Friday 9:25 AM par Thursday wala BTST exit
        if not exit_done and curr_hm >= "09:25":
            send_btst_exit(state)
            exit_done = True

        if ce or pe:
            try:
                data = get_nse_option_chain()
                if not active_trade:
                    for opt in [ce, pe]:
                        if not opt:
                            continue
                        ltp = get_ltp(data, expiry, opt["strike"], opt["type"])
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
                    ltp = get_ltp(data, expiry, active_trade["strike"], active_trade["type"])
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
