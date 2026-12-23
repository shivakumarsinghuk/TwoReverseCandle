"""Live paper-trading engine for the two-reverse-candle NIFTY strategy."""
import threading
import time
import traceback
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pandas as pd

from DataTypes.defines import CLOSE_PRICE, DATE_TIME, HIGH_PRICE, LOW_PRICE, OPEN_PRICE, VWAP
from Utility.utility import (
    compute_bollinger_bands,
    compute_vwap,
    generate_monthly_expiry_dates,
    generate_weekly_expiry_dates,
)
from ..Config.config_loader import load_config
from ..DataTypes.paper_trade_data import CandleSnapshot, ExitSnapshot, TwoReverseCandleTrade
from .option_selection import select_cheapest_in_band
from .pattern_rules import (
    calculate_exit_levels,
    detect_two_candle_setup,
    resolve_current_month_nifty_future_symbol,
    time_of_day,
)


IST = ZoneInfo("Asia/Kolkata")
CHAIN_UNDERLYING_SYMBOL = "NIFTY50-INDEX"
STATE_SEEK_PATTERN = "SEEK_PATTERN"
STATE_WAITING_ENTRY = "WAITING_ENTRY"
STATE_IN_TRADE = "IN_TRADE"


class _DirectionState:
    def __init__(self, direction):
        self.direction = direction
        self.state = STATE_SEEK_PATTERN
        self.setup = None
        self.current_trade = None
        self.option_symbol = ""
        self.close_reason = ""
        self.ignore_setup_through_index = -1


class TwoReverseCandleEngine:
    FUTURE_MARKET_TYPE = "FUT"
    DEFAULT_OPTION_MARKET_TYPE = "OPT"

    def __init__(self, args, broker_utility_manager, quotes_utility):
        self.args = args
        self.cfg = load_config()
        self.logic_name = "LogicTwoReverseCandle"
        self.index_name = "NIFTY"
        interval_override = getattr(args, "interval", None)
        if interval_override is not None:
            if isinstance(interval_override, bool) or not isinstance(interval_override, int) \
                    or interval_override <= 0:
                raise ValueError("--interval must be a positive integer")
            self.cfg["candle_interval"] = interval_override
        self.candle_interval_minutes = self.cfg["candle_interval"]
        self.test_mode = bool(getattr(args, "test_mode", False))
        if self.test_mode and not getattr(args, "date", None):
            raise ValueError("--date YYYY-MM-DD is required when --test_mode is true")
        self.session_date_str = args.date if self.test_mode else datetime.now(IST).date().strftime("%Y-%m-%d")
        self.test_option_symbol = getattr(args, "test_option_symbol", None)
        if self.test_option_symbol:
            self.test_option_symbol = self.test_option_symbol.strip().upper().split(":")[-1]
        self.future_symbol = ""
        self.current_expiry = ""
        self.last_candle_data = None
        self.processed_candle_count = 0
        self.processed_entry_candle_count = 0
        self.test_clock = None
        self.test_day_candles = {}
        self.test_option_candles = {}
        self.pending_eod_trades = []
        self.directions = {
            "BUY": _DirectionState("BUY"),
            "SELL": _DirectionState("SELL"),
        }
        self.completed_trades = []
        self.pre_requisite_complete_event = threading.Event()
        self.startup_error = None

        self.trade_utility = broker_utility_manager.get_utility_object(args.login_data)
        self.quotes_utility = quotes_utility
        self.quotes_utility.set_trade_utility(self.trade_utility)
        self.log_to_gsheet = bool(getattr(args, "log_to_gsheet", False))
        self.obj_paper_trade_writer = None
        if self.log_to_gsheet:
            from ..UserInterface.gsheet.paper_trade import UserInterfacePaperTrade
            self.obj_paper_trade_writer = UserInterfacePaperTrade(args.key)

        self.pre_requisite_thread = threading.Thread(
            target=self.pre_requisite_thread_handler,
            name="TwoReverseCandlePrerequisites",
        )
        self.execute_thread = threading.Thread(
            target=self.execute,
            name="TwoReverseCandleExecution",
        )
        self.pre_requisite_thread.start()
        self.execute_thread.start()

    def get_broker_utility(self):
        return self.trade_utility

    def get_thread_info(self):
        return self.execute_thread

    def pre_requisite_thread_handler(self):
        try:
            broker = self.trade_utility.get_broker_utility()
            self.future_symbol, self.current_expiry = resolve_current_month_nifty_future_symbol(
                broker, self.session_date_str)
            if self.test_mode:
                self.__load_test_day_candles(broker, self.candle_interval_minutes)
                self.__load_test_day_candles(broker, 1)
                if self.test_day_candles[self.candle_interval_minutes] is None \
                        or self.test_day_candles[self.candle_interval_minutes].empty:
                    raise RuntimeError(f"No {self.candle_interval_minutes}-minute future candles for "
                                       f"{self.session_date_str}")
                if self.test_day_candles[1] is None or self.test_day_candles[1].empty:
                    raise RuntimeError(f"No 1-minute future candles for {self.session_date_str}")
                self.test_clock = datetime.strptime(
                    f"{self.session_date_str} {self.cfg['test_mode_start_time']}",
                    "%Y-%m-%d %H:%M:%S",
                )
                print(self.logic_name, ": TEST MODE replaying", self.session_date_str,
                      "using", self.future_symbol)
            else:
                self.quotes_utility.add_stocks([self.future_symbol], [self.FUTURE_MARKET_TYPE])
                print(self.logic_name, ": Current-month NIFTY future:", self.future_symbol)
        except Exception as exc:
            self.startup_error = exc
            print(self.logic_name, ": Startup failed:", exc)
            traceback.print_exc()
        finally:
            self.pre_requisite_complete_event.set()

    def execute(self):
        self.pre_requisite_complete_event.wait()
        if self.startup_error is not None:
            return

        if self.test_mode:
            self.__execute_test_mode()
            return

        while datetime.now(IST).strftime("%H:%M:%S") < self.cfg["end_time"]:
            now = datetime.now(IST).replace(tzinfo=None)
            now_time = now.strftime("%H:%M:%S")
            if now_time >= self.cfg["start_time"]:
                self.__process_new_candles(now)
                self.__process_live_entry_candles(now)
                self.__check_directions(now)
            time.sleep(self.cfg["poll_seconds"])

        self.force_close_open_trade()

    def __process_new_candles(self, now):
        if self.test_mode:
            self.__process_replay_candles(now)
            return

        candles = self.quotes_utility.fetchOHLC(
            self.future_symbol,
            f"{self.session_date_str} {self.cfg['day_start_time']}",
            now.strftime("%Y-%m-%d %H:%M:%S"),
            interval=f"{self.candle_interval_minutes}minute",
            all_data=True,
            market_type=self.FUTURE_MARKET_TYPE,
        )
        if candles is None or candles.empty:
            return

        candles = self.__closed_candles(candles, now)
        if candles.empty:
            return
        candles = candles.copy()
        candles[VWAP] = [
            compute_vwap(candles, last_loc=index + 1)
            for index in range(len(candles))
        ]
        self.last_candle_data = candles

        for index in range(self.processed_candle_count, len(candles)):
            if index == 0:
                continue
            first = candles.iloc[index - 1]
            second = candles.iloc[index]
            candle_time = time_of_day(str(second[DATE_TIME]))
            if not (self.cfg["signal_start_time"] <= candle_time < self.cfg["signal_cutoff_time"]):
                continue

            for state in self.directions.values():
                self.__process_setup_candidate(state, first, second, index)

        self.processed_candle_count = len(candles)

    def __process_live_entry_candles(self, now):
        if now.strftime("%H:%M:%S") >= self.cfg["signal_cutoff_time"] \
                or not any(state.state == STATE_WAITING_ENTRY
                           for state in self.directions.values()):
            return

        candles = self.quotes_utility.fetchOHLC(
            self.future_symbol,
            f"{self.session_date_str} {self.cfg['day_start_time']}",
            now.strftime("%Y-%m-%d %H:%M:%S"),
            interval="1minute",
            all_data=True,
            market_type=self.FUTURE_MARKET_TYPE,
        )
        if candles is None or candles.empty:
            return

        candles = self.__closed_by(candles, 1, now)
        if candles.empty:
            return

        for index in range(self.processed_entry_candle_count, len(candles)):
            bar = candles.iloc[index]
            close_time = self.__candle_close_datetime(bar, 1)
            bar_start = close_time - timedelta(minutes=1)
            for state in self.directions.values():
                if state.state != STATE_WAITING_ENTRY:
                    continue
                if close_time.strftime("%H:%M:%S") >= self.cfg["signal_cutoff_time"]:
                    self.__reset_direction(state)
                    continue

                setup_close = self.__candle_close_datetime(
                    state.setup.second_candle, self.candle_interval_minutes)
                if bar_start < setup_close:
                    continue

                high, low = float(bar[HIGH_PRICE]), float(bar[LOW_PRICE])
                entered = high >= state.setup.entry_level if state.direction == "BUY" \
                    else low <= state.setup.entry_level
                if entered:
                    self.__enter_trade(
                        state, state.setup.entry_level, close_time, confirm_bar=bar)

        self.processed_entry_candle_count = len(candles)

    def __execute_test_mode(self):
        step = timedelta(seconds=self.cfg["test_mode_step_seconds"])
        end_time = datetime.strptime(
            f"{self.session_date_str} {self.cfg['end_time']}", "%Y-%m-%d %H:%M:%S")
        while self.test_clock <= end_time:
            self.__process_replay_candles(self.test_clock)
            self.test_clock += step
        self.force_close_open_trade()
        print(self.logic_name, f": TEST MODE completed; trades={len(self.completed_trades)}")

    def __process_replay_candles(self, now):
        main_candles = self.__closed_by(
            self.test_day_candles[self.candle_interval_minutes],
            self.candle_interval_minutes,
            now,
        )
        entry_candles = self.__closed_by(self.test_day_candles[1], 1, now)
        if main_candles.empty and entry_candles.empty:
            return

        if not main_candles.empty:
            main_candles = main_candles.copy()
            main_candles[VWAP] = [
                compute_vwap(main_candles, last_loc=index + 1)
                for index in range(len(main_candles))
            ]

        events = []
        for index in range(self.processed_candle_count, len(main_candles)):
            row = main_candles.iloc[index]
            close_time = self.__candle_close_datetime(row, self.candle_interval_minutes)
            events.append((close_time, 0, index, row))
        for index in range(self.processed_entry_candle_count, len(entry_candles)):
            row = entry_candles.iloc[index]
            close_time = self.__candle_close_datetime(row, 1)
            events.append((close_time, 1, index, row))
        events.sort(key=lambda event: (event[0], event[1]))

        for close_time, event_type, index, row in events:
            if event_type == 0:
                self.last_candle_data = main_candles.iloc[:index + 1].copy()
                candle_time = time_of_day(str(row[DATE_TIME]))
                if self.cfg["signal_start_time"] <= candle_time < self.cfg["signal_cutoff_time"] \
                        and index > 0:
                    for state in self.directions.values():
                        self.__process_setup_candidate(
                            state, main_candles.iloc[index - 1], row, index)
            else:
                self.__process_replay_entry_bar(row, close_time)

        self.processed_candle_count = len(main_candles)
        self.processed_entry_candle_count = len(entry_candles)

    def __load_test_day_candles(self, broker, interval_minutes):
        data = broker.fetchOHLC(
            self.future_symbol,
            f"{self.session_date_str} {self.cfg['day_start_time']}",
            f"{self.session_date_str} {self.cfg['end_time']}",
            interval=f"{interval_minutes}minute",
            all_data=True,
            market_type=self.FUTURE_MARKET_TYPE,
        )
        if data is not None and not data.empty and DATE_TIME in data.columns:
            data = data.copy()
            timestamps = pd.to_datetime(data[DATE_TIME])
            if timestamps.dt.tz is not None:
                data[DATE_TIME] = timestamps.dt.tz_localize(None)
        self.test_day_candles[interval_minutes] = data
        print(self.logic_name, f": loaded {0 if data is None else len(data)} "
              f"{interval_minutes}-minute candles for {self.session_date_str}")

    def __closed_by(self, data, interval_minutes, now):
        if data is None or data.empty:
            return data.iloc[0:0].copy() if data is not None else pd.DataFrame()
        closes = data[DATE_TIME].astype(str).map(
            lambda stamp: self.__candle_close_datetime(
                {DATE_TIME: stamp}, interval_minutes))
        return data[(closes <= now).values].reset_index(drop=True)

    def __candle_close_datetime(self, row, interval_minutes):
        candle_start = datetime.strptime(
            f"{self.session_date_str} {time_of_day(str(row[DATE_TIME]))}",
            "%Y-%m-%d %H:%M:%S",
        )
        return candle_start + timedelta(minutes=interval_minutes)

    def __process_replay_entry_bar(self, bar, close_time):
        bar_start = datetime.strptime(
            f"{self.session_date_str} {time_of_day(str(bar[DATE_TIME]))}",
            "%Y-%m-%d %H:%M:%S",
        )
        if close_time.strftime("%H:%M:%S") >= self.cfg["force_exit_time"]:
            self.__mark_pending_eod_trades(
                float(bar[CLOSE_PRICE]),
                str(bar[DATE_TIME]),
                lambda trade: self.__historical_option_close(trade.option_name, close_time),
            )
        for state in self.directions.values():
            if state.state == STATE_IN_TRADE:
                if bar_start >= datetime.strptime(
                        state.current_trade.entry_timestamp, "%Y-%m-%d %H:%M:%S"):
                    self.__check_replay_exit(state, bar, close_time)
                continue
            if state.state != STATE_WAITING_ENTRY:
                continue
            if close_time.strftime("%H:%M:%S") >= self.cfg["signal_cutoff_time"]:
                print(self.logic_name, f": ({state.direction}) setup expired before entry")
                self.__reset_direction(state)
                continue

            setup_close = self.__candle_close_datetime(
                state.setup.second_candle, self.candle_interval_minutes)
            if bar_start < setup_close:
                continue
            high = float(bar[HIGH_PRICE])
            low = float(bar[LOW_PRICE])
            entered = high >= state.setup.entry_level if state.direction == "BUY" \
                else low <= state.setup.entry_level
            if entered:
                self.__enter_trade(state, state.setup.entry_level, close_time, confirm_bar=bar)

    def __check_replay_exit(self, state, bar, close_time):
        trade = state.current_trade
        option_price = self.__historical_option_close(state.option_symbol, close_time)
        option_price = option_price if option_price is not None else trade.entry_option_price
        timestamp = str(bar[DATE_TIME])
        self.__update_mae_mfe_range(
            trade, float(bar[HIGH_PRICE]), float(bar[LOW_PRICE]), timestamp)

        if close_time.strftime("%H:%M:%S") >= self.cfg["force_exit_time"]:
            trade.exit5_eod = ExitSnapshot(
                future_price=float(bar[CLOSE_PRICE]),
                option_price=option_price,
                timestamp=timestamp,
                is_hit=True,
            )
            state.close_reason = "EOD"
            self.__finalize_trade(state)
            return

        high, low = float(bar[HIGH_PRICE]), float(bar[LOW_PRICE])
        self.__mark_replay_target(
            trade.sl_hit, trade.stop_loss, high, low, option_price,
            timestamp, state.direction, is_stop=True,
        )
        self.__mark_replay_target(
            trade.exit1_hit, trade.exit1_level, high, low, option_price,
            timestamp, state.direction,
        )
        self.__mark_replay_target(
            trade.exit2_hit, trade.exit2_level, high, low, option_price,
            timestamp, state.direction,
        )
        bollinger_level = self.__bollinger_exit_level(state.direction)
        if bollinger_level is not None:
            trade.exit3_level = bollinger_level
            self.__mark_replay_target(
                trade.exit3_hit, bollinger_level, high, low, option_price,
                timestamp, state.direction,
            )
        if not trade.exit4_hit.is_hit and option_price >= trade.exit4_option_target:
            trade.exit4_hit = ExitSnapshot(
                future_price=float(bar[CLOSE_PRICE]),
                option_price=option_price,
                timestamp=timestamp,
                is_hit=True,
            )

        if trade.sl_hit.is_hit:
            state.close_reason = "SL"
        elif self.cfg["target_exit"] is not None \
                and getattr(trade, f"{self.cfg['target_exit']}_hit").is_hit:
            state.close_reason = self.cfg["target_exit"].upper()
        if state.close_reason:
            self.__finalize_trade(state)

    @staticmethod
    def __mark_replay_target(hit, level, high, low, option_price, timestamp, direction,
                             is_stop=False):
        if hit.is_hit or level <= 0:
            return
        if is_stop:
            reached = low <= level if direction == "BUY" else high >= level
        else:
            reached = high >= level if direction == "BUY" else low <= level
        if reached:
            hit.future_price = level
            hit.option_price = option_price
            hit.timestamp = timestamp
            hit.is_hit = True

    def __process_setup_candidate(self, state, first, second, candle_index):
        if state.state == STATE_IN_TRADE:
            return

        if state.state == STATE_WAITING_ENTRY and self.__is_same_color_candle(
                second, state.direction):
            print(
                self.logic_name,
                f": [{second[DATE_TIME]}] ({state.direction}) third consecutive "
                f"{'red' if state.direction == 'BUY' else 'green'} candle; "
                "cancelling pending setup and waiting for a fresh pair",
            )
            self.__reset_direction(state)
            state.ignore_setup_through_index = candle_index
            return

        # Do not let the third candle that invalidated a setup overlap with the next
        # two-candle pattern. The next candidate must start after that candle.
        if candle_index <= state.ignore_setup_through_index + 1:
            return

        setup = detect_two_candle_setup(first, second, state.direction)
        if setup is None:
            return
        state.ignore_setup_through_index = -1
        self.__set_pending_setup(state, setup, second[DATE_TIME])

    @staticmethod
    def __is_same_color_candle(candle, direction):
        open_price = float(candle[OPEN_PRICE])
        close_price = float(candle[CLOSE_PRICE])
        return close_price < open_price if direction == "BUY" else close_price > open_price

    def __set_pending_setup(self, state, setup, timestamp):
        if state.state == STATE_IN_TRADE:
            return False
        if state.state == STATE_WAITING_ENTRY:
            print(
                self.logic_name,
                f": [{timestamp}] ({state.direction}) replacing pending two-candle setup "
                "with the newer pattern",
            )
        state.setup = setup
        state.state = STATE_WAITING_ENTRY
        print(
            self.logic_name,
            f": [{timestamp}] ({state.direction}) two-candle setup "
            f"entry={setup.entry_level:.2f} SL={setup.stop_loss:.2f} "
            f"range={setup.pattern_length:.2f}",
        )
        return True

    def __closed_candles(self, candles, now):
        starts = pd.to_datetime(
            self.session_date_str + " "
            + candles[DATE_TIME].astype(str).map(time_of_day)
        )
        closes = starts + pd.Timedelta(minutes=self.candle_interval_minutes)
        return candles[(closes <= now).values].reset_index(drop=True)

    def __check_directions(self, now):
        if now.strftime("%H:%M:%S") >= self.cfg["force_exit_time"]:
            future_ltp = self.__ltp(self.future_symbol)
            if future_ltp is not None:
                self.__mark_pending_eod_trades(
                    future_ltp,
                    now.strftime("%Y-%m-%d %H:%M:%S"),
                    lambda trade: self.__ltp(trade.option_name),
                )
        for state in self.directions.values():
            if state.state == STATE_WAITING_ENTRY:
                if now.strftime("%H:%M:%S") >= self.cfg["signal_cutoff_time"]:
                    print(self.logic_name, f": ({state.direction}) setup expired before entry")
                    self.__reset_direction(state)
                    continue
                future_ltp = self.__ltp(self.future_symbol)
                if future_ltp is not None and self.__entry_triggered(state, future_ltp):
                    self.__enter_trade(state, future_ltp, now)
            elif state.state == STATE_IN_TRADE:
                self.__check_exit_hits(state, now)

    @staticmethod
    def __entry_triggered(state, future_ltp):
        if state.direction == "BUY":
            return future_ltp >= state.setup.entry_level
        return future_ltp <= state.setup.entry_level

    def __enter_trade(self, state, future_ltp, now, confirm_bar=None):
        broker = self.trade_utility.get_broker_utility()
        option_type = "CE" if state.direction == "BUY" else "PE"
        if self.test_mode:
            option_symbol, option_price = self.__select_historical_option(
                future_ltp, option_type, now)
        else:
            get_option_chain = getattr(broker, "getOptionChain", None)
            if not callable(get_option_chain):
                print(self.logic_name, ": Broker does not provide an option-chain API; dropping setup")
                self.__reset_direction(state)
                return
            try:
                chain_df, _, _ = get_option_chain(CHAIN_UNDERLYING_SYMBOL)
            except Exception as exc:
                print(self.logic_name, ": Option-chain lookup failed:", exc)
                traceback.print_exc()
                self.__reset_direction(state)
                return

            option_symbol, option_price = select_cheapest_in_band(
                chain_df,
                option_type,
                self.cfg["option_premium_band_low"],
                self.cfg["option_premium_band_high"],
            )
        if option_symbol is None:
            print(self.logic_name, f": No historical/live {option_type} option available; dropping setup")
            self.__reset_direction(state)
            return

        option_symbol = option_symbol.split(":")[-1]
        if not self.test_mode:
            broker_option_market_type = getattr(
                broker, "OPTION_MARKET_TYPE", self.DEFAULT_OPTION_MARKET_TYPE)
            self.quotes_utility.add_stocks([option_symbol], [broker_option_market_type])

        setup = state.setup
        levels = calculate_exit_levels(setup)
        entry_timestamp = now.strftime("%Y-%m-%d %H:%M:%S")
        trade = TwoReverseCandleTrade(
            date=self.session_date_str,
            future=self.future_symbol,
            option_name=option_symbol,
            trade_type=state.direction,
            first_candle=self.__to_snapshot(setup.first_candle),
            second_candle=self.__to_snapshot(setup.second_candle),
            confirm_candle=self.__to_snapshot(confirm_bar) if confirm_bar is not None else
            CandleSnapshot(timestamp=entry_timestamp, close=float(future_ltp)),
            entry_future_price=setup.entry_level,
            entry_option_price=option_price,
            entry_timestamp=entry_timestamp,
            stop_loss=levels["stop_loss"],
            exit1_level=levels["exit1"],
            exit2_level=levels["exit2"],
            exit4_option_target=option_price + self.cfg["option_exit_points"],
            mae_time=entry_timestamp,
            mfe_time=entry_timestamp,
        )
        state.current_trade = trade
        state.option_symbol = option_symbol
        state.state = STATE_IN_TRADE

        print(
            self.logic_name,
            f": ({state.direction}) paper entry {option_type} {option_symbol} "
            f"at future={setup.entry_level:.2f}, option={option_price:.2f}; "
            f"SL={trade.stop_loss:.2f}, Exit1={trade.exit1_level:.2f}, "
            f"Exit2={trade.exit2_level:.2f}, Exit4 option={trade.exit4_option_target:.2f}",
        )
        if not self.test_mode:
            self.__check_exit_hits(state, now, future_ltp=future_ltp)

    def __select_historical_option(self, entry_future_price, option_type, timestamp):
        if self.test_option_symbol:
            if not self.test_option_symbol.endswith(option_type):
                print(self.logic_name, f": Pinned test option does not match {option_type}; "
                      "dropping setup")
                return None, 0.0
            price = self.__historical_option_close(self.test_option_symbol, timestamp)
            return (self.test_option_symbol, price) if price is not None and price > 0 else (None, 0.0)

        trade_date = datetime.strptime(self.session_date_str, "%Y-%m-%d")
        expiries = generate_weekly_expiry_dates(trade_date, 1)
        valid_expiries = [
            expiry for expiry in expiries
            if datetime.strptime(expiry, "%d-%b-%Y") >= trade_date
        ]
        if not valid_expiries:
            valid_expiries = generate_weekly_expiry_dates(datetime(trade_date.year + 1, 1, 1), 1)
        if not valid_expiries:
            raise RuntimeError(f"No weekly NIFTY option expiry found for {self.session_date_str}")
        weekly_expiry = valid_expiries[0]
        is_month_expiry = weekly_expiry in generate_monthly_expiry_dates(trade_date, 1)
        atm_strike = round(float(entry_future_price) / self.cfg["option_strike_step"]) \
            * self.cfg["option_strike_step"]

        broker = self.trade_utility.get_broker_utility()
        get_contracts = getattr(broker, "get_option_contracts", None)
        contracts = []
        if callable(get_contracts):
            try:
                contracts = get_contracts(self.index_name, weekly_expiry, option_type) or []
            except Exception as exc:
                print(self.logic_name, ": Historical option contract lookup failed:", exc)
                traceback.print_exc()

        if contracts:
            candidates = sorted(
                contracts,
                key=lambda contract: abs(float(contract["strike_price"]) - atm_strike),
            )[:self.cfg["historical_option_candidate_count"]]
        else:
            get_option_name = getattr(broker, "get_option_name", None)
            if not callable(get_option_name):
                print(self.logic_name, ": Broker cannot construct historical option symbols")
                return None, 0.0
            candidates = [
                {
                    "symbol": get_option_name(
                        self.index_name,
                        weekly_expiry,
                        is_month_expiry,
                        str(atm_strike + offset * self.cfg["option_strike_step"]),
                        option_type,
                    ),
                    "strike_price": atm_strike + offset * self.cfg["option_strike_step"],
                }
                for offset in range(-20, 21)
            ]

        best_symbol, best_price = None, float("inf")
        for contract in candidates:
            symbol = str(contract["symbol"]).split(":")[-1]
            price = self.__historical_option_close(symbol, timestamp)
            if price is None:
                continue
            if self.cfg["option_premium_band_low"] <= price <= self.cfg["option_premium_band_high"] \
                    and price < best_price:
                best_symbol, best_price = symbol, price
        if best_symbol is None:
            print(self.logic_name, f": No historical {option_type} premium in "
                  f"{self.cfg['option_premium_band_low']}-{self.cfg['option_premium_band_high']} "
                  f"for {weekly_expiry}")
            return None, 0.0
        return best_symbol, best_price

    def __historical_option_close(self, option_symbol, timestamp):
        if option_symbol not in self.test_option_candles:
            broker = self.trade_utility.get_broker_utility()
            option_market_type = getattr(
                broker, "OPTION_MARKET_TYPE", self.DEFAULT_OPTION_MARKET_TYPE)
            try:
                time.sleep(self.cfg["historical_option_lookup_delay_seconds"])
                candles = broker.fetchOHLC(
                    option_symbol,
                    f"{self.session_date_str} {self.cfg['day_start_time']}",
                    f"{self.session_date_str} {self.cfg['end_time']}",
                    interval="1minute",
                    all_data=True,
                    market_type=option_market_type,
                )
            except Exception as exc:
                print(self.logic_name, f": Historical data unavailable for {option_symbol}: {exc}")
                candles = None
            if candles is not None and not candles.empty and DATE_TIME in candles.columns:
                candles = candles.copy()
                candle_times = pd.to_datetime(candles[DATE_TIME])
                if candle_times.dt.tz is not None:
                    candles[DATE_TIME] = candle_times.dt.tz_localize(None)
            self.test_option_candles[option_symbol] = candles

        candles = self.test_option_candles[option_symbol]
        if candles is None or candles.empty:
            return None
        eligible = candles.loc[candles[DATE_TIME].astype(str).map(
            lambda stamp: self.__candle_close_datetime(
                {DATE_TIME: stamp}, 1) <= timestamp
        )]
        if eligible.empty:
            return None
        return float(eligible.iloc[-1][CLOSE_PRICE])

    def __check_exit_hits(self, state, now, future_ltp=None):
        trade = state.current_trade
        if state.close_reason:
            self.__finalize_trade(state)
            return

        if future_ltp is None:
            future_ltp = self.__ltp(self.future_symbol)
        if future_ltp is None:
            return
        option_ltp = self.__ltp(state.option_symbol)
        now_str = now.strftime("%Y-%m-%d %H:%M:%S")
        self.__update_mae_mfe_point(trade, future_ltp, now_str)

        if now.strftime("%H:%M:%S") >= self.cfg["force_exit_time"]:
            trade.exit5_eod = ExitSnapshot(
                future_price=future_ltp,
                option_price=option_ltp if option_ltp is not None else trade.entry_option_price,
                timestamp=now_str,
                is_hit=True,
            )
            state.close_reason = "EOD"
            self.__finalize_trade(state)
            return

        self.__mark_future_target(
            trade.sl_hit, trade.stop_loss, future_ltp, option_ltp, now_str,
            state.direction, is_stop=True,
        )
        self.__mark_future_target(
            trade.exit1_hit, trade.exit1_level, future_ltp, option_ltp, now_str,
            state.direction,
        )
        self.__mark_future_target(
            trade.exit2_hit, trade.exit2_level, future_ltp, option_ltp, now_str,
            state.direction,
        )

        bollinger_level = self.__bollinger_exit_level(state.direction)
        if bollinger_level is not None:
            trade.exit3_level = bollinger_level
            self.__mark_future_target(
                trade.exit3_hit, bollinger_level, future_ltp, option_ltp, now_str,
                state.direction,
            )
        if option_ltp is not None and not trade.exit4_hit.is_hit \
                and option_ltp >= trade.exit4_option_target:
            trade.exit4_hit = ExitSnapshot(
                future_price=future_ltp,
                option_price=option_ltp,
                timestamp=now_str,
                is_hit=True,
            )

        if trade.sl_hit.is_hit:
            state.close_reason = "SL"
        else:
            target_exit = self.cfg["target_exit"]
            if target_exit is not None and getattr(trade, f"{target_exit}_hit").is_hit:
                state.close_reason = target_exit.upper()
        if state.close_reason:
            self.__finalize_trade(state)

    @staticmethod
    def __mark_future_target(hit, level, future_ltp, option_ltp, timestamp, direction, is_stop=False):
        if hit.is_hit or level <= 0:
            return
        if is_stop:
            reached = future_ltp <= level if direction == "BUY" else future_ltp >= level
        else:
            reached = future_ltp >= level if direction == "BUY" else future_ltp <= level
        if reached:
            hit.future_price = future_ltp
            hit.option_price = option_ltp or 0.0
            hit.timestamp = timestamp
            hit.is_hit = True

    def __bollinger_exit_level(self, direction):
        if self.last_candle_data is None or len(self.last_candle_data) < self.cfg["bollinger_period"]:
            return None
        upper, _, lower = compute_bollinger_bands(
            self.last_candle_data,
            period=self.cfg["bollinger_period"],
            std_dev=self.cfg["bollinger_std_dev"],
        )
        level = upper.iloc[-1] if direction == "BUY" else lower.iloc[-1]
        if pd.isna(level):
            return None
        return float(level)

    def __ltp(self, symbol):
        if not symbol:
            return None
        quote = self.quotes_utility.get_quote_data().get(symbol)
        if quote is None or quote.ltp is None:
            return None
        price = float(quote.ltp)
        return price if price > 0 else None

    @staticmethod
    def __to_snapshot(row):
        if row is None:
            return CandleSnapshot()
        return CandleSnapshot(
            timestamp=str(row.get(DATE_TIME, "")),
            open=TwoReverseCandleEngine.__optional_snapshot_price(row, OPEN_PRICE),
            high=TwoReverseCandleEngine.__optional_snapshot_price(row, HIGH_PRICE),
            low=TwoReverseCandleEngine.__optional_snapshot_price(row, LOW_PRICE),
            close=TwoReverseCandleEngine.__optional_snapshot_price(row, CLOSE_PRICE),
            vwap=TwoReverseCandleEngine.__optional_snapshot_price(row, VWAP),
        )

    @staticmethod
    def __optional_snapshot_price(row, column):
        value = row.get(column)
        if value is None or pd.isna(value):
            return None
        return float(value)

    @staticmethod
    def __update_mae_mfe_point(trade, future_price, timestamp):
        excursion = future_price - trade.entry_future_price if trade.trade_type == "BUY" \
            else trade.entry_future_price - future_price
        if excursion < trade.mae:
            trade.mae, trade.mae_time = excursion, timestamp
        if excursion > trade.mfe:
            trade.mfe, trade.mfe_time = excursion, timestamp

    @staticmethod
    def __update_mae_mfe_range(trade, high, low, timestamp):
        worst = low - trade.entry_future_price if trade.trade_type == "BUY" \
            else trade.entry_future_price - high
        best = high - trade.entry_future_price if trade.trade_type == "BUY" \
            else trade.entry_future_price - low
        if worst < trade.mae:
            trade.mae, trade.mae_time = worst, timestamp
        if best > trade.mfe:
            trade.mfe, trade.mfe_time = best, timestamp

    def __finalize_trade(self, state):
        trade = state.current_trade
        trade.close_reason = state.close_reason
        defer_until_eod = state.close_reason.startswith("EXIT") and not trade.sl_hit.is_hit
        if defer_until_eod:
            self.pending_eod_trades.append(trade)
        elif self.obj_paper_trade_writer is not None:
            if not self.obj_paper_trade_writer.write_trade(trade, self.candle_interval_minutes):
                print(self.logic_name, ": Trade logging failed; keeping trade pending for retry")
                return

        self.completed_trades.append(trade)
        print(self.logic_name, f": ({state.direction}) trade closed ({state.close_reason})")
        self.__reset_direction(state)

    def __reset_direction(self, state):
        state.state = STATE_SEEK_PATTERN
        state.setup = None
        state.current_trade = None
        state.option_symbol = ""
        state.close_reason = ""

    def __mark_pending_eod_trades(self, future_price, timestamp, option_price_for_trade):
        remaining = []
        for trade in self.pending_eod_trades:
            if not trade.exit5_eod.is_hit:
                option_price = option_price_for_trade(trade)
                trade.exit5_eod = ExitSnapshot(
                    future_price=future_price,
                    option_price=option_price if option_price is not None else trade.entry_option_price,
                    timestamp=timestamp,
                    is_hit=True,
                )
            if self.obj_paper_trade_writer is not None and not self.obj_paper_trade_writer.write_trade(
                    trade, self.candle_interval_minutes):
                print(self.logic_name, ": Trade logging failed; keeping EOD row pending for retry")
                remaining.append(trade)
        self.pending_eod_trades = remaining

    def force_close_open_trade(self):
        if self.test_mode:
            candles = self.test_day_candles.get(1)
            if candles is None or candles.empty:
                return
            last_bar = candles.iloc[-1]
            close_time = self.__candle_close_datetime(last_bar, 1)
            self.__mark_pending_eod_trades(
                float(last_bar[CLOSE_PRICE]),
                str(last_bar[DATE_TIME]),
                lambda trade: self.__historical_option_close(trade.option_name, close_time),
            )
            for state in self.directions.values():
                if state.state != STATE_IN_TRADE:
                    continue
                trade = state.current_trade
                self.__update_mae_mfe_range(
                    trade, float(last_bar[HIGH_PRICE]), float(last_bar[LOW_PRICE]),
                    str(last_bar[DATE_TIME]))
                option_price = self.__historical_option_close(state.option_symbol, close_time)
                trade.exit5_eod = ExitSnapshot(
                    future_price=float(last_bar[CLOSE_PRICE]),
                    option_price=option_price if option_price is not None else trade.entry_option_price,
                    timestamp=str(last_bar[DATE_TIME]),
                    is_hit=True,
                )
                state.close_reason = "EOD"
                self.__finalize_trade(state)
            return

        now = datetime.now(IST)
        now_str = now.strftime("%Y-%m-%d %H:%M:%S")
        future_ltp = self.__ltp(self.future_symbol)
        if future_ltp is not None:
            self.__mark_pending_eod_trades(
                future_ltp,
                now_str,
                lambda trade: self.__ltp(trade.option_name),
            )
        for state in self.directions.values():
            if state.state != STATE_IN_TRADE:
                continue
            if state.close_reason:
                self.__finalize_trade(state)
                continue
            trade = state.current_trade
            future_ltp = self.__ltp(self.future_symbol) or trade.entry_future_price
            option_ltp = self.__ltp(state.option_symbol)
            self.__update_mae_mfe_point(trade, future_ltp, now_str)
            trade.exit5_eod = ExitSnapshot(
                future_price=future_ltp,
                option_price=option_ltp if option_ltp is not None else trade.entry_option_price,
                timestamp=now_str,
                is_hit=True,
            )
            state.close_reason = "EOD"
            self.__finalize_trade(state)
