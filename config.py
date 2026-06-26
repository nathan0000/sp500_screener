# config.py
import logging

# Configuration settings
IBKR_CONFIG = {
    'host': '192.168.1.116',
    'port': 4002,  # TWS Paper: 7497, Live: 7496, Gateway: 4002
    'client_id': 1
}
DEFAULT_INDEX = 'sp100'

logger = logging.getLogger(__name__)

def get_ibkr_symbols(index='sp100', fallback_to_static=False):
    """
    Retrieve index symbols (e.g., 'sp500', 'sp100') and convert to IBKR format.
    IBKR uses a space instead of a dot for class shares, e.g., 'BRK B' not 'BRK.B'.

    Args:
        index: 'sp500' or 'sp100'
        fallback_to_static: if True, return a static list when the library fails

    Returns:
        List of symbols suitable for IBKR.
    """
    try:
        from pytickersymbols import PyTickerSymbols
        stock_data = PyTickerSymbols()
        if index.lower() == 'sp500':
            tickers = stock_data.get_stocks_by_index('S&P 500')
        elif index.lower() == 'sp100':
            tickers = stock_data.get_stocks_by_index('S&P 100')
        else:
            raise ValueError(f"Unknown index: {index}")

        # Convert to IBKR format: replace '.' with space
#        print(list(tickers)[:5])  # Debug: show first 5 tickers before conversion
        ibkr_tickers = []
        print(f"Converting tickers to IBKR format...type of tickers: {type(tickers)}")  # Debug: show type of tickers
        for t in tickers:
            print(f"retrieving symbol")
            print(f"Original ticker: {t['symbol']}")  # Debug: show original ticker
            ibkr_tickers.append(t['symbol'].replace('.', ' '))  # Convert to string and replace '.' with ' '
#        ibkr_tickers = [t['symbol'] for t in tickers]
        print(list(ibkr_tickers)[:5])  # Debug: show first 5 tickers after conversion
        logger.info(f"Retrieved {len(ibkr_tickers)} symbols for {index} using pytickersymbols")

        return ibkr_tickers
    except ImportError:
        logger.warning("pytickersymbols not installed. Using static fallback list.")
    except Exception as e:
        logger.error(f"Error fetching symbols from pytickersymbols: {e}. Using static fallback.")

    if fallback_to_static:
        # Abbreviated S&P 500 list as fallback (already in IBKR format)
        static_sp500 = [
            'AAPL', 'MSFT', 'AMZN', 'GOOGL', 'META', 'BRK B', 'JPM', 'JNJ', 'V', 'PG',
            'UNH', 'HD', 'DIS', 'MA', 'NVDA', 'PYPL', 'VZ', 'ADBE', 'CMCSA', 'NFLX',
            'KO', 'PEP', 'T', 'PFE', 'WMT', 'MRK', 'ABT', 'CSCO', 'XOM', 'INTC',
            'NKE', 'BAC', 'CRM', 'CVX', 'QCOM', 'TMO', 'MCD', 'NEE', 'WFC', 'DHR',
            'ACN', 'LIN', 'TXN', 'UPS', 'BMY', 'RTX', 'SCHW', 'LOW', 'UNP', 'HON'
        ]
        logger.info(f"Using static fallback list with {len(static_sp500)} symbols.")
        return static_sp500
    else:
        return []

# For convenience, you can also define a constant for the default index
