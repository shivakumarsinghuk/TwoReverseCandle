"""Paper-trade row model for TwoReverseCandle."""
from dataclasses import dataclass, field
from typing import Optional


@dataclass
class CandleSnapshot:
    timestamp: str = ""
    open: Optional[float] = None
    high: Optional[float] = None
    low: Optional[float] = None
    close: Optional[float] = None
    vwap: Optional[float] = None

    def to_row(self):
        return [
            self.timestamp,
            self.open if self.open is not None else "",
            self.high if self.high is not None else "",
            self.low if self.low is not None else "",
            self.close if self.close is not None else "",
            self.vwap if self.vwap is not None else "",
        ]


@dataclass
class ExitSnapshot:
    future_price: float = 0.0
    option_price: float = 0.0
    timestamp: str = ""
    is_hit: bool = False

    def to_row(self):
        return [self.future_price, self.option_price, self.timestamp]


@dataclass
class TwoReverseCandleTrade:
    date: str = ""
    future: str = ""
    option_name: str = ""
    trade_type: str = ""
    first_candle: CandleSnapshot = field(default_factory=CandleSnapshot)
    second_candle: CandleSnapshot = field(default_factory=CandleSnapshot)
    confirm_candle: CandleSnapshot = field(default_factory=CandleSnapshot)
    entry_future_price: float = 0.0
    entry_option_price: float = 0.0
    entry_timestamp: str = ""
    stop_loss: float = 0.0
    exit1_level: float = 0.0
    exit2_level: float = 0.0
    exit3_level: float = 0.0
    exit4_option_target: float = 0.0
    sl_hit: ExitSnapshot = field(default_factory=ExitSnapshot)
    exit1_hit: ExitSnapshot = field(default_factory=ExitSnapshot)
    exit2_hit: ExitSnapshot = field(default_factory=ExitSnapshot)
    exit3_hit: ExitSnapshot = field(default_factory=ExitSnapshot)
    exit4_hit: ExitSnapshot = field(default_factory=ExitSnapshot)
    exit5_eod: ExitSnapshot = field(default_factory=ExitSnapshot)
    mae: float = 0.0
    mae_time: str = ""
    mfe: float = 0.0
    mfe_time: str = ""
    close_reason: str = ""

    def best_case_exit(self):
        exits = (
            ("Exit-1", self.exit1_hit),
            ("Exit-2", self.exit2_hit),
            ("Exit-3", self.exit4_hit),
            ("Exit-4", self.exit3_hit),
        )
        hit_exits = [
            (label, hit.option_price - self.entry_option_price)
            for label, hit in exits
            if hit.is_hit
        ]
        return max(hit_exits, key=lambda outcome: outcome[1])[0] if hit_exits else "SL"

    def to_sheet_row(self, interval):
        row = [self.date, self.future, self.option_name, self.trade_type]
        row += self.first_candle.to_row()
        row += self.second_candle.to_row()
        row += self.confirm_candle.to_row()
        row += [
            self.entry_future_price,
            self.entry_option_price,
            self.entry_timestamp,
        ]
        row += self.sl_hit.to_row()
        row += self.exit1_hit.to_row()
        row += self.exit2_hit.to_row()
        row += self.exit4_hit.to_row()
        row += self.exit3_hit.to_row()
        row += [self.exit5_eod.future_price, self.exit5_eod.option_price]
        row += [self.mae, self.mae_time, self.mfe, self.mfe_time]
        row += [interval, self.best_case_exit()]
        return row
