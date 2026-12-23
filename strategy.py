"""
Strategy logic only (no MT5 here), so the live bot and the backtest use the SAME rules.

A candle is a dict: {"time": epoch_seconds, "open", "high", "low", "close", "spread"}
"""

# ---------------- DEFAULTS: change config.ini, not these (settings.py overrides them) ----
SESSION_START_HOUR = 0      # Asian session, GMT
SESSION_END_HOUR = 7        # swing point is calculated here
TRADE_END_HOUR = 20         # no new entries after this hour

SWING_RATIO = 0.146
CHOPPY_RATIO = 0.80         # biggest rise and biggest fall this similar = choppy, skip day
TOUCH_TOLERANCE = 0.03      # "close to the point" = within 3% of the range
TOUCHES_NEEDED = 2
MAX_CHASE = 0.20            # skip if price already ran 20% of the range away from the point

BB_PERIOD = 20
BB_STD = 2.0

STOP_MODE = "structure"     # "structure" = beyond the session extreme, "points" = fixed distance
STOP_BUFFER = 0.02          # structure mode: extra room, as a fraction of the range
STOP_POINTS = 10.0          # points mode only (MT5 points, often very small)
RISK_REWARD = 3.0


def cal_moving_avg(closes: list, period: int = None):
    """Simple moving average of the last `period` closes (None if not enough data)."""
    period = period or BB_PERIOD
    if len(closes) < period:
        return None
    return sum(closes[-period:]) / period


def bollinger(closes: list, period: int = None, num_std: float = None):
    """Returns (lower, middle, upper) or None."""
    period = period or BB_PERIOD
    num_std = num_std or BB_STD
    middle = cal_moving_avg(closes, period)
    if middle is None:
        return None
    std = (sum((c - middle) ** 2 for c in closes[-period:]) / period) ** 0.5
    return middle - num_std * std, middle, middle + num_std * std


def price_and_range_tool(session: list) -> dict:
    """
    Finds the biggest move inside the session, like TradingView's price range tool.
    up_down = high came first, then fell to the low.
    down_up = low came first, then rose to the high.
    amount_in_usd is the size of the move in PRICE units (not account profit).
    """
    data = {"highest_point": 0.0, "lowest_point": 0.0,
            "amount_in_usd": 0.0, "direction": "choppy"}
    if len(session) < 2:
        return data

    best_rise = (0.0, 0.0, 0.0)   # (size, low, high)
    best_fall = (0.0, 0.0, 0.0)
    low_so_far, high_so_far = session[0]["low"], session[0]["high"]

    for c in session[1:]:
        if c["high"] - low_so_far > best_rise[0]:
            best_rise = (c["high"] - low_so_far, low_so_far, c["high"])
        if high_so_far - c["low"] > best_fall[0]:
            best_fall = (high_so_far - c["low"], c["low"], high_so_far)
        low_so_far = min(low_so_far, c["low"])
        high_so_far = max(high_so_far, c["high"])

    bigger = max(best_rise[0], best_fall[0])
    if bigger <= 0 or min(best_rise[0], best_fall[0]) >= CHOPPY_RATIO * bigger:
        return data

    direction = "down_up" if best_rise[0] > best_fall[0] else "up_down"
    size, low, high = best_rise if direction == "down_up" else best_fall
    data.update(highest_point=high, lowest_point=low,
                amount_in_usd=size, direction=direction)
    return data


def determine_swing_point(data: dict):
    """Returns the swing price, or None for a choppy day."""
    if data["direction"] == "up_down":
        return data["highest_point"] - SWING_RATIO * data["amount_in_usd"]
    if data["direction"] == "down_up":
        return data["lowest_point"] + SWING_RATIO * data["amount_in_usd"]
    return None


def market_confirmation(candles: list, start: int, data: dict):
    """
    Checks closed candles from index `start` (first candle after the session).
    Returns (index_of_confirming_candle, "buy"/"sell") or None.

    down_up -> BUY at the swing point (support)
    up_down -> SELL at the swing point (resistance)
    """
    level = determine_swing_point(data)
    if level is None:
        return None

    buy = data["direction"] == "down_up"
    size = data["amount_in_usd"]
    tol = TOUCH_TOLERANCE * size
    touches, in_zone, last_touch = 0, False, None

    for i in range(start, len(candles)):
        c = candles[i]

        # setup is dead if price closes beyond the session extreme
        if (buy and c["close"] < data["lowest_point"]) or \
           (not buy and c["close"] > data["highest_point"]):
            return None

        # distance from the point on the side price is coming from
        gap = (c["low"] - level) if buy else (level - c["high"])
        if gap <= tol:
            if not in_zone:
                touches += 1
                in_zone = True
            last_touch = i
        elif gap > 2 * tol:          # must move away before a new touch counts
            in_zone = False

        if touches < TOUCHES_NEEDED or i - last_touch > 2:
            continue

        bands = bollinger([x["close"] for x in candles[:i + 1]])
        if bands is None:
            continue
        _, middle, _ = bands

        if buy:
            ok = (c["close"] > c["open"] and c["close"] > level
                  and c["low"] < middle and c["close"] - level <= MAX_CHASE * size)
        else:
            ok = (c["close"] < c["open"] and c["close"] < level
                  and c["high"] > middle and level - c["close"] <= MAX_CHASE * size)
        if ok:
            return i, "buy" if buy else "sell"

    return None


def make_levels(signal: str, entry: float, data: dict, point: float):
    """Returns (stop_loss, take_profit), or None if the stop is on the wrong side."""
    side = 1 if signal == "buy" else -1
    if STOP_MODE == "points":
        sl = entry - side * STOP_POINTS * point
    else:
        extreme = data["lowest_point"] if signal == "buy" else data["highest_point"]
        sl = extreme - side * STOP_BUFFER * data["amount_in_usd"]

    risk = (entry - sl) * side
    if risk <= 0:
        return None
    return sl, entry + side * RISK_REWARD * risk
