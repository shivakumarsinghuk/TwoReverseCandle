from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pandas as pd

from BusinessLogic.TwoReverseCandle.DataTypes.paper_trade_data import (
    ExitSnapshot,
    TwoReverseCandleTrade,
)
from BusinessLogic.TwoReverseCandle.Logic.two_reverse_candle_engine import (
    STATE_IN_TRADE,
    STATE_WAITING_ENTRY,
    TwoReverseCandleEngine,
    _DirectionState,
)
from BusinessLogic.TwoReverseCandle.Logic.pattern_rules import (
    calculate_exit_levels,
    detect_two_candle_setup,
    resolve_current_month_nifty_future_symbol,
)
from BusinessLogic.TwoReverseCandle.Logic.option_selection import select_cheapest_in_band
from DataTypes.defines import (
    CLOSE_PRICE,
    DATE_TIME,
    HIGH_PRICE,
    LOW_PRICE,
    OPEN_PRICE,
    VOLUME_DATA,
    VWAP,
)


def _candle(open_price, high, low, close, vwap):
    return {
        OPEN_PRICE: open_price,
        HIGH_PRICE: high,
        LOW_PRICE: low,
        CLOSE_PRICE: close,
        VWAP: vwap,
        DATE_TIME: "",
    }


def test_buy_requires_two_red_candles_entirely_above_vwap_and_calculates_levels():
    first = _candle(105, 110, 103, 104, 100)
    second = _candle(104, 108, 102, 103, 101)

    setup = detect_two_candle_setup(first, second, "BUY")

    assert setup is not None
    assert setup.entry_level == 110
    assert setup.stop_loss == 102
    assert setup.pattern_length == 8
    assert calculate_exit_levels(setup) == {
        "stop_loss": 102,
        "exit1": 118,
        "exit2": 126,
    }


def test_buy_rejects_candle_touching_vwap_or_not_red():
    first = _candle(105, 110, 100, 104, 100)
    second = _candle(104, 108, 102, 103, 101)
    assert detect_two_candle_setup(first, second, "BUY") is None

    first = _candle(105, 110, 103, 106, 100)
    assert detect_two_candle_setup(first, second, "BUY") is None


def test_sell_requires_two_green_candles_entirely_below_vwap_and_calculates_levels():
    first = _candle(95, 98, 90, 97, 100)
    second = _candle(96, 99, 92, 98, 101)

    setup = detect_two_candle_setup(first, second, "SELL")

    assert setup is not None
    assert setup.entry_level == 90
    assert setup.stop_loss == 99
    assert setup.pattern_length == 9
    assert calculate_exit_levels(setup) == {
        "stop_loss": 99,
        "exit1": 81,
        "exit2": 72,
    }


def test_sell_rejects_candle_touching_vwap_or_not_green():
    first = _candle(95, 100, 90, 97, 100)
    second = _candle(96, 99, 92, 98, 101)
    assert detect_two_candle_setup(first, second, "SELL") is None

    first = _candle(95, 98, 90, 94, 100)
    assert detect_two_candle_setup(first, second, "SELL") is None


def test_future_resolution_prefers_the_unexpired_contract_for_the_current_month():
    class Broker:
        def get_future_name(self, index_name, expiry):
            assert index_name == "NIFTY"
            self.expiry = expiry
            return f"NIFTY-FUT-{expiry}"

    broker = Broker()
    symbol, expiry = resolve_current_month_nifty_future_symbol(broker, "2026-12-01")

    assert symbol == f"NIFTY-FUT-{expiry}"
    assert expiry.endswith("DEC-2026")


def test_option_selection_returns_the_cheapest_contract_of_the_requested_type():
    chain = pd.DataFrame([
        {"symbol": "NIFTY-CE-1", "option_type": "CE", "ltp": "105"},
        {"symbol": "NIFTY-CE-2", "option_type": "CE", "ltp": "95"},
        {"symbol": "NIFTY-PE-1", "option_type": "PE", "ltp": "85"},
    ])

    assert select_cheapest_in_band(chain, "CE", 80, 110) == ("NIFTY-CE-2", 95.0)


def test_configured_option_exit4_closes_when_option_premium_reaches_its_target():
    engine = object.__new__(TwoReverseCandleEngine)
    engine.cfg = {
        "force_exit_time": "14:50:00",
        "target_exit": "exit4",
        "bollinger_period": 20,
        "bollinger_std_dev": 2,
    }
    engine.last_candle_data = None
    engine.quotes_utility = SimpleNamespace(
        get_quote_data=lambda: {"NIFTY-CE": SimpleNamespace(ltp=120.0)})
    engine.obj_paper_trade_writer = None
    engine.completed_trades = []
    engine.pending_eod_trades = []
    engine.candle_interval_minutes = 5
    engine.logic_name = "test"

    state = _DirectionState("BUY")
    state.state = STATE_IN_TRADE
    state.option_symbol = "NIFTY-CE"
    state.current_trade = TwoReverseCandleTrade(
        entry_option_price=100.0,
        stop_loss=90.0,
        exit1_level=130.0,
        exit2_level=140.0,
        exit4_option_target=120.0,
    )

    engine._TwoReverseCandleEngine__check_exit_hits(
        state, datetime(2026, 12, 1, 10, 0), future_ltp=110.0)

    assert state.state != STATE_IN_TRADE
    assert engine.completed_trades[0].exit4_hit.is_hit
    assert engine.completed_trades[0].close_reason == "EXIT4"


def test_test_mode_constructor_accepts_a_replay_date():
    args = SimpleNamespace(
        test_mode=True,
        date="2026-12-14",
        login_data={},
    )
    broker_utility_manager = SimpleNamespace(
        get_utility_object=lambda login_data: SimpleNamespace())
    quotes_utility = SimpleNamespace(set_trade_utility=lambda trade_utility: None)

    with patch(
        "BusinessLogic.TwoReverseCandle.Logic.two_reverse_candle_engine.threading.Thread"
    ):
        engine = TwoReverseCandleEngine(args, broker_utility_manager, quotes_utility)

    assert engine.test_mode
    assert engine.session_date_str == "2026-12-14"


def test_interval_argument_overrides_strategy_config():
    args = SimpleNamespace(
        test_mode=True,
        date="2026-12-14",
        interval=10,
        login_data={},
    )
    broker_utility_manager = SimpleNamespace(
        get_utility_object=lambda login_data: SimpleNamespace())
    quotes_utility = SimpleNamespace(set_trade_utility=lambda trade_utility: None)

    with patch(
        "BusinessLogic.TwoReverseCandle.Logic.two_reverse_candle_engine.load_config",
        return_value={"candle_interval": 5},
    ), patch(
        "BusinessLogic.TwoReverseCandle.Logic.two_reverse_candle_engine.threading.Thread"
    ):
        engine = TwoReverseCandleEngine(args, broker_utility_manager, quotes_utility)

    assert engine.candle_interval_minutes == 10


def test_live_entry_uses_completed_one_minute_candle_extremes_after_setup_closes():
    engine = object.__new__(TwoReverseCandleEngine)
    engine.test_mode = False
    engine.session_date_str = "2026-12-14"
    engine.future_symbol = "NIFTY-FUT"
    engine.candle_interval_minutes = 10
    engine.cfg = {
        "day_start_time": "09:15:00",
        "signal_cutoff_time": "14:30:00",
    }
    setup = detect_two_candle_setup(
        _candle(95, 98, 90, 97, 100),
        _candle(96, 99, 92, 98, 101),
        "SELL",
    )
    setup.first_candle[DATE_TIME] = "2026-12-14 11:45:00"
    setup.second_candle[DATE_TIME] = "2026-12-14 11:55:00"
    state = _DirectionState("SELL")
    state.state = STATE_WAITING_ENTRY
    state.setup = setup
    engine.directions = {"SELL": state}
    engine.processed_entry_candle_count = 0
    engine._TwoReverseCandleEngine__enter_trade = Mock()
    engine.quotes_utility = SimpleNamespace(fetchOHLC=Mock(return_value=pd.DataFrame([
        {DATE_TIME: "2026-12-14 12:04:00", HIGH_PRICE: 91, LOW_PRICE: 89},
        {DATE_TIME: "2026-12-14 12:10:00", HIGH_PRICE: 91, LOW_PRICE: 89},
    ])))

    TwoReverseCandleEngine._TwoReverseCandleEngine__process_live_entry_candles(
        engine, datetime(2026, 12, 14, 12, 11))

    enter_trade = engine._TwoReverseCandleEngine__enter_trade
    enter_trade.assert_called_once()
    args = enter_trade.call_args.args
    assert args[:3] == (state, setup.entry_level, datetime(2026, 12, 14, 12, 11))
    assert enter_trade.call_args.kwargs["confirm_bar"][DATE_TIME] \
        == "2026-12-14 12:10:00"
    assert engine.processed_entry_candle_count == 2


def test_test_mode_enters_from_historical_candles_and_option_premium():
    engine = object.__new__(TwoReverseCandleEngine)
    engine.test_mode = True
    engine.test_option_symbol = "NIFTY-TEST-CE"
    engine.session_date_str = "2026-12-14"
    engine.future_symbol = "NIFTY26DECFUT"
    engine.candle_interval_minutes = 5
    engine.cfg = {
        "signal_start_time": "09:35:00",
        "signal_cutoff_time": "14:30:00",
        "force_exit_time": "14:50:00",
        "target_exit": "exit1",
        "bollinger_period": 20,
        "bollinger_std_dev": 2,
        "option_exit_points": 20,
        "option_premium_band_low": 80,
        "option_premium_band_high": 130,
    }
    engine.logic_name = "test"
    engine.trade_utility = SimpleNamespace(
        get_broker_utility=lambda: SimpleNamespace(OPTION_MARKET_TYPE="OPT"))
    engine.test_option_candles = {
        "NIFTY-TEST-CE": pd.DataFrame([
            {DATE_TIME: "2026-12-14 09:40:00", CLOSE_PRICE: 100.0},
            {DATE_TIME: "2026-12-14 09:41:00", CLOSE_PRICE: 125.0},
        ])
    }
    main_rows = [
        _candle(90, 91, 89, 90, 0),
        _candle(90, 91, 89, 90, 0),
        _candle(90, 91, 89, 90, 0),
        _candle(105, 110, 103, 104, 0),
        _candle(104, 108, 102, 103, 0),
    ]
    for index, row in enumerate(main_rows):
        row[DATE_TIME] = f"2026-12-14 09:{15 + 5 * index:02}:00"
        row[VOLUME_DATA] = 100
    entry_rows = [
        {DATE_TIME: "2026-12-14 09:39:00", HIGH_PRICE: 109, LOW_PRICE: 108, CLOSE_PRICE: 109},
        {DATE_TIME: "2026-12-14 09:40:00", HIGH_PRICE: 111, LOW_PRICE: 109, CLOSE_PRICE: 110},
        {DATE_TIME: "2026-12-14 09:41:00", HIGH_PRICE: 119, LOW_PRICE: 115, CLOSE_PRICE: 118},
    ]
    engine.test_day_candles = {
        5: pd.DataFrame(main_rows),
        1: pd.DataFrame(entry_rows),
    }
    engine.processed_candle_count = 0
    engine.processed_entry_candle_count = 0
    engine.completed_trades = []
    engine.pending_eod_trades = []
    engine.obj_paper_trade_writer = None
    engine.logic_name = "test"
    engine.directions = {
        "BUY": _DirectionState("BUY"),
        "SELL": _DirectionState("SELL"),
    }
    engine.last_candle_data = None

    engine._TwoReverseCandleEngine__process_replay_candles(datetime(2026, 12, 14, 9, 41))

    state = engine.directions["BUY"]
    assert state.state == STATE_IN_TRADE
    assert state.current_trade.option_name == "NIFTY-TEST-CE"
    assert state.current_trade.entry_option_price == 100.0
    assert state.current_trade.entry_future_price == 110.0
    assert state.current_trade.confirm_candle.timestamp == "2026-12-14 09:40:00"
    assert state.current_trade.confirm_candle.open is None
    assert state.current_trade.confirm_candle.close == 110.0

    engine._TwoReverseCandleEngine__process_replay_candles(datetime(2026, 12, 14, 9, 42))

    assert engine.completed_trades[0].exit1_hit.is_hit
    assert engine.completed_trades[0].close_reason == "EXIT1"
    assert engine.completed_trades[0].exit1_hit.option_price == 125.0
    assert engine.completed_trades[0].mfe == 9.0
    assert engine.completed_trades[0].mfe_time == "2026-12-14 09:41:00"


def test_target_closed_trade_gets_eod_mark_before_sheet_logging():
    engine = object.__new__(TwoReverseCandleEngine)
    engine.obj_paper_trade_writer = Mock()
    engine.obj_paper_trade_writer.write_trade.return_value = True
    engine.pending_eod_trades = []
    engine.completed_trades = []
    engine.candle_interval_minutes = 10
    engine.logic_name = "test"
    engine.test_mode = True
    engine.session_date_str = "2026-12-14"
    engine.cfg = {"force_exit_time": "14:50:00"}
    engine.directions = {"BUY": _DirectionState("BUY")}
    engine._TwoReverseCandleEngine__historical_option_close = Mock(return_value=105.0)

    state = _DirectionState("BUY")
    state.state = STATE_IN_TRADE
    state.current_trade = TwoReverseCandleTrade(
        entry_option_price=100.0,
        sl_hit=ExitSnapshot(),
    )
    state.close_reason = "EXIT1"

    engine._TwoReverseCandleEngine__finalize_trade(state)

    assert engine.obj_paper_trade_writer.write_trade.call_count == 0
    assert not engine.completed_trades[0].exit5_eod.is_hit
    assert engine.pending_eod_trades == engine.completed_trades

    eod_bar = {
        DATE_TIME: "2026-12-14 14:49:00",
        CLOSE_PRICE: 123.0,
    }
    engine._TwoReverseCandleEngine__process_replay_entry_bar(
        eod_bar, datetime(2026, 12, 14, 14, 50))

    assert engine.completed_trades[0].exit5_eod.future_price == 123.0
    assert engine.completed_trades[0].exit5_eod.option_price == 105.0
    assert engine.completed_trades[0].exit5_eod.timestamp == "2026-12-14 14:49:00"
    assert engine.completed_trades[0].exit5_eod.is_hit
    engine.obj_paper_trade_writer.write_trade.assert_called_once_with(
        engine.completed_trades[0], 10)
    assert engine.pending_eod_trades == []


def test_new_setup_does_not_replace_open_trade_setup():
    engine = object.__new__(TwoReverseCandleEngine)
    engine.logic_name = "test"
    state = _DirectionState("BUY")
    old_setup = detect_two_candle_setup(
        _candle(105, 110, 103, 104, 100),
        _candle(104, 108, 102, 103, 101),
        "BUY",
    )
    state.setup = old_setup
    state.state = STATE_IN_TRADE
    replacement = detect_two_candle_setup(
        _candle(115, 120, 113, 114, 110),
        _candle(114, 118, 112, 113, 111),
        "BUY",
    )

    accepted = engine._TwoReverseCandleEngine__set_pending_setup(
        state, replacement, "10:00:00")

    assert not accepted
    assert state.state == STATE_IN_TRADE
    assert state.setup is old_setup


def test_third_red_candle_cancels_pending_buy_setup_and_requires_fresh_pair():
    engine = object.__new__(TwoReverseCandleEngine)
    engine.logic_name = "test"
    state = _DirectionState("BUY")
    old_setup = detect_two_candle_setup(
        _candle(105, 110, 103, 104, 100),
        _candle(104, 108, 102, 103, 101),
        "BUY",
    )
    state.setup = old_setup
    state.state = STATE_WAITING_ENTRY
    third_red = _candle(103, 107, 102, 102, 101)

    engine._TwoReverseCandleEngine__process_setup_candidate(
        state, old_setup.second_candle, third_red, 2)

    assert state.state != STATE_WAITING_ENTRY
    assert state.setup is None

    # Do not let the cancelled third candle overlap the next setup.
    engine._TwoReverseCandleEngine__process_setup_candidate(
        state, third_red, _candle(102, 106, 101, 101, 100), 3)
    assert state.state != STATE_WAITING_ENTRY

    fresh_first = _candle(101, 105, 100, 100, 99)
    fresh_second = _candle(100, 104, 99, 99, 98)
    engine._TwoReverseCandleEngine__process_setup_candidate(
        state, fresh_first, fresh_second, 4)
    assert state.state == STATE_WAITING_ENTRY
    assert state.setup.first_candle is fresh_first


def test_third_green_candle_cancels_pending_sell_setup_and_requires_fresh_pair():
    engine = object.__new__(TwoReverseCandleEngine)
    engine.logic_name = "test"
    state = _DirectionState("SELL")
    old_setup = detect_two_candle_setup(
        _candle(95, 98, 90, 97, 100),
        _candle(96, 99, 92, 98, 101),
        "SELL",
    )
    state.setup = old_setup
    state.state = STATE_WAITING_ENTRY
    third_green = _candle(98, 100, 94, 99, 101)

    engine._TwoReverseCandleEngine__process_setup_candidate(
        state, old_setup.second_candle, third_green, 2)

    assert state.state != STATE_WAITING_ENTRY
    assert state.setup is None

    engine._TwoReverseCandleEngine__process_setup_candidate(
        state, third_green, _candle(99, 101, 95, 100, 102), 3)
    assert state.state != STATE_WAITING_ENTRY

    fresh_first = _candle(100, 102, 96, 101, 103)
    fresh_second = _candle(101, 103, 97, 102, 104)
    engine._TwoReverseCandleEngine__process_setup_candidate(
        state, fresh_first, fresh_second, 4)
    assert state.state == STATE_WAITING_ENTRY
    assert state.setup.first_candle is fresh_first
