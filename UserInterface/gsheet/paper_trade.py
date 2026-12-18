"""Optional Google Sheets writer for completed TwoReverseCandle paper trades."""
import traceback

from Utility.gsheet_utility import gsheet_utility


class UserInterfacePaperTrade:
    def __init__(self, key):
        self.googlesheet_utility = gsheet_utility(
            account_file=key,
            spread_sheet_name="TwoReverseCandle",
            spread_sheet_id="1jtNjMqZ1EFjG4ykA_cMhd8cEX8fmpONpyUwp7U3rt7A",
        )
        self.gworksheet_paper_trade = self.googlesheet_utility.get_work_sheet("PaperTradeData")

    def write_trade(self, trade, interval):
        try:
            values = trade.to_sheet_row(interval)
            dates = self.gworksheet_paper_trade.get_col(1, include_tailing_empty=False)
            next_row = max(len(dates) + 1, 3)
            self.gworksheet_paper_trade.update_values(
                crange=f"A{next_row}",
                values=[values],
                extend=True,
            )
            return True
        except Exception:
            print("Exception while writing TwoReverseCandle trade to PaperTradeData")
            traceback.print_exc()
            return False
