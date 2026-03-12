import pandas as pd
from charting import ChartGenerator
from market_data import MarketDataModule

md = MarketDataModule()
md.connect()
df = md.get_historical_data('AAPL', duration='3 M', bar_size='1 day')
md.disconnect()

if df is not None:
    cg = ChartGenerator()
    cg.plot_stock(df, 'AAPL', patterns=['test'])