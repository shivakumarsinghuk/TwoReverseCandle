# TwoReverseCandle

Live paper-trading strategy for NIFTY monthly futures. It detects two consecutive candles of the
specified color on the configured candle interval, requires both candles to remain wholly on the
correct side of their session VWAP, and enters when price reaches the pattern boundary.

- **BUY:** two red candles with both lows above VWAP; enter at the higher high, stop at the lower
  low, and select a CE.
- **SELL:** two green candles with both highs below VWAP; enter at the lower low, stop at the higher
  high, and select a PE.
- Live entries check current quotes and completed one-minute futures candles while a setup is
  pending, so a brief trigger touch between quote updates is still detected.
- Pattern length is the highest high minus the lowest low across both candles. Exit-1 is one pattern
  length from entry; Exit-2 is two pattern lengths from entry.
- Exit-3 follows the upper Bollinger band for BUY and lower band for SELL.
- Exit-4 is the option entry premium plus 20 points.
- All four targets are recorded independently. Stop loss always closes the paper trade; the
  configured `target_exit` (default `exit1`) also closes it. `null` disables target-based closing.
- Trades closed by a target are logged at force-exit time with an Exit-5 EOD mark from that time;
  stop-loss exits are logged immediately and do not receive an EOD mark.
- The engine prefers the current calendar month's NIFTY monthly future while that contract has not
  expired, then uses the next unexpired monthly contract.
- Real order placement is not implemented. Google Sheets logging is optional with
  `--log-to-gsheet true`; it writes to the `PaperTradeData` tab in the `TwoReverseCandle` spreadsheet.
- Sheet rows follow columns A–AV: the two setup candles map to Piercing/Reclaim, the entry-trigger
  candle maps to Confirm, MAE/MFE are measured in future points, and Interval/Best Case Exit occupy
  the last two columns. The sheet's Exit-3 is the option-premium target and Exit-4 is the Bollinger
  target. Replay and live one-minute candle confirmations record the full trigger candle. A live
  quote-triggered entry records its timestamp and trigger price, leaving unavailable candle fields
  blank.

Run from the repository root:

```text
python executor.py --login-yaml <broker-login.yml> --logic two_reverse_candle --interval 10
```

`--interval` is optional and accepts a positive number of minutes. If omitted, the engine uses
`candle_interval` from `Config/strategy_config.json`.

Replay a historical date without placing orders:

```text
python executor.py --login-yaml <broker-login.yml> --logic two_reverse_candle \
  --interval 10 --test_mode true --date YYYY-MM-DD
```

Test mode replays the selected date's NIFTY future and one-minute candles on a simulated clock.
Historical option premiums are used to select and track CE/PE contracts; pass
`--test-option-symbol <contract>` to pin a specific contract. Test mode is paper-only.

Settings are in `Config/strategy_config.json`.
