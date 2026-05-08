"""
Trading strategies.

Signal:  1 = BUY, -1 = SELL, 0 = HOLD

Improvements applied:
  3. Volume confidence multiplier (already present)
  5. Confidence gate is enforced in bot.py
  9. Separate loser_strategy for mean-reversion pairs
"""

from dataclasses import dataclass
from enum import IntEnum

import pandas as pd

from config import config


class Signal(IntEnum):
    BUY = 1
    HOLD = 0
    SELL = -1


@dataclass
class TradeSignal:
    signal: Signal
    reason: str
    confidence: float  # 0.0 – 1.0


# ------------------------------------------------------------------
# Volume confidence multiplier
# ------------------------------------------------------------------

def volume_multiplier(df: pd.DataFrame) -> float:
    """
    Scale confidence by relative volume on the last COMPLETED candle (iloc[-2]).
    The current candle (iloc[-1]) is always incomplete in live trading — it has only
    a fraction of the hour's volume — so it would always read near 0x and kill
    confidence on every real signal. Use the previous closed bar instead.

    vol_ratio >= 2.0  → +40%   (strong conviction)
    vol_ratio >= 1.2  → +15%   (above average)
    vol_ratio >= 0.8  →   0%   (normal)
    vol_ratio <  0.8  → -30%   (light)
    vol_ratio <  0.4  → -55%   (very thin — likely noise)
    """
    try:
        # Use iloc[-2] (last completed candle); fall back to iloc[-1] if not enough rows
        row = df.iloc[-2] if len(df) >= 2 else df.iloc[-1]
        vr = float(row["vol_ratio"])
        if pd.isna(vr):
            return 1.0
    except Exception:
        return 1.0

    if vr >= 2.0:
        return 1.40
    if vr >= 1.2:
        return 1.15
    if vr >= 0.8:
        return 1.00
    if vr >= 0.4:
        return 0.70
    return 0.45


# ------------------------------------------------------------------
# EMA crossover
# ------------------------------------------------------------------

def ema_crossover(df: pd.DataFrame) -> TradeSignal:
    """Buy when fast EMA is above slow EMA (bullish alignment); sell when below."""
    if len(df) < 2:
        return TradeSignal(Signal.HOLD, "not enough data", 0.0)

    curr = df.iloc[-1]
    curr_diff = curr["ema_fast"] - curr["ema_slow"]
    vol_mult = volume_multiplier(df)

    if curr_diff > 0:
        return TradeSignal(Signal.BUY, "EMA aligned bullish", min(1.0, 0.7 * vol_mult))
    if curr_diff < 0:
        return TradeSignal(Signal.SELL, "EMA aligned bearish", min(1.0, 0.7 * vol_mult))
    return TradeSignal(Signal.HOLD, f"EMA diff={curr_diff:.4f}", 0.0)


# ------------------------------------------------------------------
# RSI
# ------------------------------------------------------------------

def rsi_strategy(df: pd.DataFrame) -> TradeSignal:
    """Buy on oversold bounce, sell on overbought drop."""
    if len(df) < 2:
        return TradeSignal(Signal.HOLD, "not enough data", 0.0)

    prev_rsi = df.iloc[-2]["rsi"]
    curr_rsi = df.iloc[-1]["rsi"]

    if pd.isna(curr_rsi):
        return TradeSignal(Signal.HOLD, "RSI not ready", 0.0)

    vol_mult = volume_multiplier(df)

    if prev_rsi < config.RSI_OVERSOLD and curr_rsi >= config.RSI_OVERSOLD:
        conf = min(1.0, (config.RSI_OVERSOLD - prev_rsi) / 10.0 * vol_mult)
        return TradeSignal(Signal.BUY, f"RSI oversold bounce ({curr_rsi:.1f})", conf)

    if prev_rsi > config.RSI_OVERBOUGHT and curr_rsi <= config.RSI_OVERBOUGHT:
        conf = min(1.0, (prev_rsi - config.RSI_OVERBOUGHT) / 10.0 * vol_mult)
        return TradeSignal(Signal.SELL, f"RSI overbought drop ({curr_rsi:.1f})", conf)

    return TradeSignal(Signal.HOLD, f"RSI={curr_rsi:.1f}", 0.0)


# ------------------------------------------------------------------
# MACD momentum filter
# ------------------------------------------------------------------

def macd_filter(df: pd.DataFrame) -> int:
    """Return +1 if MACD bullish, -1 if bearish, 0 if neutral."""
    if len(df) < 2 or pd.isna(df.iloc[-1]["macd_hist"]):
        return 0
    prev_hist = df.iloc[-2]["macd_hist"]
    curr_hist = df.iloc[-1]["macd_hist"]
    if curr_hist > 0 and curr_hist > prev_hist:
        return 1
    if curr_hist < 0 and curr_hist < prev_hist:
        return -1
    return 0


# ------------------------------------------------------------------
# Combined strategy — gainers watchlist (2-of-3 vote + volume)
# ------------------------------------------------------------------

def combined(df: pd.DataFrame) -> TradeSignal:
    ema_sig = ema_crossover(df)
    rsi_sig = rsi_strategy(df)
    macd_dir = macd_filter(df)
    vol_mult = volume_multiplier(df)

    votes_buy = sum([
        ema_sig.signal == Signal.BUY,
        rsi_sig.signal == Signal.BUY,
        macd_dir == 1,
    ])
    votes_sell = sum([
        ema_sig.signal == Signal.SELL,
        rsi_sig.signal == Signal.SELL,
        macd_dir == -1,
    ])

    vr = df.iloc[-2].get("vol_ratio", float("nan")) if len(df) >= 2 else df.iloc[-1].get("vol_ratio", float("nan"))
    vr_str = f"{vr:.2f}x" if vr == vr else "—"
    reasons = f"EMA:{ema_sig.signal.name}, RSI:{rsi_sig.signal.name}, MACD:{macd_dir:+d}, Vol:{vr_str}"

    if votes_buy >= 2:
        raw = (votes_buy / 3) * max(ema_sig.confidence, rsi_sig.confidence)
        return TradeSignal(Signal.BUY, f"Combined BUY ({reasons})", min(1.0, raw * vol_mult))
    if votes_sell >= 2:
        raw = (votes_sell / 3) * max(ema_sig.confidence, rsi_sig.confidence)
        return TradeSignal(Signal.SELL, f"Combined SELL ({reasons})", min(1.0, raw * vol_mult))

    return TradeSignal(Signal.HOLD, f"No consensus ({reasons})", 0.0)


# ------------------------------------------------------------------
# 9. Loser strategy — mean-reversion for oversold pairs
#    Requires deep oversold RSI + volume spike (capitulation signal)
#    Exits early on recovery to RSI > 55
# ------------------------------------------------------------------

def loser_strategy(df: pd.DataFrame) -> TradeSignal:
    if len(df) < 2:
        return TradeSignal(Signal.HOLD, "not enough data", 0.0)

    curr = df.iloc[-1]
    prev = df.iloc[-2]

    curr_rsi = curr["rsi"]
    if pd.isna(curr_rsi):
        return TradeSignal(Signal.HOLD, "RSI not ready", 0.0)

    try:
        ref = df.iloc[-2] if len(df) >= 2 else curr
        vr = float(ref["vol_ratio"])
        vr = 1.0 if pd.isna(vr) else vr
    except Exception:
        vr = 1.0

    vr_str = f"{vr:.2f}x"

    # Entry: deep oversold bounce with volume confirmation (capitulation bottom)
    if curr_rsi < 35 and curr_rsi > prev["rsi"] and vr >= 1.5:
        depth = (35 - curr_rsi) / 20.0   # deeper oversold → more confidence
        vol_boost = min(vr / 1.5, 2.0)
        conf = min(1.0, depth * vol_boost)
        return TradeSignal(
            Signal.BUY,
            f"Loser bounce: RSI={curr_rsi:.1f} vol={vr_str}",
            conf,
        )

    # Exit: RSI has recovered enough — take profits before it fades
    if curr_rsi > 55 and product_id_in_position(curr):
        return TradeSignal(Signal.SELL, f"Loser recovery sell: RSI={curr_rsi:.1f}", 0.65)

    # Also exit if RSI keeps falling (trade not working)
    if curr_rsi < 25 and curr_rsi < prev["rsi"]:
        return TradeSignal(Signal.SELL, f"Loser deepening: RSI={curr_rsi:.1f}", 0.55)

    return TradeSignal(Signal.HOLD, f"Loser: RSI={curr_rsi:.1f} vol={vr_str}", 0.0)


def product_id_in_position(row) -> bool:
    """Placeholder — bot.py checks open positions before calling strategy."""
    return True


# ------------------------------------------------------------------
# Mean reversion — buy oversold coins recovering
# ------------------------------------------------------------------

def mean_reversion(df: pd.DataFrame) -> TradeSignal:
    """
    Buy when a beaten-down coin shows signs of recovery:
    - RSI < 40 (oversold) AND rising from previous candle
    - MACD histogram improving (turning less negative or positive)
    Sell when RSI recovers to 55+ (target achieved) or deepens below 25 (stop).
    """
    if len(df) < 3:
        return TradeSignal(Signal.HOLD, "not enough data", 0.0)

    curr = df.iloc[-1]
    prev = df.iloc[-2]

    curr_rsi = float(curr["rsi"]) if not pd.isna(curr["rsi"]) else None
    prev_rsi = float(prev["rsi"]) if not pd.isna(prev["rsi"]) else None

    if curr_rsi is None:
        return TradeSignal(Signal.HOLD, "RSI not ready", 0.0)

    curr_macd = curr["macd_hist"] if not pd.isna(curr["macd_hist"]) else 0.0
    prev_macd = prev["macd_hist"] if not pd.isna(prev["macd_hist"]) else 0.0

    try:
        vr = float(df.iloc[-2]["vol_ratio"])
        vr = 1.0 if pd.isna(vr) else vr
    except Exception:
        vr = 1.0
    vr_str = f"{vr:.2f}x"

    rsi_oversold   = curr_rsi < 40
    rsi_recovering = prev_rsi is not None and curr_rsi > prev_rsi
    macd_improving = curr_macd > prev_macd

    # BUY: oversold + RSI turning up
    if rsi_oversold and rsi_recovering:
        depth     = max(0.0, (40 - curr_rsi) / 40.0)          # deeper = more confident
        vol_boost = min(vr / 1.5, 1.5)
        macd_bonus = 0.15 if macd_improving else 0.0
        conf = min(1.0, (0.45 + depth * 0.35 + macd_bonus) * vol_boost)
        macd_tag = "↑" if macd_improving else "—"
        return TradeSignal(
            Signal.BUY,
            f"MeanRev BUY: RSI={curr_rsi:.1f}↑  MACD:{macd_tag}  Vol:{vr_str}",
            conf,
        )

    # SELL: RSI recovered to neutral — take profit
    if curr_rsi > 55:
        return TradeSignal(Signal.SELL, f"MeanRev: RSI={curr_rsi:.1f} normalized", 0.75)

    # SELL: trade not working — RSI deepening
    if curr_rsi < 25 and rsi_recovering is False:
        return TradeSignal(Signal.SELL, f"MeanRev: RSI={curr_rsi:.1f} deepening", 0.65)

    return TradeSignal(Signal.HOLD, f"MeanRev: RSI={curr_rsi:.1f} vol={vr_str}", 0.0)


# ------------------------------------------------------------------
# Dispatch
# ------------------------------------------------------------------

STRATEGIES = {
    "ema_crossover": ema_crossover,
    "rsi": rsi_strategy,
    "combined": combined,
    "mean_reversion": mean_reversion,
}


def evaluate(df: pd.DataFrame, is_loser: bool = False) -> TradeSignal:
    """
    Route oversold/loser pairs to mean_reversion strategy;
    pinned pairs use the configured momentum strategy.
    """
    if is_loser:
        return mean_reversion(df)
    strategy_fn = STRATEGIES.get(config.STRATEGY, combined)
    return strategy_fn(df)
