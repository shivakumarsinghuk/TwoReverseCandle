"""Option-chain selection for the two-reverse-candle strategy."""
import pandas as pd


def select_cheapest_in_band(chain_df, option_type, band_low, band_high):
    """Return the cheapest matching option in the configured premium band."""
    required = {"symbol", "option_type", "ltp"}
    if chain_df is None or chain_df.empty or not required.issubset(chain_df.columns):
        return None, 0.0

    candidates = chain_df.copy()
    candidates["ltp"] = pd.to_numeric(candidates["ltp"], errors="coerce")
    candidates = candidates.dropna(subset=["symbol", "ltp"])
    candidates = candidates.loc[
        (candidates["option_type"] == option_type)
        & (candidates["ltp"] >= band_low)
        & (candidates["ltp"] <= band_high)
    ]
    if candidates.empty:
        return None, 0.0

    contract = candidates.loc[candidates["ltp"].idxmin()]
    return str(contract["symbol"]), float(contract["ltp"])
