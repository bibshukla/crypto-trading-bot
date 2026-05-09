import os
from dotenv import load_dotenv

load_dotenv()


class Config:
    # Coinbase API
    API_KEY_NAME: str = os.getenv("CB_API_KEY_NAME", "")
    PRIVATE_KEY: str = os.getenv("CB_PRIVATE_KEY", "").replace("\\n", "\n")

    # Trading mode
    TRADING_MODE: str = os.getenv("TRADING_MODE", "paper").lower()
    IS_PAPER: bool = TRADING_MODE == "paper"

    # Pairs
    TRADING_PAIRS: list[str] = [
        p.strip() for p in os.getenv("TRADING_PAIRS", "BIO-USDC,BTC-USDC").split(",")
    ]

    # Risk
    MAX_POSITION_PCT: float = float(os.getenv("MAX_POSITION_PCT", "0.4"))
    STOP_LOSS_PCT: float = float(os.getenv("STOP_LOSS_PCT", "0.01"))
    TAKE_PROFIT_PCT: float = float(os.getenv("TAKE_PROFIT_PCT", "0.05"))

    # Strategy
    STRATEGY: str = os.getenv("STRATEGY", "mean_reversion").lower()

    # Polling
    POLL_INTERVAL: int = int(os.getenv("POLL_INTERVAL", "30"))

    # Primary candle settings (signal generation)
    CANDLE_GRANULARITY: str = "FIFTEEN_MINUTE"
    CANDLE_LOOKBACK: int = 200   # 200 × 15 min = 50 hours of context

    # Secondary candle settings (5-min entry confirmation)
    SHORT_GRANULARITY: str = "FIVE_MINUTE"
    SHORT_LOOKBACK: int = 60   # 60 × 5 min = 5 hours of context

    # EMA crossover settings
    EMA_FAST: int = 9
    EMA_SLOW: int = 21
    EMA_SIGNAL: int = 9

    # RSI settings
    RSI_PERIOD: int = 14
    RSI_OVERSOLD: float = 30.0
    RSI_OVERBOUGHT: float = 70.0

    # MACD settings
    MACD_FAST: int = 12
    MACD_SLOW: int = 26
    MACD_SIGNAL: int = 9

    # Paper trading initial balance (USD)
    PAPER_INITIAL_USD: float = float(os.getenv("PAPER_INITIAL_USD", "10000.0"))

    # Coinbase REST base URL
    CB_API_URL: str = "https://api.coinbase.com"

    # ── Strategy improvements ──────────────────────────────────────

    # 1. Trend filter: only buy when daily close > N-period EMA
    TREND_EMA_PERIOD: int = 200

    # 2. Minimum 24h USD volume to include a pair in the watchlist
    MIN_VOLUME_24H: float = float(os.getenv("MIN_VOLUME_24H", "500000"))

    # 3. ATR-based stop-loss multiplier (stop = entry - N * ATR)
    ATR_STOP_MULTIPLIER: float = float(os.getenv("ATR_STOP_MULTIPLIER", "3.0"))

    # 3b. Hard cap: stop never more than this % below entry
    MAX_STOP_PCT: float = float(os.getenv("MAX_STOP_PCT", "0.05"))

    # 4. Trailing stop: trail = highest_price - N * locked_ATR (ATR frozen at entry)
    ATR_TRAIL_MULTIPLIER: float = float(os.getenv("ATR_TRAIL_MULTIPLIER", "2.5"))

    # 5. Minimum signal confidence required to open a position
    MIN_CONFIDENCE: float = float(os.getenv("MIN_CONFIDENCE", "0.45"))

    # ADX trend-strength filter
    ADX_PERIOD: int = int(os.getenv("ADX_PERIOD", "14"))
    ADX_MIN: float = float(os.getenv("ADX_MIN", "15.0"))

    # Minimum volume ratio required to open a position (last completed candle vs 20-bar MA)
    MIN_VOL_RATIO: float = float(os.getenv("MIN_VOL_RATIO", "1.5"))

    # 6. Hours a pair is frozen after a stop-loss exit
    COOLDOWN_HOURS: int = int(os.getenv("COOLDOWN_HOURS", "3"))

    # 7. UTC hour ranges where new entries are suppressed (start inclusive, end exclusive)
    BLACKOUT_UTC_HOURS: list[tuple[int, int]] = [(0, 2)]

    # 8. Maximum simultaneous open positions
    MAX_POSITIONS: int = int(os.getenv("MAX_POSITIONS", "6"))

    # 24-hour portfolio drawdown limit — no new positions if breached
    MAX_DAILY_LOSS_PCT: float = float(os.getenv("MAX_DAILY_LOSS_PCT", "0.02"))  # 2%

    def validate(self) -> None:
        if not self.IS_PAPER:
            if not self.API_KEY_NAME or not self.PRIVATE_KEY:
                raise ValueError(
                    "CB_API_KEY_NAME and CB_PRIVATE_KEY must be set for live trading. "
                    "Set TRADING_MODE=paper for a risk-free simulation."
                )
        if self.STRATEGY not in ("ema_crossover", "rsi", "combined", "mean_reversion"):
            raise ValueError(f"Unknown strategy: {self.STRATEGY}")


config = Config()
