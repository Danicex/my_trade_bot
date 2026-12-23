"""Loads config.ini, checks the values and applies them to the strategy."""
import configparser
import os

import strategy as st

PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.ini")

# (section, key): (type, lowest, highest)
RULES = {
    ("market", "symbol"): (str, None, None),
    ("market", "timeframe_minutes"): (int, 1, 60),
    ("session", "start_hour"): (int, 0, 23),
    ("session", "end_hour"): (int, 1, 23),
    ("session", "trade_end_hour"): (int, 1, 24),
    ("strategy", "swing_ratio"): (float, 0.0, 0.9),
    ("strategy", "choppy_ratio"): (float, 0.0, 1.01),
    ("strategy", "touch_tolerance"): (float, 0.0, 0.5),
    ("strategy", "touches_needed"): (int, 1, 10),
    ("strategy", "max_chase"): (float, 0.0, 1.0),
    ("strategy", "bollinger_period"): (int, 2, 200),
    ("strategy", "bollinger_std"): (float, 0.1, 5.0),
    ("stop", "mode"): (str, None, None),
    ("stop", "buffer"): (float, 0.0, 1.0),
    ("stop", "stop_distance"): (float, 0.00001, 1e9),
    ("risk", "active_capital_ratio"): (float, 0.01, 1.0),
    ("risk", "max_daily_loss_ratio"): (float, 0.001, 0.10),
    ("risk", "risk_reward"): (float, 0.5, 20.0),
    ("screenshots", "folder"): (str, None, None),
    ("bot", "poll_seconds"): (int, 5, 300),
}


def load(path=PATH):
    parser = configparser.ConfigParser(interpolation=None)
    if not parser.read(path):
        raise SystemExit(f"Config file not found: {path}")

    for section in parser.sections():
        for key in parser[section]:
            if (section, key) not in RULES:
                raise SystemExit(f"config.ini: unknown setting [{section}] {key}")

    values = {}
    for (section, key), (kind, low, high) in RULES.items():
        try:
            value = kind(parser[section][key].strip())
        except KeyError:
            raise SystemExit(f"config.ini: missing [{section}] {key}")
        except ValueError:
            raise SystemExit(f"config.ini: [{section}] {key} must be a number")
        if low is not None and not low <= value <= high:
            raise SystemExit(f"config.ini: [{section}] {key} must be between {low} and {high}")
        values[key] = value

    if values["timeframe_minutes"] not in (1, 2, 3, 5, 10, 15, 30, 60):
        raise SystemExit("config.ini: timeframe_minutes must be 1, 2, 3, 5, 10, 15, 30 or 60")
    if not values["start_hour"] < values["end_hour"] < values["trade_end_hour"]:
        raise SystemExit("config.ini: hours must be start_hour < end_hour < trade_end_hour")
    if values["mode"] not in ("structure", "fixed"):
        raise SystemExit("config.ini: mode must be structure or fixed")

    st.SESSION_START_HOUR = values["start_hour"]
    st.SESSION_END_HOUR = values["end_hour"]
    st.TRADE_END_HOUR = values["trade_end_hour"]
    st.SWING_RATIO = values["swing_ratio"]
    st.CHOPPY_RATIO = values["choppy_ratio"]
    st.TOUCH_TOLERANCE = values["touch_tolerance"]
    st.TOUCHES_NEEDED = values["touches_needed"]
    st.MAX_CHASE = values["max_chase"]
    st.BB_PERIOD = values["bollinger_period"]
    st.BB_STD = values["bollinger_std"]
    st.STOP_MODE = "points" if values["mode"] == "fixed" else "structure"
    st.STOP_BUFFER = values["buffer"]
    st.STOP_POINTS = values["stop_distance"]     # used with point = 1.0
    st.RISK_REWARD = values["risk_reward"]
    return values
