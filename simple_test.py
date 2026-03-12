from market_data import MarketDataModule
md = MarketDataModule()
if md.connect():
    print("Connected")
    df = md.get_historical_data('AAPL')
    print(df.head())
    md.disconnect()
else:
    print("Connection failed")