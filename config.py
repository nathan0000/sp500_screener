# Configuration settings
IBKR_CONFIG = {
    'host': '127.0.0.1',
    'port': 4002,  # TWS Paper: 7497, Live: 7496, Gateway: 4002
    'client_id': 1
}

# S&P 500 symbols (you can expand this list)
SP500_SYMBOLS = [
    'AAPL', 'MSFT', 'AMZN', 'GOOGL', 'META', 'BRK B', 'JPM', 'JNJ', 'V', 'PG',
    'UNH', 'HD', 'DIS', 'MA', 'NVDA', 'PYPL', 'VZ', 'ADBE', 'CMCSA', 'NFLX',
    'KO', 'PEP', 'T', 'PFE', 'WMT', 'MRK', 'ABT', 'CSCO', 'XOM', 'INTC',
    'NKE', 'BAC', 'CRM', 'CVX', 'QCOM', 'TMO', 'MCD', 'NEE', 'WFC', 'DHR',
    'ACN', 'LIN', 'TXN', 'UPS', 'BMY', 'RTX', 'SCHW', 'LOW', 'UNP', 'HON'
]