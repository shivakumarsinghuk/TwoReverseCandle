"""Load and validate TwoReverseCandle strategy settings."""
import json
from datetime import datetime
from pathlib import Path


DEFAULTS = {
    "candle_interval": 5,
    "start_time": "09:20:00",
    "end_time": "15:30:00",
    "day_start_time": "09:15:00",
    "signal_start_time": "09:35:00",
    "signal_cutoff_time": "14:30:00",
    "force_exit_time": "14:50:00",
    "poll_seconds": 2,
    "bollinger_period": 20,
    "bollinger_std_dev": 2.0,
    "option_premium_band_low": 80.0,
    "option_premium_band_high": 130.0,
    "option_exit_points": 20.0,
    "option_strike_step": 50,
    "historical_option_candidate_count": 41,
    "historical_option_lookup_delay_seconds": 0.5,
    "target_exit": "exit1",
    "test_mode_start_time": "09:16:15",
    "test_mode_step_seconds": 60,
}

_CONFIG_PATH = Path(__file__).with_name("strategy_config.json")
_TARGET_EXITS = {None, "exit1", "exit2", "exit3", "exit4"}


def load_config(path=None):
    config = dict(DEFAULTS)
    config_path = Path(path) if path is not None else _CONFIG_PATH
    if config_path.exists():
        with config_path.open(encoding="utf-8") as config_file:
            loaded = json.load(config_file)
        if not isinstance(loaded, dict):
            raise ValueError(f"{config_path} must contain a JSON object")
        config.update(loaded)

    for key in (
        "candle_interval",
        "bollinger_period",
        "poll_seconds",
        "option_strike_step",
        "historical_option_candidate_count",
        "test_mode_step_seconds",
    ):
        value = config[key]
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError(f"'{key}' must be a positive integer")
    for key in (
        "bollinger_std_dev",
        "option_premium_band_low",
        "option_premium_band_high",
        "option_exit_points",
        "historical_option_lookup_delay_seconds",
    ):
        value = config[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)) \
                or value < 0 or (key != "historical_option_lookup_delay_seconds" and value == 0):
            raise ValueError(f"'{key}' must be a positive number")
    if config["option_premium_band_low"] > config["option_premium_band_high"]:
        raise ValueError("option premium band low must not exceed its high")
    if config["target_exit"] not in _TARGET_EXITS:
        raise ValueError("target_exit must be null or one of exit1, exit2, exit3, exit4")
    times = {}
    for key in (
        "start_time",
        "end_time",
        "day_start_time",
        "signal_start_time",
        "signal_cutoff_time",
        "force_exit_time",
        "test_mode_start_time",
    ):
        if not isinstance(config[key], str):
            raise ValueError(f"'{key}' must be a time string")
        try:
            times[key] = datetime.strptime(config[key], "%H:%M:%S").time()
        except ValueError as exc:
            raise ValueError(f"'{key}' must use HH:MM:SS format") from exc
    if times["start_time"] >= times["end_time"]:
        raise ValueError("start_time must be earlier than end_time")
    if times["signal_start_time"] >= times["signal_cutoff_time"]:
        raise ValueError("signal_start_time must be earlier than signal_cutoff_time")
    if times["force_exit_time"] >= times["end_time"]:
        raise ValueError("force_exit_time must be earlier than end_time")
    return config
