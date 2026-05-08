"""
Enhanced technical pattern detection for stock analysis
Includes candlestick patterns, support/resistance, indicators, etc.
"""

import pandas as pd
import numpy as np

# ---------------------------
# Candlestick Patterns
# ---------------------------

def detect_price_ma_reversal(df, ma_period=50, min_below_days=10, lookback=20):
    """
    Detect price vs moving average reversal:
    - Close > ma_period SMA
    - SMA is rising (today's SMA > yesterday's SMA)
    - Price was below SMA for at least min_below_days out of last 'lookback' days
    """
    if len(df) < ma_period + lookback:
        return False

    # Compute SMA
    df_ma = df.copy()
    df_ma['sma'] = df_ma['close'].rolling(window=ma_period).mean()

    # Current conditions
    today_close = df_ma['close'].iloc[-1]
    today_sma = df_ma['sma'].iloc[-1]
    yesterday_sma = df_ma['sma'].iloc[-2]

    if today_close <= today_sma or today_sma <= yesterday_sma:
        return False

    # Count days in recent lookback where close was below SMA
    recent = df_ma.iloc[-(lookback+1):-1]  # exclude today
    below_count = (recent['close'] < recent['sma']).sum()
    return below_count >= min_below_days

def detect_bullish_engulfing(df):
    """
    Bullish Engulfing:
    - Previous candle is red (close < open)
    - Current candle is green (close > open)
    - Current open < previous close
    - Current close > previous open
    """
    if len(df) < 2:
        return False
    prev = df.iloc[-2]
    curr = df.iloc[-1]
    prev_red = prev['close'] < prev['open']
    curr_green = curr['close'] > curr['open']
    if prev_red and curr_green:
        if curr['open'] < prev['close'] and curr['close'] > prev['open']:
            return True
    return False

def detect_bearish_engulfing(df):
    """
    Bearish Engulfing:
    - Previous candle is green (close > open)
    - Current candle is red (close < open)
    - Current open > previous close
    - Current close < previous open
    """
    if len(df) < 2:
        return False
    prev = df.iloc[-2]
    curr = df.iloc[-1]
    prev_green = prev['close'] > prev['open']
    curr_red = curr['close'] < curr['open']
    if prev_green and curr_red:
        if curr['open'] > prev['close'] and curr['close'] < prev['open']:
            return True
    return False

def detect_hammer(df, body_ratio=0.3, shadow_ratio=2.0):
    """
    Hammer (bullish reversal):
    - Small real body at the upper end of the trading range
    - Long lower shadow (at least 2x body)
    - Little or no upper shadow
    """
    if len(df) < 1:
        return False
    candle = df.iloc[-1]
    open_price = candle['open']
    close_price = candle['close']
    high = candle['high']
    low = candle['low']

    body = abs(close_price - open_price)
    lower_shadow = min(open_price, close_price) - low
    upper_shadow = high - max(open_price, close_price)

    if body == 0:
        return False

    # Hammer conditions
    if lower_shadow >= shadow_ratio * body:
        if upper_shadow <= body * body_ratio:  # little to no upper shadow
            # Body at upper end (close/open near high)
            if max(open_price, close_price) > high - body * 0.3:
                return True
    return False

def detect_shooting_star(df, body_ratio=0.3, shadow_ratio=2.0):
    """
    Shooting Star (bearish reversal):
    - Small real body at the lower end
    - Long upper shadow (at least 2x body)
    - Little or no lower shadow
    """
    if len(df) < 1:
        return False
    candle = df.iloc[-1]
    open_price = candle['open']
    close_price = candle['close']
    high = candle['high']
    low = candle['low']

    body = abs(close_price - open_price)
    upper_shadow = high - max(open_price, close_price)
    lower_shadow = min(open_price, close_price) - low

    if body == 0:
        return False

    if upper_shadow >= shadow_ratio * body:
        if lower_shadow <= body * body_ratio:
            if min(open_price, close_price) < low + body * 0.3:
                return True
    return False

def detect_doji(df, tolerance=0.05):
    """
    Doji: open and close are nearly equal (within tolerance * (high-low))
    """
    if len(df) < 1:
        return False
    candle = df.iloc[-1]
    body = abs(candle['close'] - candle['open'])
    range_candle = candle['high'] - candle['low']
    if range_candle == 0:
        return False
    if body / range_candle < tolerance:
        return True
    return False

# ---------------------------
# Support & Resistance
# ---------------------------

def _cluster_levels(prices, tolerance=0.02):
    """
    Cluster price levels within a tolerance.
    Returns list of representative levels.
    """
    if len(prices) == 0:
        return []
    prices = np.sort(prices)
    clusters = []
    current_cluster = [prices[0]]
    for p in prices[1:]:
        if p / current_cluster[0] - 1 <= tolerance:
            current_cluster.append(p)
        else:
            clusters.append(np.mean(current_cluster))
            current_cluster = [p]
    clusters.append(np.mean(current_cluster))
    return clusters

def _find_swing_points(df, window=5):
    """
    Find swing highs and lows using a rolling window.
    Returns two lists: (swing_highs, swing_lows).
    """
    highs = df['high'].values
    lows = df['low'].values
    swing_highs = []
    swing_lows = []
    for i in range(window, len(df)-window):
        if highs[i] == max(highs[i-window:i+window+1]):
            swing_highs.append(highs[i])
        if lows[i] == min(lows[i-window:i+window+1]):
            swing_lows.append(lows[i])
    return swing_highs, swing_lows

def find_support_resistance(df, lookback=100, tolerance=0.02, min_touches=2):
    """
    Identify significant support and resistance levels from recent price action.
    Returns (support_levels, resistance_levels) as lists.
    """
    recent_df = df.iloc[-lookback:] if len(df) > lookback else df
    swing_highs, swing_lows = _find_swing_points(recent_df, window=5)

    # Cluster swings to find levels
    res_levels = _cluster_levels(swing_highs, tolerance)
    sup_levels = _cluster_levels(swing_lows, tolerance)

    # Optional: filter clusters with too few touches? Already clustered; each cluster may have multiple.
    # Could add a condition to keep only clusters with at least min_touches points
    # but we'll leave as is for now.

    return sup_levels, res_levels

def detect_support_level(df, lookback=50, touch_tolerance=0.02, min_touches=2):
    """
    Detect if current price is near a support level.
    Support is identified by price bouncing from a similar level multiple times.
    """
    if len(df) < lookback:
        return False

    recent = df.iloc[-lookback:-1]  # exclude current candle
    current_low = df['low'].iloc[-1]

    # Group lows into clusters (simple binning)
    bins = np.linspace(recent['low'].min(), recent['low'].max(), 10)
    low_hist, _ = np.histogram(recent['low'], bins=bins)
    support_bin_idx = np.argmax(low_hist)
    support_level = (bins[support_bin_idx] + bins[support_bin_idx+1]) / 2

    # Check if current low is near support
    if abs(current_low - support_level) / support_level < touch_tolerance:
        return True
    return False

def detect_resistance_level(df, lookback=50, touch_tolerance=0.02, min_touches=2):
    """
    Detect if current price is near a resistance level.
    """
    if len(df) < lookback:
        return False

    recent = df.iloc[-lookback:-1]
    current_high = df['high'].iloc[-1]

    bins = np.linspace(recent['high'].min(), recent['high'].max(), 10)
    high_hist, _ = np.histogram(recent['high'], bins=bins)
    resistance_bin_idx = np.argmax(high_hist)
    resistance_level = (bins[resistance_bin_idx] + bins[resistance_bin_idx+1]) / 2

    if abs(current_high - resistance_level) / resistance_level < touch_tolerance:
        return True
    return False

def find_support_resistance_with_strength(df, lookback=100, tolerance=0.02, min_touches=2):
    """
    Identify support and resistance levels with strength (number of touches).
    Returns (support_levels, resistance_levels) where each is a list of dicts:
        {'level': level_price, 'count': number_of_touches}
    """
    recent_df = df.iloc[-lookback:] if len(df) > lookback else df
    swing_highs, swing_lows = _find_swing_points(recent_df, window=5)

    # Helper to cluster and count
    def cluster_with_counts(points, tol):
        if len(points) == 0:
            return []
        points = np.sort(points)
        clusters = []
        counts = []
        current_cluster = [points[0]]
        for p in points[1:]:
            if p / current_cluster[0] - 1 <= tol:
                current_cluster.append(p)
            else:
                clusters.append(np.mean(current_cluster))
                counts.append(len(current_cluster))
                current_cluster = [p]
        clusters.append(np.mean(current_cluster))
        counts.append(len(current_cluster))
        return [{'level': c, 'count': cnt} for c, cnt in zip(clusters, counts)]

    sup_levels = cluster_with_counts(swing_lows, tolerance)
    res_levels = cluster_with_counts(swing_highs, tolerance)

    # Filter by minimum touches if desired
    if min_touches > 1:
        sup_levels = [s for s in sup_levels if s['count'] >= min_touches]
        res_levels = [r for r in res_levels if r['count'] >= min_touches]

    return sup_levels, res_levels

def detect_support_bounce(df, lookback=100, tolerance=0.02, min_touches=2, candle_bullish=True):
    """
    Detect a bounce off a support level:
    - Recent low is near a support level (within tolerance)
    - Price has moved up from that low (close > low, optionally a bullish engulfing or hammer)
    - If candle_bullish, also require a bullish reversal candlestick (optional)
    """
    sup_levels, _ = find_support_resistance(df, lookback, tolerance, min_touches)
    if not sup_levels:
        return False

    recent_low = df['low'].iloc[-1]
    # Check if recent low is near any support level
    near_support = any(abs(recent_low - level) / level < tolerance for level in sup_levels)
    if not near_support:
        return False

    # Price must close above the low (bounce) – maybe also above open
    current = df.iloc[-1]
    if current['close'] <= recent_low:
        return False

    # Optional bullish candle confirmation
    if candle_bullish:
        # Look for a bullish engulfing, hammer, or just a green candle with lower shadow
        if detect_bullish_engulfing(df) or detect_hammer(df):
            return True
        # Simple green candle with long lower shadow (wick > 2*body)
        body = abs(current['close'] - current['open'])
        lower_shadow = min(current['open'], current['close']) - current['low']
        if lower_shadow > body * 2 and current['close'] > current['open']:
            return True
    else:
        return True

    return False


def detect_resistance_rejection(df, lookback=100, tolerance=0.02, min_touches=2, candle_bearish=True):
    """
    Detect a rejection off a resistance level:
    - Recent high is near a resistance level (within tolerance)
    - Price has moved down from that high (close < high, optionally a bearish engulfing or shooting star)
    - If candle_bearish, also require a bearish reversal candlestick (optional)
    """
    _, res_levels = find_support_resistance(df, lookback, tolerance, min_touches)
    if not res_levels:
        return False

    recent_high = df['high'].iloc[-1]
    near_resistance = any(abs(recent_high - level) / level < tolerance for level in res_levels)
    if not near_resistance:
        return False

    current = df.iloc[-1]
    if current['close'] >= recent_high:
        return False

    if candle_bearish:
        if detect_bearish_engulfing(df) or detect_shooting_star(df):
            return True
        # Simple red candle with long upper shadow
        body = abs(current['close'] - current['open'])
        upper_shadow = current['high'] - max(current['open'], current['close'])
        if upper_shadow > body * 2 and current['close'] < current['open']:
            return True
    else:
        return True

    return False

# ---------------------------
# Double Bottom / Top (simple)
# ---------------------------

def detect_double_bottom(df, lookback=50, min_distance=10, tolerance=0.03):
    """
    Simplified double bottom detection:
    - Two lows within tolerance in last 'lookback' days
    - Price has risen between them (i.e., a peak > both lows)
    """
    if len(df) < lookback:
        return False

    segment = df.iloc[-lookback:]
    lows = segment['low'].values
    low_indices = np.argsort(lows)[:2]  # two smallest lows
    low_values = lows[low_indices]
    low_positions = low_indices  # positions within segment

    # Check if lows are similar within tolerance
    if abs(low_values[0] - low_values[1]) / low_values[0] > tolerance:
        return False

    # Check distance between lows (should be at least min_distance)
    if abs(low_positions[0] - low_positions[1]) < min_distance:
        return False

    # Ensure there is a peak between them (the highest point between lows)
    start, end = sorted(low_positions)
    between_high = segment['high'].iloc[start:end+1].max()
    if between_high > max(low_values):
        return True
    return False

# ---------------------------
# Indicator-based patterns
# ---------------------------

def compute_rsi(df, period=14):
    """Compute RSI"""
    delta = df['close'].diff()
    gain = (delta.where(delta > 0, 0)).rolling(window=period).mean()
    loss = (-delta.where(delta < 0, 0)).rolling(window=period).mean()
    rs = gain / loss
    rsi = 100 - (100 / (1 + rs))
    return rsi

def detect_rsi_oversold(df, period=14, threshold=30):
    """RSI below threshold"""
    if len(df) < period + 1:
        return False
    rsi = compute_rsi(df, period)
    return rsi.iloc[-1] < threshold

def detect_rsi_overbought(df, period=14, threshold=70):
    """RSI above threshold"""
    if len(df) < period + 1:
        return False
    rsi = compute_rsi(df, period)
    return rsi.iloc[-1] > threshold

def compute_macd(df, fast=12, slow=26, signal=9):
    """Compute MACD and signal line"""
    ema_fast = df['close'].ewm(span=fast, adjust=False).mean()
    ema_slow = df['close'].ewm(span=slow, adjust=False).mean()
    macd = ema_fast - ema_slow
    signal_line = macd.ewm(span=signal, adjust=False).mean()
    histogram = macd - signal_line
    return macd, signal_line, histogram

def detect_macd_crossover(df, fast=12, slow=26, signal=9):
    """MACD line crosses above signal line (bullish)"""
    if len(df) < slow + signal + 1:
        return False
    macd, signal_line, _ = compute_macd(df, fast, slow, signal)
    if macd.iloc[-1] > signal_line.iloc[-1] and macd.iloc[-2] <= signal_line.iloc[-2]:
        return True
    return False

def detect_macd_crossunder(df, fast=12, slow=26, signal=9):
    """MACD line crosses below signal line (bearish)"""
    if len(df) < slow + signal + 1:
        return False
    macd, signal_line, _ = compute_macd(df, fast, slow, signal)
    if macd.iloc[-1] < signal_line.iloc[-1] and macd.iloc[-2] >= signal_line.iloc[-2]:
        return True
    return False

# ---------------------------
# Moving Average Crossovers
# ---------------------------

def detect_ma_crossover(df, short=20, long=50):
    """Short MA crosses above long MA"""
    if len(df) < long + 1:
        return False
    ma_short = df['close'].rolling(window=short).mean()
    ma_long = df['close'].rolling(window=long).mean()
    if ma_short.iloc[-1] > ma_long.iloc[-1] and ma_short.iloc[-2] <= ma_long.iloc[-2]:
        return True
    return False

def detect_ma_crossunder(df, short=20, long=50):
    """Short MA crosses below long MA"""
    if len(df) < long + 1:
        return False
    ma_short = df['close'].rolling(window=short).mean()
    ma_long = df['close'].rolling(window=long).mean()
    if ma_short.iloc[-1] < ma_long.iloc[-1] and ma_short.iloc[-2] >= ma_long.iloc[-2]:
        return True
    return False

def detect_golden_cross(df):
    return detect_ma_crossover(df, 50, 200)

def detect_death_cross(df):
    return detect_ma_crossunder(df, 50, 200)

# ---------------------------
# Volume Patterns
# ---------------------------

def detect_volume_spike(df, lookback=20, factor=2.0):
    """Volume > factor * average volume of last lookback days"""
    if len(df) < lookback + 1:
        return False
    avg_vol = df['volume'].iloc[-(lookback+1):-1].mean()
    return df['volume'].iloc[-1] > factor * avg_vol

# ---------------------------
# Breakout (enhanced)
# ---------------------------

def detect_breakout_advanced(df, lookback=20, volume_factor=1.5, use_close=True):
    """
    Enhanced breakout:
    - Price breaks above highest high (or close above highest close) of lookback period
    - Volume confirmation
    - Optional: also check that breakout bar's range is larger than average
    """
    if len(df) < lookback + 1:
        return False

    # Highest high or highest close?
    if use_close:
        prev_high = df['close'].iloc[-(lookback+1):-1].max()
        today_price = df['close'].iloc[-1]
    else:
        prev_high = df['high'].iloc[-(lookback+1):-1].max()
        today_price = df['high'].iloc[-1]

    # Volume
    avg_vol = df['volume'].iloc[-(lookback+1):-1].mean()
    today_vol = df['volume'].iloc[-1]

    # Range expansion
    avg_range = (df['high'] - df['low']).iloc[-(lookback+1):-1].mean()
    today_range = df['high'].iloc[-1] - df['low'].iloc[-1]

    if (today_price > prev_high and 
        today_vol > volume_factor * avg_vol and
        today_range > avg_range):
        return True
    return False