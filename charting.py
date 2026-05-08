"""
Chart generation for stock patterns with support/resistance lines.
Uses pattern detection functions from patterns.py.
"""

import os
import pandas as pd
import numpy as np
import matplotlib.pyplot as plt
import mplfinance as mpf
from datetime import datetime
from patterns import find_support_resistance, find_support_resistance_with_strength  # import from patterns

class ChartGenerator:
    def __init__(self, output_dir="charts"):
        self.output_dir = output_dir
        os.makedirs(output_dir, exist_ok=True)

    def plot_stock(self, df, symbol, patterns=None):
        """
        Plot candlestick chart with volume, moving averages, and support/resistance lines.
        df must have columns: open, high, low, close, volume
        patterns: list of strings indicating which patterns were triggered
        """
        # Ensure datetime index
        if not isinstance(df.index, pd.DatetimeIndex):
            df.index = pd.to_datetime(df.index)

        # Prepare data (ensure numeric, no NaNs)
        df_plot = df[['open', 'high', 'low', 'close', 'volume']].copy()
        for col in ['open', 'high', 'low', 'close', 'volume']:
            df_plot[col] = pd.to_numeric(df_plot[col], errors='coerce')
        df_plot.dropna(inplace=True)

        # Find support and resistance levels (using imported function)
        sup_levels, res_levels = find_support_resistance(df_plot, lookback=min(100, len(df_plot)))
        sup_levels_detail, res_levels_detail = find_support_resistance_with_strength(
            df_plot, lookback=min(100, len(df_plot))
        )

        # Additional plots (MAs, RSI)
        apds = []
        # After computing MAs, check if they have any valid data
        if len(df_plot) >= 20:
            df_plot['SMA20'] = df_plot['close'].rolling(20).mean()
            if df_plot['SMA20'].notna().any():
                apds.append(mpf.make_addplot(df_plot['SMA20'], color='blue', width=0.7))

        if len(df_plot) >= 50:
            df_plot['SMA50'] = df_plot['close'].rolling(50).mean()
            if df_plot['SMA50'].notna().any():
                apds.append(mpf.make_addplot(df_plot['SMA50'], color='orange', width=0.7))

        if len(df_plot) >= 200:
            df_plot['SMA200'] = df_plot['close'].rolling(200).mean()
            if df_plot['SMA200'].notna().any():
                apds.append(mpf.make_addplot(df_plot['SMA200'], color='red', width=0.7))

        if len(df_plot) >= 14:
            df_plot['RSI'] = self.compute_rsi(df_plot['close'])
            if df_plot['RSI'].notna().any():
                apds.append(mpf.make_addplot(df_plot['RSI'], panel=2, color='purple', ylabel='RSI'))

        # Title with patterns
        title = f"{symbol} - Patterns: {', '.join(patterns) if patterns else 'None'}"

        # Style
        mc = mpf.make_marketcolors(up='g', down='r', inherit=True)
        s = mpf.make_mpf_style(marketcolors=mc, gridstyle='--', y_on_right=False)

        # Prepare hlines for support/resistance
        hlines = []
        hlines_colors = []
        hlines_widths = []
        for sup in sup_levels_detail:
            hlines.append(sup['level'])
            hlines_colors.append('green')
            # width based on count: min 0.5, max 2.0
            width = min(2.0, max(0.5, 0.5 + (sup['count'] - 1) * 0.3))
            hlines_widths.append(width)
        for res in res_levels_detail:
            hlines.append(res['level'])
            hlines_colors.append('red')
            width = min(2.0, max(0.5, 0.5 + (res['count'] - 1) * 0.3))
            hlines_widths.append(width)


        # Plot
        fig, axes = mpf.plot(
            df_plot,
            type='candle',
            volume=True,
            addplot=apds,
            style=s,
            title=title,
            figsize=(12, 8),
            panel_ratios=(6, 2, 2),
            hlines=dict(hlines=hlines, colors=hlines_colors, linestyle='--', linewidths=hlines_widths),
            returnfig=True
        )

        ax = axes[0]  # main candlestick axis
        x_last = len(df_plot) - 1  # last bar index (0-based)

        for s in sup_levels_detail:
            level = s['level']
            ax.text(x_last + 0.5, level, f'{level:.2f}',
                    color='green', fontsize=8, verticalalignment='center',
                    bbox=dict(boxstyle='round,pad=0.2', facecolor='white', alpha=0.7, edgecolor='green'))

        for r in res_levels_detail:
            level = r['level']
            ax.text(x_last + 0.5, level, f'{level:.2f}',
                    color='red', fontsize=8, verticalalignment='center',
                    bbox=dict(boxstyle='round,pad=0.2', facecolor='white', alpha=0.7, edgecolor='red'))

        # Save
        filename = f"{symbol}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.png"
        filepath = os.path.join(self.output_dir, filename)
        fig.savefig(filepath, bbox_inches='tight')
        plt.close(fig)
        print(f"Chart saved: {filepath}")
        return filepath

    @staticmethod
    def compute_rsi(series, period=14):
        delta = series.diff()
        gain = delta.where(delta > 0, 0.0)
        loss = -delta.where(delta < 0, 0.0)
        avg_gain = gain.rolling(window=period).mean()
        avg_loss = loss.rolling(window=period).mean()
        rs = avg_gain / avg_loss
        rsi = 100 - (100 / (1 + rs))
        return rsi