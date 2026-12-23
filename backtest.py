"""
Replays past days with the bot's rules. Places NO trades.

    python backtest.py 180

Results are in R: 1R = the money risked on one trade. Commission is included.
"""
import csv
import logging
import sys
import time
from datetime import datetime, timezone

import strategy as st


def utc(ts):
    return datetime.fromtimestamp(ts, timezone.utc)


def run_backtest(candles, commission, point=1.0):
    days = {}
    for i, c in enumerate(candles):
        days.setdefault(utc(c["time"]).date(), []).append(i)

    trades, busy_until = [], -1
    for day, idx in sorted(days.items()):
        today = [candles[i] for i in idx if utc(candles[i]["time"]).hour < st.TRADE_END_HOUR]
        session = [c for c in today
                   if st.SESSION_START_HOUR <= utc(c["time"]).hour < st.SESSION_END_HOUR]
        start = next((k for k, c in enumerate(today)
                      if utc(c["time"]).hour >= st.SESSION_END_HOUR), None)
        if not session or start is None:
            continue
        data = st.price_and_range_tool(session)
        found = st.market_confirmation(today, start, data)
        if found is None:
            continue
        k, signal = found
        e = idx[0] + k + 1                              # next candle's open
        if e >= len(candles) or e - 1 <= busy_until or utc(candles[e]["time"]).date() != day:
            continue

        side = 1 if signal == "buy" else -1
        entry = candles[e]["open"]
        levels = st.make_levels(signal, entry, data, point)
        level = st.determine_swing_point(data)
        if levels is None or abs(entry - level) > st.MAX_CHASE * data["amount_in_usd"]:
            continue
        sl = levels[0]
        risk_move = abs(entry - sl) / entry + commission
        # price move needed so that profit AFTER commission is RISK_REWARD x risk
        tp = entry + side * entry * (st.RISK_REWARD * risk_move + commission)

        for j in range(e, len(candles)):
            c = candles[j]
            buy = side == 1
            if (c["low"] <= sl) if buy else (c["high"] >= sl):      # stop first (worst case)
                exit_price = min(sl, c["open"]) if buy else max(sl, c["open"])
            elif (c["high"] >= tp) if buy else (c["low"] <= tp):
                exit_price = tp
            else:
                continue
            r = (side * (exit_price - entry) / entry - commission) / risk_move
            trades.append({"date": str(day), "signal": signal, "entry": round(entry, 5),
                           "sl": round(sl, 5), "tp": round(tp, 5),
                           "exit": round(exit_price, 5), "R": round(r, 2),
                           "cost_share": round(commission / risk_move, 2)})
            busy_until = j
            break
        else:
            break
    return trades


def summary(trades):
    if not trades:
        return "no trades"
    total = peak = drawdown = 0.0
    for t in trades:
        total += t["R"]
        peak = max(peak, total)
        drawdown = max(drawdown, peak - total)
    wins = sum(t["R"] > 0 for t in trades)
    return (f"trades={len(trades)}  win rate={wins / len(trades):.0%}  total={total:+.1f}R  "
            f"average={total / len(trades):+.2f}R  worst drawdown={drawdown:.1f}R")


def main():
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    import bot
    from deriv import Deriv
    n_days = int(sys.argv[1]) if len(sys.argv) > 1 else 180
    api = Deriv()
    api.connect()
    multipliers = api.multipliers(bot.SYMBOL)
    if not multipliers:
        sys.exit(f"No multipliers offered for {bot.SYMBOL}.")
    commission = bot.commission_rate(api, "MULTUP", multipliers[0])

    end, candles = bot.day_start(), {}
    print(f"Downloading {n_days} days (a few minutes)...")
    t = end - n_days * 86400
    while t < end:
        stop = min(t + 900 * bot.CANDLE_SECONDS, end)
        for c in api.candles(bot.SYMBOL, t, stop - 1, bot.CANDLE_SECONDS):
            if t <= c["time"] < stop:
                candles[c["time"]] = c
        t = stop
        time.sleep(2.1)                           # stay inside Deriv's rate limit
    api.close()
    candles = [candles[k] for k in sorted(candles)]
    if not candles:
        sys.exit("No history returned.")

    trades = run_backtest(candles, commission)
    print(f"{bot.SYMBOL}: {utc(candles[0]['time']).date()} to {utc(candles[-1]['time']).date()}, "
          f"commission {commission:.4%}")
    half = len(trades) // 2
    print("ALL        ", summary(trades))
    print("FIRST HALF ", summary(trades[:half]))
    print("SECOND HALF", summary(trades[half:]))
    if trades:
        share = sum(t["cost_share"] for t in trades) / len(trades)
        print(f"Commission is {share:.0%} of the money risked, on average")
    if trades:
        with open("trades.csv", "w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=trades[0].keys())
            writer.writeheader()
            writer.writerows(trades)
        print("Every trade saved to trades.csv")


if __name__ == "__main__":
    main()
