from unittest.mock import Mock, patch

from BusinessLogic.TwoReverseCandle.DataTypes.paper_trade_data import (
    CandleSnapshot,
    ExitSnapshot,
    TwoReverseCandleTrade,
)
from BusinessLogic.TwoReverseCandle.UserInterface.gsheet.paper_trade import UserInterfacePaperTrade


SPREADSHEET_ID = "1jtNjMqZ1EFjG4ykA_cMhd8cEX8fmpONpyUwp7U3rt7A"


def test_paper_trade_writer_opens_spreadsheet_by_id():
    worksheet = Mock()
    utility = Mock()
    utility.get_work_sheet.return_value = worksheet

    with patch(
        "BusinessLogic.TwoReverseCandle.UserInterface.gsheet.paper_trade.gsheet_utility",
        return_value=utility,
    ) as gsheet_utility:
        writer = UserInterfacePaperTrade("service-account.json")

    gsheet_utility.assert_called_once_with(
        account_file="service-account.json",
        spread_sheet_name="TwoReverseCandle",
        spread_sheet_id=SPREADSHEET_ID,
    )
    assert writer.gworksheet_paper_trade is worksheet


def test_trade_row_matches_a_to_av_column_order():
    trade = TwoReverseCandleTrade(
        date="2026-12-14",
        future="NIFTY26DECFUT",
        option_name="NIFTY-CE",
        trade_type="BUY",
        first_candle=CandleSnapshot("09:30:00", 101, 105, 100, 102, 99),
        second_candle=CandleSnapshot("09:35:00", 102, 106, 101, 103, 100),
        confirm_candle=CandleSnapshot("09:40:00", 103, 108, 102, 107, 101),
        entry_future_price=106,
        entry_option_price=100,
        entry_timestamp="2026-12-14 09:40:00",
        sl_hit=ExitSnapshot(100, 90, "09:45:00", True),
        exit1_hit=ExitSnapshot(110, 110, "09:46:00", True),
        exit2_hit=ExitSnapshot(120, 115, "09:47:00", True),
        exit3_hit=ExitSnapshot(130, 120, "09:48:00", True),
        exit4_hit=ExitSnapshot(125, 140, "09:49:00", True),
        exit5_eod=ExitSnapshot(126, 130, "15:00:00", True),
        mae=-6,
        mae_time="09:45:00",
        mfe=24,
        mfe_time="09:48:00",
    )

    row = trade.to_sheet_row(10)

    assert len(row) == 48
    assert row[:4] == ["2026-12-14", "NIFTY26DECFUT", "NIFTY-CE", "BUY"]
    assert row[4:10] == ["09:30:00", 101, 105, 100, 102, 99]
    assert row[10:16] == ["09:35:00", 102, 106, 101, 103, 100]
    assert row[16:22] == ["09:40:00", 103, 108, 102, 107, 101]
    assert row[22:25] == [106, 100, "2026-12-14 09:40:00"]
    assert row[25:28] == [100, 90, "09:45:00"]
    assert row[28:31] == [110, 110, "09:46:00"]
    assert row[31:34] == [120, 115, "09:47:00"]
    assert row[34:37] == [125, 140, "09:49:00"]
    assert row[37:40] == [130, 120, "09:48:00"]
    assert row[40:42] == [126, 130]
    assert row[42:46] == [-6, "09:45:00", 24, "09:48:00"]
    assert row[46:] == [10, "Exit-3"]
