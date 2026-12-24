"""
Asian-session swing bot, Deriv Options account, Multipliers.

    python bot.py --check    connect and show what Deriv offers (NO trade)
    python bot.py            run the strategy
"""
import json
import logging
import sys
import time
from datetime import datetime, timezone

import screenshot
import settings
import strategy as st
from deriv import Deriv, DerivError

CFG = settings.load()                       # values come from config.ini
SYMBOL = CFG["symbol"]
CANDLE_SECONDS = CFG["timeframe_minutes"] * 60
ACTIVE_CAPITAL_RATIO = CFG["active_capital_ratio"]     # rule 1
MAX_DAILY_LOSS_RATIO = CFG["max_daily_loss_ratio"]     # rule 2
POLL_SECONDS = CFG["poll_seconds"]
MAX_STOP_FRACTION = 0.80        # stop must hit before 80% of the stake is gone
MAX_COMMISSION = 0.005          # sanity limit: 0.5% of (stake x multiplier)
STATE_FILE = "state.json"

log = logging.getLogger("bot")


def now():
    return datetime.now(timezone.utc)


def day_start():
    return int(now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp())


def read_traded_day():
    try:
        with open(STATE_FILE) as f:
            return json.load(f).get("traded_day")
    except (OSError, ValueError):
        return None


def save_traded_day(day):
    with open(STATE_FILE, "w") as f:
        json.dump({"traded_day": day}, f)


def todays_candles(api):
    """Closed 5-minute candles since 00:00 GMT."""
    t = now().timestamp()
    start = day_start()
    return [c for c in api.candles(SYMBOL, start, t, CANDLE_SECONDS)
            if c["time"] >= start and c["time"] + CANDLE_SECONDS <= t]


def todays_setup(candles):
    """(setup data, index of first candle after the session) or (None, None)."""
    hour = lambda c: datetime.fromtimestamp(c["time"], timezone.utc).hour
    session = [c for c in candles if st.SESSION_START_HOUR <= hour(c) < st.SESSION_END_HOUR]
    if not session or now().hour < st.SESSION_END_HOUR:
        return None, None
    after = [i for i, c in enumerate(candles) if hour(c) >= st.SESSION_END_HOUR]
    return st.price_and_range_tool(session), after[0] if after else len(candles)


def commission_rate(api, contract_type, multiplier):
    """
    Commission as a fraction of stake x multiplier.
    Quotes two stakes: if the figure grows with the stake it is money,
    if it stays the same it is a percentage.
    """
    small = api.proposal(SYMBOL, contract_type, 10, multiplier).get("commission")
    large = api.proposal(SYMBOL, contract_type, 100, multiplier).get("commission")
    if small is None or large is None:
        raise DerivError("Deriv did not report a commission; not trading.")
    small, large = float(small), float(large)
    if large > small * 3:
        rate = large / (100 * multiplier)       # money amount
    else:
        rate = large / 100                      # percentage
    log.info("Commission quotes: %s on stake 10, %s on stake 100 (x%g) -> %.4f%%",
             small, large, multiplier, rate * 100)
    if not 0 <= rate <= MAX_COMMISSION:
        raise DerivError(f"Commission {rate:.4%} looks wrong; not trading.")
    return rate


def size_trade(risk, stop_move, commission, multipliers, max_stake):
    """
    Finds (stake, multiplier) so that hitting the chart stop loses `risk` in total.
    stop_move = stop distance / price. Largest usable multiplier = smallest stake.
    """
    cost = stop_move + commission
    for m in sorted(multipliers, reverse=True):
        if m * cost > MAX_STOP_FRACTION:
            continue
        stake = int(risk / (m * cost) * 100) / 100      # round down to cents
        if 1.0 <= stake <= max_stake:
            return stake, m
    return None


def place_trade(api, signal, data, daily_loss, point=1.0):
    balance = api.balance()
    active = balance * ACTIVE_CAPITAL_RATIO
    remaining = active * MAX_DAILY_LOSS_RATIO - daily_loss
    if remaining <= 0:
        return {"status": "halted", "reason": "Daily loss limit reached."}
    risk = int(remaining * 100) / 100

    contract_type = "MULTUP" if signal == "buy" else "MULTDOWN"
    multipliers = api.multipliers(SYMBOL)
    if not multipliers:
        return {"status": "rejected", "reason": f"No multipliers offered for {SYMBOL}."}

    probe = api.proposal(SYMBOL, contract_type, 10, multipliers[0])
    spot = float(probe["spot"])
    levels = st.make_levels(signal, spot, data, point)
    if levels is None:
        return {"status": "rejected", "reason": "Price is already past the stop level."}
    level = st.determine_swing_point(data)
    if abs(spot - level) > st.MAX_CHASE * data["amount_in_usd"]:
        return {"status": "rejected", "reason": "Price has run too far from the point."}

    commission = commission_rate(api, contract_type, multipliers[0])
    # Deriv caps the stake per trade (2000 on EUR/USD at the time of writing)
    limit = probe.get("validation_params", {}).get("stake", {}).get("max")
    max_stake = min(active, float(limit)) if limit else active
    sized = size_trade(risk, abs(spot - levels[0]) / spot, commission, multipliers, max_stake)
    if sized is None:
        return {"status": "rejected", "reason": "No stake/multiplier fits this stop and risk."}
    stake, multiplier = sized

    # Deriv stop loss / take profit are amounts of money, commission included
    order = {"stop_loss": risk, "take_profit": round(risk * st.RISK_REWARD, 2)}
    quote = api.proposal(SYMBOL, contract_type, stake, multiplier, order)

    save_traded_day(str(now().date()))      # saved first, so a crash cannot buy twice
    receipt = api.buy(quote["id"], stake)
    try:        # queued straight away, so nothing below can lose the screenshots
        screenshot.remember(receipt["contract_id"], signal, SYMBOL, level)
    except Exception as e:
        log.warning("Bought, but could not queue screenshots: %s", e)
    result = {"status": "executed", "contract_id": receipt["contract_id"],
              "signal": signal.upper(), "stake": stake, "multiplier": multiplier,
              "stop_loss": order["stop_loss"], "take_profit": order["take_profit"],
              "chart_stop": round(levels[0], 2), "expected_commission":
              round(stake * multiplier * commission, 2)}
    try:
        contract = api.open_contract(receipt["contract_id"])
        result["actual_commission"] = contract.get("commission")
        result["deriv_stop_price"] = contract["limit_order"]["stop_loss"].get("value")
    except Exception as e:
        log.warning("Bought, but could not read the contract back: %s", e)
    return result


def step(api, done_day):
    """One check. Returns the date once nothing more should happen that day."""
    today = str(now().date())
    if done_day == today or not st.SESSION_END_HOUR <= now().hour < st.TRADE_END_HOUR:
        return done_day
    if read_traded_day() == today:
        return today

    candles = todays_candles(api)
    data, start = todays_setup(candles)
    if data is None:
        return done_day
    if data["direction"] == "choppy":
        log.info("Choppy session, no trade today.")
        return today
    found = st.market_confirmation(candles, start, data)
    if found is None:
        return done_day
    index, signal = found
    if index != len(candles) - 1:
        log.info("Today's signal already passed, not chasing it.")
        return today

    if any(p.get("underlying_symbol") == SYMBOL for p in api.open_positions()):
        log.info("A position is still open, skipping.")
        return today
    closed = api.closed_since(day_start())
    if any(t.get("purchase_time", 0) >= day_start() for t in closed):
        log.info("This account already traded today, skipping.")
        return today
    loss = max(0.0, -sum(float(t["sell_price"]) - float(t["buy_price"]) for t in closed))

    log.info("%s confirmed at point %.2f", signal.upper(), st.determine_swing_point(data))
    result = place_trade(api, signal, data, loss)
    log.info("Result: %s", result)
    return today


def check(api):
    log.info("Settings: %s", CFG)
    log.info("Account %s (%s), balance %.2f %s", api.account["account_id"],
             api.account_type, api.balance(), api.account["currency"])
    multipliers = api.multipliers(SYMBOL)
    log.info("%s multipliers: %s", SYMBOL, multipliers or "NONE OFFERED")
    if multipliers:
        commission_rate(api, "MULTUP", multipliers[0])
        quote = api.proposal(SYMBOL, "MULTUP", 10, multipliers[0])
        log.info("Test quote (not bought): price %s, commission %s, limits %s",
                 quote.get("spot"), quote.get("commission"), quote.get("validation_params"))
    candles = todays_candles(api)
    log.info("Candles so far today: %d", len(candles))
    data, _ = todays_setup(candles)
    if data:
        log.info("Setup: %s | swing point: %s", data, st.determine_swing_point(data))


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s",
                        handlers=[logging.StreamHandler(), logging.FileHandler("bot.log")])
    api = Deriv()
    if "--check" in sys.argv:
        api.connect()
        check(api)
        api.close()
        return

    done_day = None
    log.info("Bot started (%s account).", api.account_type)
    while True:
        try:
            if api.ws is None:
                api.connect()
            api.call({"ping": 1})
            done_day = step(api, done_day)
            screenshot.update(api, CANDLE_SECONDS,
                              (st.SESSION_START_HOUR, st.SESSION_END_HOUR))
        except KeyboardInterrupt:
            break
        except Exception as e:      # network drop etc: reconnect and carry on
            log.warning("Problem: %s. Retrying.", e)
            api.close()
            time.sleep(30)
        time.sleep(POLL_SECONDS)
    api.close()


if __name__ == "__main__":
    main()
