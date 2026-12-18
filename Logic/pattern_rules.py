"""Pure rules for the two-reverse-candle NIFTY futures strategy."""
from dataclasses import dataclass
from datetime import datetime

from DataTypes.defines import CLOSE_PRICE, HIGH_PRICE, LOW_PRICE, OPEN_PRICE, VWAP
from Utility.utility import generate_monthly_expiry_dates


@dataclass(frozen=True)
class TwoCandleSetup:
    direction: str
    first_candle: object
    second_candle: object
    entry_level: float
    stop_loss: float
    pattern_length: float


def detect_two_candle_setup(first_candle, second_candle, direction):
    """Return a setup for two consecutive qualifying candles, otherwise None."""
    if direction not in ("BUY", "SELL"):
        raise ValueError(f"unsupported trade direction: {direction}")

    opens = (float(first_candle[OPEN_PRICE]), float(second_candle[OPEN_PRICE]))
    closes = (float(first_candle[CLOSE_PRICE]), float(second_candle[CLOSE_PRICE]))
    highs = (float(first_candle[HIGH_PRICE]), float(second_candle[HIGH_PRICE]))
    lows = (float(first_candle[LOW_PRICE]), float(second_candle[LOW_PRICE]))
    vwaps = (float(first_candle[VWAP]), float(second_candle[VWAP]))

    if direction == "BUY":
        qualifies = all(close < open_price and low > vwap
                        for open_price, close, low, vwap in zip(opens, closes, lows, vwaps))
        entry_level = max(highs)
        stop_loss = min(lows)
    else:
        qualifies = all(close > open_price and high < vwap
                        for open_price, close, high, vwap in zip(opens, closes, highs, vwaps))
        entry_level = min(lows)
        stop_loss = max(highs)

    if not qualifies:
        return None

    pattern_length = max(highs) - min(lows)
    return TwoCandleSetup(direction, first_candle, second_candle, entry_level, stop_loss,
                          pattern_length)


def calculate_exit_levels(setup):
    """Return fixed stop and Exit-1/Exit-2 levels from the combined two-candle range."""
    distance = setup.pattern_length
    if setup.direction == "BUY":
        return {
            "stop_loss": setup.stop_loss,
            "exit1": setup.entry_level + distance,
            "exit2": setup.entry_level + 2 * distance,
        }
    return {
        "stop_loss": setup.stop_loss,
        "exit1": setup.entry_level - distance,
        "exit2": setup.entry_level - 2 * distance,
    }


def resolve_current_month_nifty_future_symbol(broker, trade_date_str):
    """Prefer the NIFTY monthly future expiring in the trade date's month."""
    trade_date = datetime.strptime(trade_date_str, "%Y-%m-%d")
    expiries = generate_monthly_expiry_dates(trade_date, 1)
    eligible = [expiry for expiry in expiries
                if datetime.strptime(expiry, "%d-%b-%Y") >= trade_date]
    if not eligible:
        next_year = datetime(trade_date.year + 1, 1, 1)
        eligible = generate_monthly_expiry_dates(next_year, 1)
    if not eligible:
        raise RuntimeError(f"No NIFTY monthly future expiry found for {trade_date_str}")

    current_month_expiries = [
        expiry for expiry in eligible
        if datetime.strptime(expiry, "%d-%b-%Y").year == trade_date.year
        and datetime.strptime(expiry, "%d-%b-%Y").month == trade_date.month
    ]
    expiry = current_month_expiries[0] if current_month_expiries else eligible[0]
    return broker.get_future_name("NIFTY", expiry), expiry


def time_of_day(date_time_str):
    """Return the local wall-clock time from broker candle timestamps."""
    time_part = date_time_str.split(" ")[-1].replace("Z", "+00:00")
    return datetime.fromisoformat(f"2000-01-01 {time_part}").strftime("%H:%M:%S")
