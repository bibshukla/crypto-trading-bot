"""
Technical indicators computed from raw OHLCV candle data.
All functions accept a list of candle dicts (Coinbase format) and return
a pandas Series or scalar.
"""

import pandas as pd
import numpy as np
from typing import Optional


def candles_to_df(candles: list[dict]) -> pd.DataFrame:
    """Convert Coinbase candle list to a sorted OHLCV DataFrame."""
    df = pd.DataFrame(candles, columns=["start", "low", "high", "open", "close", "volume"])
    df = df.astype({"start": int, "low": float, "high": float,
                    "open": float, "close": float, "volume": float})
    df = df.sort_values("start").reset_index(drop=True)
    df["timestamp"] = pd.to_datetime(df["start"], unit="s", utc=True)
    return df


def ema(series: pd.Series, period: int) -> pd.Series:
    return series.ewm(span=period, adjust=False).mean()


def rsi(series: pd.Series, period: int = 14) -> pd.Series:
    delta = series.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.ewm(com=period - 1, min_periods=period).mean()
    avg_loss = loss.ewm(com=period - 1, min_periods=period).mean()
    rs = avg_gain / avg_loss.replace(0, np.nan)
    return 100 - (100 / (1 + rs))


def macd(
    series: pd.Series,
    fast: int = 12,
    slow: int = 26,
    signal: int = 9,
) -> tuple[pd.Series, pd.Series, pd.Series]:
    """Returns (macd_line, signal_line, histogram)."""
    fast_ema = ema(series, fast)
    slow_ema = ema(series, slow)
    macd_line = fast_ema - slow_ema
    signal_line = ema(macd_line, signal)
    histogram = macd_line - signal_line
    return macd_line, signal_line, histogram


def bollinger_bands(
    series: pd.Series,
    period: int = 20,
    std_dev: float = 2.0,
) -> tuple[pd.Series, pd.Series, pd.Series]:
    """Returns (upper, middle, lower)."""
    middle = series.rolling(period).mean()
    std = series.rolling(period).std()
    upper = middle + std_dev * std
    lower = middle - std_dev * std
    return upper, middle, lower


def atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    """Average True Range."""
    hl = df["high"] - df["low"]
    hc = (df["high"] - df["close"].shift()).abs()
    lc = (df["low"] - df["close"].shift()).abs()
    tr = pd.concat([hl, hc, lc], axis=1).max(axis=1)
    return tr.ewm(com=period - 1, min_periods=period).mean()


def dmi(df: pd.DataFrame, period: int = 14) -> tuple[pd.Series, pd.Series, pd.Series]:
    """Directional Movement Index. Returns (di_plus, di_minus, adx)."""
    high, low, close = df["high"], df["low"], df["close"]
    tr = pd.concat([
        high - low,
        (high - close.shift()).abs(),
        (low - close.shift()).abs(),
    ], axis=1).max(axis=1)

    up_move = high.diff()
    down_move = -low.diff()
    dm_plus = pd.Series(
        np.where((up_move > down_move) & (up_move > 0), up_move, 0.0), index=df.index
    )
    dm_minus = pd.Series(
        np.where((down_move > up_move) & (down_move > 0), down_move, 0.0), index=df.index
    )

    tr_smooth = tr.ewm(com=period - 1, min_periods=period).mean()
    dmp_smooth = dm_plus.ewm(com=period - 1, min_periods=period).mean()
    dmm_smooth = dm_minus.ewm(com=period - 1, min_periods=period).mean()

    di_plus = 100 * dmp_smooth / tr_smooth.replace(0, np.nan)
    di_minus = 100 * dmm_smooth / tr_smooth.replace(0, np.nan)
    dx = 100 * (di_plus - di_minus).abs() / (di_plus + di_minus).replace(0, np.nan)
    adx_val = dx.ewm(com=period - 1, min_periods=period).mean()
    return di_plus, di_minus, adx_val


def volume_ratio(series: pd.Series, period: int = 20) -> pd.Series:
    """Current volume divided by its rolling mean — >1 means above-average activity."""
    ma = series.rolling(period, min_periods=1).mean()
    return series / ma.replace(0, np.nan)


def compute_all(df: pd.DataFrame, cfg) -> pd.DataFrame:
    """Attach all indicator columns to the DataFrame in place."""
    close = df["close"]

    df["ema_fast"] = ema(close, cfg.EMA_FAST)
    df["ema_slow"] = ema(close, cfg.EMA_SLOW)
    df["rsi"] = rsi(close, cfg.RSI_PERIOD)
    df["macd"], df["macd_signal"], df["macd_hist"] = macd(
        close, cfg.MACD_FAST, cfg.MACD_SLOW, cfg.MACD_SIGNAL
    )
    df["atr"] = atr(df)
    df["bb_upper"], df["bb_mid"], df["bb_lower"] = bollinger_bands(close)
    df["vol_ratio"] = volume_ratio(df["volume"])
    df["di_plus"], df["di_minus"], df["adx"] = dmi(df, cfg.ADX_PERIOD)
    return df
