"""
Main trading bot orchestrator.
Handles paper trading and live trading via the same interface.
"""

import time
import logging
from datetime import datetime, timezone, timedelta

from colorama import Fore, Style, init as colorama_init
from tabulate import tabulate

from config import config
from coinbase_client import CoinbaseClient
from indicators import candles_to_df, compute_all
from strategy import evaluate, Signal
from risk_manager import RiskManager
from events import bus

colorama_init(autoreset=True)
logger = logging.getLogger(__name__)


# ------------------------------------------------------------------
# Paper trading ledger
# ------------------------------------------------------------------

class PaperLedger:
    def __init__(self, initial_usd: float) -> None:
        self.usd = initial_usd
        self.holdings: dict[str, float] = {}  # product_id → base quantity

    def portfolio_usd(self, prices: dict[str, float]) -> float:
        crypto_value = sum(
            qty * prices.get(pid, 0)
            for pid, qty in self.holdings.items()
        )
        return self.usd + crypto_value

    def buy(self, product_id: str, usd_amount: float, price: float) -> float:
        usd_amount = min(usd_amount, self.usd)
        if usd_amount <= 0:
            return 0.0
        fee = 0.0
        qty = (usd_amount - fee) / price
        self.usd -= usd_amount
        self.holdings[product_id] = self.holdings.get(product_id, 0) + qty
        return qty

    def sell(self, product_id: str, qty: float, price: float) -> float:
        qty = min(qty, self.holdings.get(product_id, 0))
        if qty <= 0:
            return 0.0
        proceeds = qty * price
        fee = 0.0
        self.usd += proceeds - fee
        self.holdings[product_id] = self.holdings.get(product_id, 0) - qty
        return proceeds - fee


# ------------------------------------------------------------------
# Bot
# ------------------------------------------------------------------

ROTATION_INTERVAL = 300  # 5 minutes in seconds
PINNED_PAIRS = ["BTC-USDC", "ETH-USDC", "XRP-USDC", "SOL-USDC"]  # always on the watchlist


class TradingBot:
    def __init__(self) -> None:
        self.client = CoinbaseClient()
        self.risk = RiskManager()
        self.paper = PaperLedger(config.PAPER_INITIAL_USD) if config.IS_PAPER else None
        self._running = False
        self._last_rotation: float = 0.0

        # 9. Track which pairs came from the loser bucket
        self._loser_pairs: set[str] = set()

        # 1. Daily trend cache: product_id → (timestamp, is_bullish)
        self._trend_cache: dict[str, tuple[float, bool]] = {}

        # 15-min confirmation cache: product_id → (timestamp, df)
        self._short_cache: dict[str, tuple[float, "pd.DataFrame"]] = {}

        # Pairs blocked by Coinbase ("account is not available", geo-restricted, etc.)
        self._blocked_pairs: set[str] = set()

        # Restore positions (and paper balance) from previous session
        saved = self.risk.load()
        if self.paper and saved.get("paper_usd") is not None:
            self.paper.usd = saved["paper_usd"]
            self.paper.holdings = saved.get("paper_holdings", {})
            logger.info("Restored paper ledger: $%.2f cash + %d holdings",
                        self.paper.usd, len(self.paper.holdings))
        if self.risk.positions:
            # Ensure restored pairs stay on the watchlist
            for pid, pos in self.risk.positions.items():
                if pid not in config.TRADING_PAIRS:
                    config.TRADING_PAIRS.append(pid)
                # Re-emit BUY event so trade history shows in the dashboard
                bus.emit("trade",
                    side="BUY",
                    product_id=pid,
                    price=pos.entry_price,
                    qty=pos.quantity,
                    usd=pos.usd_value,
                    pnl=None,
                    reason="restored",
                    timestamp=pos.opened_at.isoformat(),
                    paper=config.IS_PAPER,
                )

    # ------------------------------------------------------------------
    # Pair rotation
    # ------------------------------------------------------------------

    def _rotate_pairs_if_due(self, prices: dict[str, float]) -> None:
        now = time.time()
        if now - self._last_rotation < ROTATION_INTERVAL:
            return

        print(f"\n{Fore.CYAN}{'─'*60}")
        print("  ⟳  5-min rotation: fetching top 75 oversold coins…")
        print(f"{'─'*60}{Style.RESET_ALL}")

        movers = _retry(lambda: self.client.get_watchlist(75, quote="USDC", mode="losers"), retries=3)
        if not movers:
            logger.warning("Could not fetch movers; keeping current pairs")
            return

        # All watchlist pairs use mean reversion (oversold recovery)
        self._loser_pairs = {m["product_id"] for m in movers}

        # Build: pinned pairs first, then movers (deduplicated, blocked pairs excluded)
        mover_ids = [m["product_id"] for m in movers]
        new_pairs = [p for p in PINNED_PAIRS if p not in self._blocked_pairs]
        for pid in mover_ids:
            if pid not in new_pairs and pid not in self._blocked_pairs:
                new_pairs.append(pid)

        # Retain any pair with an open position
        held = [pid for pid in self.risk.positions if pid not in new_pairs]
        if held:
            new_pairs = new_pairs + held
            print(f"  {Fore.YELLOW}Keeping {len(held)} held position(s): {', '.join(held)}{Style.RESET_ALL}")

        config.TRADING_PAIRS = new_pairs
        self._last_rotation = now
        bus.emit("rotation", movers=movers, next_rotation_ts=now + ROTATION_INTERVAL)

        print(f"  {Fore.CYAN}Watching {len(config.TRADING_PAIRS)} oversold pairs (mean reversion | RSI < 40 recovering | no volume filter){Style.RESET_ALL}")

    # ------------------------------------------------------------------
    # Data fetching
    # ------------------------------------------------------------------

    def _fetch_candles(self, product_id: str) -> "pd.DataFrame":
        granularity_seconds = {
            "ONE_MINUTE": 60,
            "FIVE_MINUTE": 300,
            "FIFTEEN_MINUTE": 900,
            "ONE_HOUR": 3600,
            "SIX_HOUR": 21600,
            "ONE_DAY": 86400,
        }
        step = granularity_seconds[config.CANDLE_GRANULARITY]
        end = int(time.time())
        start = end - step * config.CANDLE_LOOKBACK

        raw = self.client.get_candles(product_id, config.CANDLE_GRANULARITY, start, end)
        if not raw:
            raise RuntimeError(f"No candle data returned for {product_id}")
        df = candles_to_df(raw)
        return compute_all(df, config)

    def _fetch_15min_candles(self, product_id: str) -> "pd.DataFrame":
        """Fetch 15-min candles, cached for 5 minutes to avoid redundant API calls."""
        cached = self._short_cache.get(product_id)
        if cached and time.time() - cached[0] < 300:
            return cached[1]
        end = int(time.time())
        start = end - 900 * config.SHORT_LOOKBACK
        raw = self.client.get_candles(product_id, config.SHORT_GRANULARITY, start, end)
        if not raw:
            raise RuntimeError(f"No 15-min candle data for {product_id}")
        df = candles_to_df(raw)
        df = compute_all(df, config)
        self._short_cache[product_id] = (time.time(), df)
        return df

    def _15min_confirms(self, product_id: str, direction: int) -> bool:
        """
        Dual-timeframe entry confirmation.
        direction: +1 = BUY, -1 = SELL

        Returns True when the 15-min chart agrees with the 1-hour signal on
        at least one of: EMA alignment or MACD histogram sign.
        A failed fetch is treated as confirmation so a temporary API error
        never silently blocks a trade.
        """
        try:
            df = self._fetch_15min_candles(product_id)
        except Exception as exc:
            logger.warning("15-min fetch failed for %s (%s) — skipping confirmation", product_id, exc)
            return True

        last = df.iloc[-1]
        ema_ok = (last["ema_fast"] > last["ema_slow"]) if direction > 0 else (last["ema_fast"] < last["ema_slow"])
        macd_ok = (last["macd_hist"] > 0) if direction > 0 else (last["macd_hist"] < 0)
        confirmed = ema_ok or macd_ok

        label = "BUY" if direction > 0 else "SELL"
        status = f"{Fore.GREEN}confirmed{Style.RESET_ALL}" if confirmed else f"{Fore.RED}not aligned{Style.RESET_ALL}"
        ema_arrow = "↑" if last["ema_fast"] > last["ema_slow"] else "↓"
        macd_sign = "+" if last["macd_hist"] > 0 else "-"
        print(f"  {product_id} 15m {label} check: {status}  (EMA{ema_arrow} MACD{macd_sign})")
        return confirmed

    # 1. Daily trend filter (cached 4 h to avoid excess API calls)
    def _is_trend_bullish(self, product_id: str) -> bool:
        cached = self._trend_cache.get(product_id)
        if cached and time.time() - cached[0] < 4 * 3600:
            return cached[1]
        try:
            end = int(time.time())
            start = end - 210 * 86400
            raw = self.client.get_candles(product_id, "ONE_DAY", start, end)
            if len(raw) < 50:
                # Not enough history — don't filter out
                self._trend_cache[product_id] = (time.time(), True)
                return True
            df = candles_to_df(raw)
            daily_ema = df["close"].ewm(span=config.TREND_EMA_PERIOD, adjust=False).mean()
            bullish = bool(df["close"].iloc[-1] > daily_ema.iloc[-1])
            self._trend_cache[product_id] = (time.time(), bullish)
            logger.debug("%s daily trend: %s (close=%.6f ema=%.6f)",
                         product_id, "UP" if bullish else "DOWN",
                         df["close"].iloc[-1], daily_ema.iloc[-1])
            return bullish
        except Exception as exc:
            logger.warning("Trend check failed for %s: %s", product_id, exc)
            return True  # default allow on error

    # 7. Time-of-day blackout check
    def _is_blackout(self) -> bool:
        hour = datetime.now(timezone.utc).hour
        return any(start <= hour < end for start, end in config.BLACKOUT_UTC_HOURS)

    def _current_prices(self) -> dict[str, float]:
        prices = {}
        for pair in config.TRADING_PAIRS:
            try:
                prices[pair] = self.client.get_current_price(pair)
            except Exception as exc:
                logger.warning("Failed to fetch price for %s: %s", pair, exc)
        return prices

    # ------------------------------------------------------------------
    # Portfolio value
    # ------------------------------------------------------------------

    def _portfolio_usd(self, prices: dict[str, float]) -> float:
        if config.IS_PAPER:
            return self.paper.portfolio_usd(prices)
        try:
            balances = self.client.get_portfolio_value()
            print(f"  [PORTFOLIO DEBUG] balances={balances}")
            total = balances.get("USDC", 0.0) + balances.get("USD", 0.0)
            # Value ALL token holdings — both pinned pairs and watchlist rotation picks
            # Build a base→pair lookup from every pair we currently have prices for
            price_by_base = {p.split("-")[0]: v for p, v in prices.items()}
            # Also include TRADING_PAIRS in case they're not in current prices dict
            for pair in config.TRADING_PAIRS:
                base = pair.split("-")[0]
                if base not in price_by_base and pair in prices:
                    price_by_base[base] = prices[pair]
            for base, qty in balances.items():
                if base in ("USDC", "USD"):
                    continue  # already counted above
                px = price_by_base.get(base, 0.0)
                if px > 0 and qty > 0:
                    total += qty * px
            return total
        except Exception as exc:
            logger.error("Could not fetch live portfolio: %s", exc)
            print(f"  [PORTFOLIO ERROR] {exc}")
            return 0.0

    # ------------------------------------------------------------------
    # Trade execution
    # ------------------------------------------------------------------

    def _execute_buy(self, product_id: str, price: float, usd: float, atr: float | None = None) -> bool:
        if config.IS_PAPER:
            qty = self.paper.buy(product_id, usd, price)
            if qty <= 0:
                logger.warning("Paper buy failed (insufficient funds) for %s", product_id)
                return False
            self.risk.open_position(product_id, price, usd, atr=atr)
            self.risk.save(paper_usd=self.paper.usd, paper_holdings=self.paper.holdings)
            _log_trade("BUY", product_id, price, qty, usd, paper=True)
            bus.emit("trade", side="BUY", product_id=product_id, price=price,
                     qty=qty, usd=usd, pnl=None, reason="",
                     timestamp=datetime.now(timezone.utc).isoformat(), paper=True)
            return True
        # Live
        try:
            resp = self.client.market_buy(product_id, usd)
            order = resp.get("success_response", {})
            filled_price = float(order.get("average_filled_price", price))
            filled_qty = float(order.get("filled_size", usd / price))
            self.risk.open_position(product_id, filled_price, usd, atr=atr, quantity=filled_qty)
            _log_trade("BUY", product_id, filled_price, filled_qty, usd, paper=False)
            bus.emit("trade", side="BUY", product_id=product_id, price=filled_price,
                     qty=filled_qty, usd=usd, pnl=None, reason="",
                     timestamp=datetime.now(timezone.utc).isoformat(), paper=False)
            return True
        except Exception as exc:
            logger.error("Live buy failed for %s: %s", product_id, exc)
            if "account is not available" in str(exc).lower():
                self._blocked_pairs.add(product_id)
                print(f"  {Fore.RED}{product_id}: permanently skipped — account not permitted to buy this pair{Style.RESET_ALL}")
                if product_id in config.TRADING_PAIRS:
                    config.TRADING_PAIRS.remove(product_id)
            return False

    def _execute_sell(self, product_id: str, price: float, reason: str) -> bool:
        pos = self.risk.positions.get(product_id)
        if pos is None:
            return False

        if config.IS_PAPER:
            qty = pos.quantity
            proceeds = self.paper.sell(product_id, qty, price)
            record = self.risk.close_position(product_id, price)
            self.risk.save(paper_usd=self.paper.usd, paper_holdings=self.paper.holdings)
            _log_trade("SELL", product_id, price, qty, proceeds, paper=True, reason=reason)
            bus.emit("trade", side="SELL", product_id=product_id, price=price,
                     qty=qty, usd=proceeds, pnl=record.get("pnl"), reason=reason,
                     timestamp=datetime.now(timezone.utc).isoformat(), paper=True)
            bus.emit("stats", **self.risk.summary())
            # Cooldown on any losing exit to prevent immediate re-entry churn
            if record.get("pnl", 0) < 0:
                self.risk.set_cooldown(product_id)
            return True
        # Live — use actual Coinbase balance to avoid quantity mismatch / dust
        try:
            base = product_id.split("-")[0]
            balances = self.client.get_portfolio_value()
            actual_qty = balances.get(base, pos.quantity)
            if actual_qty <= 0:
                logger.warning("No %s balance on Coinbase, closing position internally", base)
                self.risk.close_position(product_id, price)
                return True
            resp = self.client.market_sell(product_id, actual_qty)
            order = resp.get("success_response", {})
            if not order:
                logger.error("Sell order for %s may have failed — response: %s", product_id, resp)
            filled_price = float(order.get("average_filled_price", price))
            proceeds = actual_qty * filled_price
            record = self.risk.close_position(product_id, filled_price)
            _log_trade("SELL", product_id, filled_price, actual_qty, proceeds, paper=False, reason=reason)
            bus.emit("trade", side="SELL", product_id=product_id, price=filled_price,
                     qty=actual_qty, usd=proceeds, pnl=record.get("pnl"), reason=reason,
                     timestamp=datetime.now(timezone.utc).isoformat(), paper=False)
            bus.emit("stats", **self.risk.summary())
            # Cooldown on any losing exit to prevent immediate re-entry churn
            if record.get("pnl", 0) < 0:
                self.risk.set_cooldown(product_id)
            return True
        except Exception as exc:
            logger.error("Live sell failed for %s: %s", product_id, exc)
            if "account is not available" in str(exc).lower():
                self._blocked_pairs.add(product_id)
                if product_id in config.TRADING_PAIRS:
                    config.TRADING_PAIRS.remove(product_id)
                # Close internally so bot stops tracking it — user must sell manually on Coinbase
                self.risk.close_position(product_id, price)
                print(f"  {Fore.RED}{product_id}: SELL BLOCKED — sell manually on Coinbase app, position closed internally{Style.RESET_ALL}")
            return False

    # ------------------------------------------------------------------
    # Per-pair logic
    # ------------------------------------------------------------------

    def _process_pair(self, product_id: str, price: float, portfolio_usd: float) -> None:
        if product_id in self._blocked_pairs:
            return
        try:
            df = self._fetch_candles(product_id)
        except Exception as exc:
            logger.error("Candle fetch failed for %s: %s", product_id, exc)
            return

        last = df.iloc[-1]
        atr_val = _nan_safe(last.get("atr"))

        # 4. Update trailing stop every tick for open positions
        if product_id in self.risk.positions and atr_val:
            self.risk.update_trailing_stop(product_id, price, atr_val)

        # 3 & 4. Check exits (stop-loss, trailing stop, take-profit)
        exit_reason = self.risk.check_exits(product_id, price)
        if exit_reason:
            logger.info("%s exit triggered: %s @ %s", product_id, exit_reason, _fmt_price(price))
            self._execute_sell(product_id, price, exit_reason)
            return  # cooldown is handled inside _execute_sell for any losing trade

        # Volume pre-filter: skip signal evaluation for pairs without a volume spike.
        # Always uses the last completed candle (iloc[-2]) — current candle is incomplete.
        is_loser = product_id in self._loser_pairs

        # 9. Route to the correct strategy based on watchlist bucket
        signal = evaluate(df, is_loser=is_loser)
        _log_signal(product_id, price, signal, df=df)

        bus.emit("signal",
            product_id=product_id,
            price=price,
            signal=signal.signal.name,
            confidence=signal.confidence,
            reason=signal.reason,
            rsi=_nan_safe(last.get("rsi")),
            macd_hist=_nan_safe(last.get("macd_hist")),
            ema_fast=_nan_safe(last.get("ema_fast")),
            ema_slow=_nan_safe(last.get("ema_slow")),
        )

        if signal.signal == Signal.BUY and product_id not in self.risk.positions:
            # 5. Confidence threshold gate
            if signal.confidence < config.MIN_CONFIDENCE:
                print(f"  {Fore.YELLOW}{product_id}: blocked — confidence {signal.confidence:.2f} < {config.MIN_CONFIDENCE:.2f}{Style.RESET_ALL}")
                return

            # Mean reversion filters for watchlist pairs (oversold recovery)
            # Pinned pairs (BTC/ETH/XRP/SOL) use momentum filters instead
            if is_loser:
                rsi_val = _nan_safe(last.get("rsi"))
                prev_row = df.iloc[-2] if len(df) >= 2 else None
                prev_rsi = _nan_safe(prev_row.get("rsi")) if prev_row is not None else None

                if rsi_val is None or rsi_val >= 40:
                    r = f"{rsi_val:.1f}" if rsi_val is not None else "?"
                    print(f"  {Fore.YELLOW}{product_id}: blocked — RSI {r} ≥ 40 (not oversold){Style.RESET_ALL}")
                    return
                if prev_rsi is not None and rsi_val <= prev_rsi:
                    print(f"  {Fore.YELLOW}{product_id}: blocked — RSI {rsi_val:.1f} not recovering (was {prev_rsi:.1f}){Style.RESET_ALL}")
                    return
            else:
                # Pinned pairs: standard momentum filters
                adx_val = _nan_safe(last.get("adx"))
                di_plus = _nan_safe(last.get("di_plus"))
                di_minus = _nan_safe(last.get("di_minus"))
                if adx_val is not None and adx_val < config.ADX_MIN:
                    print(f"  {Fore.YELLOW}{product_id}: blocked — ADX {adx_val:.1f} < {config.ADX_MIN:.0f} (weak trend){Style.RESET_ALL}")
                    return
                if (di_plus is not None and di_minus is not None
                        and adx_val is not None and adx_val >= config.ADX_MIN
                        and di_plus <= di_minus):
                    print(f"  {Fore.YELLOW}{product_id}: blocked — DI+ {di_plus:.1f} ≤ DI- {di_minus:.1f} (bearish direction){Style.RESET_ALL}")
                    return
                rsi_val = _nan_safe(last.get("rsi"))
                if rsi_val is not None and rsi_val < 45:
                    print(f"  {Fore.YELLOW}{product_id}: blocked — RSI {rsi_val:.1f} < 45 (weak momentum){Style.RESET_ALL}")
                    return
                if rsi_val is not None and rsi_val > 70:
                    print(f"  {Fore.YELLOW}{product_id}: blocked — RSI {rsi_val:.1f} > 70 (overbought){Style.RESET_ALL}")
                    return
                prev = df.iloc[-2] if len(df) >= 2 else None
                current_bullish = float(last["close"]) > float(last["open"])
                prev_bullish = prev is None or float(prev["close"]) > float(prev["open"])
                if not (current_bullish and prev_bullish):
                    print(f"  {Fore.YELLOW}{product_id}: blocked — 2 consecutive bullish candles required{Style.RESET_ALL}")
                    return

            # 7. Time-of-day blackout
            if self._is_blackout():
                print(f"  {Fore.YELLOW}{product_id}: blocked — blackout hours (UTC {datetime.now(timezone.utc).hour:02d}:xx){Style.RESET_ALL}")
                return

            # 1. Trend filter — only apply to pinned pairs; top-50 gainers are already
            # pre-selected for 24h upward momentum so the 200-EMA is redundant for them
            if product_id in PINNED_PAIRS and not self._is_trend_bullish(product_id):
                print(f"  {Fore.YELLOW}{product_id}: blocked — daily price below {config.TREND_EMA_PERIOD}-EMA{Style.RESET_ALL}")
                return

            # 8 & 6. Max positions + daily loss + cooldown
            ok, block_reason = self.risk.can_trade(portfolio_usd, product_id)
            if not ok:
                logger.warning("Risk block: %s", block_reason)
                return

            # Dual-timeframe: 15-min must agree before pulling the trigger.
            # Skip for loser pairs — mean-reversion entries are against the trend by design,
            # so the 15-min will always show bearish EMA/MACD; that's expected, not a block.
            if not is_loser and not self._15min_confirms(product_id, direction=1):
                return

            usd = self.risk.calc_position_size(portfolio_usd, price)
            # 3. Pass ATR so open_position sets ATR-based stop-loss
            self._execute_buy(product_id, price, usd, atr=atr_val)

        elif signal.signal == Signal.SELL and product_id in self.risk.positions:
            if self._15min_confirms(product_id, direction=-1):
                self._execute_sell(product_id, price, "strategy_signal")

    # ------------------------------------------------------------------
    # Main loop
    # ------------------------------------------------------------------

    def run(self) -> None:
        self._running = True
        mode_label = "PAPER" if config.IS_PAPER else "LIVE"
        print(f"\n{Fore.CYAN}{'='*60}")
        print(f"  Crypto Trading Bot  [{mode_label}]")
        print(f"  Strategy : {config.STRATEGY.upper()}")
        print(f"  Interval : {config.POLL_INTERVAL}s")
        print(f"  Pairs    : auto-rotated every 5m (top 75 oversold — mean reversion)")
        print(f"{'='*60}{Style.RESET_ALL}\n")
        self._last_rotation = 0.0  # trigger rotation on first tick

        iteration = 0
        while self._running:
            iteration += 1
            ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
            print(f"\n{Fore.YELLOW}── Tick #{iteration} | {ts} ──{Style.RESET_ALL}")

            prices = _retry(self._current_prices, retries=3)
            if not prices:
                logger.error("Could not fetch any prices; skipping tick")
                time.sleep(config.POLL_INTERVAL)
                continue

            portfolio = self._portfolio_usd(prices)
            self.risk.record_portfolio(portfolio)

            dd = self.risk.daily_drawdown_pct(portfolio)
            dd_color = Fore.RED if dd >= config.MAX_DAILY_LOSS_PCT else (Fore.YELLOW if dd > 0.005 else Fore.GREEN)
            dd_str = f"  24h P&L: {dd_color}{-dd*100:+.2f}%{Style.RESET_ALL}" if self.risk._portfolio_snapshot else ""
            print(f"  Portfolio: {Fore.GREEN}${portfolio:,.2f}{Style.RESET_ALL}{dd_str}")

            bus.emit("tick",
                portfolio=portfolio,
                prices=prices,
                positions={
                    pid: {
                        "entry_price": pos.entry_price,
                        "quantity": pos.quantity,
                        "usd_value": pos.usd_value,
                        "stop_loss": pos.stop_loss,
                        "trailing_stop": pos.trailing_stop,
                        "take_profit": pos.take_profit,
                        "opened_at": pos.opened_at.isoformat(),
                    }
                    for pid, pos in self.risk.positions.items()
                },
            )

            self._rotate_pairs_if_due(prices)

            for product_id in config.TRADING_PAIRS:
                price = prices.get(product_id)
                if price is None:
                    try:
                        price = self.client.get_current_price(product_id)
                        prices[product_id] = price
                    except Exception:
                        continue
                self._process_pair(product_id, price, portfolio)

            _print_summary(self.risk, self.paper, prices)

            time.sleep(config.POLL_INTERVAL)

    def stop(self) -> None:
        self._running = False
        print(f"\n{Fore.RED}Bot stopped.{Style.RESET_ALL}")
        _print_final_report(self.risk)


# ------------------------------------------------------------------
# Helpers
# ------------------------------------------------------------------

def _nan_safe(v) -> float | None:
    try:
        f = float(v)
        return None if f != f else f  # NaN != NaN
    except Exception:
        return None


def _fmt_price(price: float) -> str:
    """Format price with enough decimals so sub-cent tokens show meaningfully."""
    if price == 0:
        return "$0.00"
    if price >= 1000:
        return f"${price:,.2f}"
    if price >= 1:
        return f"${price:,.4f}"
    if price >= 0.01:
        return f"${price:.6f}"
    return f"${price:.8f}"


def _retry(fn, retries: int = 3, delay: float = 2.0):
    for attempt in range(retries):
        try:
            return fn()
        except Exception as exc:
            logger.warning("Attempt %d/%d failed: %s", attempt + 1, retries, exc)
            if attempt < retries - 1:
                time.sleep(delay)
    return None


def _log_signal(product_id: str, price: float, signal, df=None) -> None:
    colors = {Signal.BUY: Fore.GREEN, Signal.SELL: Fore.RED, Signal.HOLD: Fore.WHITE}
    color = colors[signal.signal]
    extras = ""
    if df is not None and len(df) >= 2:
        curr = df.iloc[-1]
        prev = df.iloc[-2]
        rsi = _nan_safe(curr.get("rsi"))
        prev_rsi = _nan_safe(prev.get("rsi"))
        macd = _nan_safe(curr.get("macd_hist"))
        prev_macd = _nan_safe(prev.get("macd_hist"))
        rsi_arrow = "↑" if (rsi and prev_rsi and rsi > prev_rsi) else "↓"
        macd_arrow = "↑" if (macd is not None and prev_macd is not None and macd > prev_macd) else "↓"
        rsi_str = f"{rsi:.1f}{rsi_arrow}" if rsi is not None else "?"
        # Normalise MACD to a compact 4-sig-fig representation
        macd_str = f"{macd:+.2e}{macd_arrow}" if macd is not None else "?"
        extras = f"  RSI:{rsi_str}  MACD:{macd_str}"
    print(
        f"  {product_id} @ {_fmt_price(price)}  "
        f"Signal: {color}{signal.signal.name}{Style.RESET_ALL}  "
        f"({signal.reason})  conf={signal.confidence:.2f}{extras}"
    )


def _log_trade(
    side: str,
    product_id: str,
    price: float,
    qty: float,
    usd: float,
    paper: bool,
    reason: str = "",
) -> None:
    color = Fore.GREEN if side == "BUY" else Fore.RED
    tag = "[PAPER]" if paper else "[LIVE]"
    extra = f"  [{reason}]" if reason else ""
    print(
        f"\n  {color}{'★'} {tag} {side} {product_id}{Style.RESET_ALL}"
        f"  qty={qty:.6f}  price={_fmt_price(price)}  usd=${usd:,.2f}{extra}\n"
    )


def _print_summary(risk: RiskManager, paper: "PaperLedger | None", prices: dict) -> None:
    if not risk.positions:
        return
    rows = []
    for pid, pos in risk.positions.items():
        px = prices.get(pid, pos.entry_price)
        pnl = pos.pnl(px)
        pnl_pct = pos.pnl_pct(px) * 100
        color = Fore.GREEN if pnl >= 0 else Fore.RED
        active_stop = max(pos.stop_loss, pos.trailing_stop)
        trailing_active = pos.trailing_stop > pos.stop_loss
        stop_str = (
            f"{Fore.YELLOW}⟳{_fmt_price(active_stop)}{Style.RESET_ALL}"
            if trailing_active else
            _fmt_price(active_stop)
        )
        rows.append([
            pid,
            _fmt_price(pos.entry_price),
            _fmt_price(px),
            f"{color}{pnl:+.2f}{Style.RESET_ALL}",
            f"{color}{pnl_pct:+.1f}%{Style.RESET_ALL}",
            stop_str,
            _fmt_price(pos.take_profit),
        ])
    print(tabulate(rows, headers=["Pair", "Entry", "Current", "PnL $", "PnL %", "Stop", "Target"], tablefmt="simple"))


def _print_final_report(risk: RiskManager) -> None:
    s = risk.summary()
    print(f"\n{Fore.CYAN}{'='*40}")
    print("  FINAL REPORT")
    print(f"{'='*40}{Style.RESET_ALL}")
    print(f"  Total trades : {s['total_trades']}")
    print(f"  Wins / Losses: {s['wins']} / {s['losses']}")
    print(f"  Win rate     : {s['win_rate']*100:.1f}%")
    color = Fore.GREEN if s["total_pnl"] >= 0 else Fore.RED
    print(f"  Total PnL    : {color}${s['total_pnl']:+,.2f}{Style.RESET_ALL}")
    print()
