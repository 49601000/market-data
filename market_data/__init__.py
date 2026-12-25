"""Public API for daily market data. Importing this module does not fetch prices."""

from .core import (
    MarketDataError, clear_cache, get_dividends, get_history, get_price,
    normalize_symbol, snapshot,
)

__all__ = [
    "MarketDataError", "clear_cache", "get_dividends", "get_history", "get_price",
    "normalize_symbol", "snapshot",
]
