"""
Risk management: position sizing, ATR-based stops, trailing stops,
cooldown periods, and max-position limits.
"""

import json
import logging
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta

from config import config

STATE_FILE = os.path.join(os.path.dirname(__file__), "state.json")

logger = logging.getLogger(__name__)


@dataclass
class Position:
    product_id: str
    side: str               # "long"
    entry_price: float
    quantity: float
    usd_value: float
    stop_loss: float        # ATR-based hard floor
    take_profit: float
    atr_at_entry: float
    opened_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    # 4. Trailing stop — mutable, starts at stop_loss and can only rise
    highest_price: float = field(init=False)
    trailing_stop: float = field(init=False)

    def __post_init__(self) -> None:
        self.highest_price = self.entry_price
        self.trailing_stop = self.stop_loss

    def pnl(self, current_price: float) -> float:
        return (current_price - self.entry_price) * self.quantity

    def pnl_pct(self, current_price: float) -> float:
        return (current_price - self.entry_price) / self.entry_price

    # 4. Advance the trailing stop as price climbs — only when profit exceeds 1%, uses locked ATR
    def update_trail(self, current_price: float, atr: float) -> None:
        if current_price <= self.entry_price * 1.01:
            return  # don't trail until profit exceeds 1%
        # Always enforce break-even floor, regardless of whether price made a new high
        if self.trailing_stop < self.entry_price:
            old = self.trailing_stop
            self.trailing_stop = self.entry_price
            logger.info("%s trailing stop floored to entry: %.6f → %.6f", self.product_id, old, self.trailing_stop)
        if current_price > self.highest_price:
            self.highest_price = current_price
            locked_atr = self.atr_at_entry if self.atr_at_entry > 0 else atr
            candidate = current_price - config.ATR_TRAIL_MULTIPLIER * locked_atr
            candidate = max(candidate, self.entry_price)
            if candidate > self.trailing_stop:
                old = self.trailing_stop
                self.trailing_stop = candidate
                logger.info("%s trailing stop raised: %.6f → %.6f", self.product_id, old, self.trailing_stop)


class RiskManager:
    def __init__(self) -> None:
        self.positions: dict[str, Position] = {}
        self.trade_log: list[dict] = []

        # 6. Cooldown registry
        self.cooldown_until: dict[str, datetime] = {}

        # 24h portfolio snapshot for drawdown gate
        self._portfolio_snapshot: float | None = None
        self._snapshot_time: datetime | None = None

        # Running daily loss tracker (used in close_position)
        self.daily_loss: float = 0.0

    # ------------------------------------------------------------------
    # Position sizing
    # ------------------------------------------------------------------

    def calc_position_size(self, portfolio_usd: float, price: float) -> float:
        usd = portfolio_usd * config.MAX_POSITION_PCT
        logger.debug("Position size: $%.2f", usd)
        return usd

    # ------------------------------------------------------------------
    # 24h portfolio snapshot
    # ------------------------------------------------------------------

    def record_portfolio(self, current_value: float) -> None:
        """Call once per tick. Resets the reference every 24 hours."""
        now = datetime.now(timezone.utc)
        if (self._snapshot_time is None or
                (now - self._snapshot_time).total_seconds() >= 86400):
            self._portfolio_snapshot = current_value
            self._snapshot_time = now
            logger.debug("24h portfolio snapshot reset to $%.2f", current_value)

    def daily_drawdown_pct(self, current_value: float) -> float:
        """Fraction lost vs the 24h-ago snapshot. Positive = loss."""
        if not self._portfolio_snapshot or self._portfolio_snapshot <= 0:
            return 0.0
        return (self._portfolio_snapshot - current_value) / self._portfolio_snapshot

    # ------------------------------------------------------------------
    # Trade gate
    # ------------------------------------------------------------------

    def can_trade(self, portfolio_usd: float, product_id: str | None = None) -> tuple[bool, str]:
        # 24h drawdown circuit-breaker
        dd = self.daily_drawdown_pct(portfolio_usd)
        if dd >= config.MAX_DAILY_LOSS_PCT:
            return False, (
                f"24h loss limit hit: portfolio down {dd*100:.2f}% "
                f"(limit {config.MAX_DAILY_LOSS_PCT*100:.0f}%)"
            )

        # 8. Max simultaneous positions
        if len(self.positions) >= config.MAX_POSITIONS:
            return False, f"Max positions ({config.MAX_POSITIONS}) reached"

        # 6. Per-pair cooldown
        if product_id and self.is_in_cooldown(product_id):
            until = self.cooldown_until[product_id].strftime("%H:%M UTC")
            return False, f"{product_id} in cooldown until {until}"

        return True, "OK"

    # ------------------------------------------------------------------
    # Cooldown helpers  (improvement 6)
    # ------------------------------------------------------------------

    def set_cooldown(self, product_id: str) -> None:
        until = datetime.now(timezone.utc) + timedelta(hours=config.COOLDOWN_HOURS)
        self.cooldown_until[product_id] = until
        logger.info("%s cooldown set until %s", product_id, until.strftime("%H:%M UTC"))

    def is_in_cooldown(self, product_id: str) -> bool:
        until = self.cooldown_until.get(product_id)
        if until is None:
            return False
        if datetime.now(timezone.utc) >= until:
            del self.cooldown_until[product_id]
            return False
        return True

    # ------------------------------------------------------------------
    # Open / close
    # ------------------------------------------------------------------

    def open_position(
        self,
        product_id: str,
        entry_price: float,
        usd_spent: float,
        atr: float | None = None,
        quantity: float | None = None,
    ) -> Position:
        quantity = quantity if quantity is not None else usd_spent / entry_price

        # 3. ATR-based stop-loss; fall back to percentage if ATR unavailable
        if atr and atr > 0:
            atr_stop = entry_price - config.ATR_STOP_MULTIPLIER * atr
            pct_stop = entry_price * (1.0 - config.MAX_STOP_PCT)
            stop = max(atr_stop, pct_stop)  # higher price = tighter cap
        else:
            stop = entry_price * (1 - config.STOP_LOSS_PCT)

        target = entry_price * (1 + config.TAKE_PROFIT_PCT)
        atr_val = atr or 0.0

        pos = Position(
            product_id=product_id,
            side="long",
            entry_price=entry_price,
            quantity=quantity,
            usd_value=usd_spent,
            stop_loss=stop,
            take_profit=target,
            atr_at_entry=atr_val,
        )
        self.positions[product_id] = pos
        logger.info(
            "Opened %s: qty=%.6f @ %s  SL=%s  TP=%s  ATR=%s",
            product_id, quantity, entry_price, stop, target, atr_val,
        )
        self.save()
        return pos

    def close_position(self, product_id: str, exit_price: float) -> dict:
        pos = self.positions.pop(product_id, None)
        if pos is None:
            return {}
        pnl = pos.pnl(exit_price)
        pnl_pct = pos.pnl_pct(exit_price)
        if pnl < 0:
            self.daily_loss += abs(pnl)
        record = {
            "product_id": product_id,
            "entry_price": pos.entry_price,
            "exit_price": exit_price,
            "quantity": pos.quantity,
            "usd_value": pos.usd_value,
            "pnl": pnl,
            "pnl_pct": pnl_pct,
            "opened_at": pos.opened_at.isoformat(),
            "closed_at": datetime.now(timezone.utc).isoformat(),
        }
        self.trade_log.append(record)
        logger.info("Closed %s: PnL=$%.2f (%.1f%%)", product_id, pnl, pnl_pct * 100)
        self.save()
        return record

    # ------------------------------------------------------------------
    # State persistence
    # ------------------------------------------------------------------

    def save(self, paper_usd: float | None = None, paper_holdings: dict | None = None) -> None:
        data = {
            "positions": {
                pid: {
                    "entry_price": pos.entry_price,
                    "quantity": pos.quantity,
                    "usd_value": pos.usd_value,
                    "stop_loss": pos.stop_loss,
                    "trailing_stop": pos.trailing_stop,
                    "highest_price": pos.highest_price,
                    "take_profit": pos.take_profit,
                    "atr_at_entry": pos.atr_at_entry,
                    "opened_at": pos.opened_at.isoformat(),
                }
                for pid, pos in self.positions.items()
            },
            "paper_usd": paper_usd,
            "paper_holdings": paper_holdings or {},
        }
        try:
            with open(STATE_FILE, "w") as f:
                json.dump(data, f, indent=2)
        except Exception as exc:
            logger.warning("Could not save state: %s", exc)

    def load(self) -> dict:
        """Load persisted positions. Returns paper state dict (usd, holdings)."""
        if not os.path.exists(STATE_FILE):
            return {}
        try:
            with open(STATE_FILE) as f:
                data = json.load(f)
            for pid, d in data.get("positions", {}).items():
                pos = Position(
                    product_id=pid,
                    side="long",
                    entry_price=d["entry_price"],
                    quantity=d["quantity"],
                    usd_value=d["usd_value"],
                    stop_loss=d["stop_loss"],
                    take_profit=d["take_profit"],
                    atr_at_entry=d.get("atr_at_entry", 0.0),
                    opened_at=datetime.fromisoformat(d["opened_at"]),
                )
                pos.highest_price = d.get("highest_price", d["entry_price"])
                pos.trailing_stop = d.get("trailing_stop", d["stop_loss"])
                self.positions[pid] = pos
                logger.info("Restored position: %s qty=%.6f @ %.6f", pid, pos.quantity, pos.entry_price)
            return {
                "paper_usd": data.get("paper_usd"),
                "paper_holdings": data.get("paper_holdings", {}),
            }
        except Exception as exc:
            logger.warning("Could not load state: %s", exc)
            return {}

    # ------------------------------------------------------------------
    # Exit checks  (improvements 3 & 4)
    # ------------------------------------------------------------------

    def update_trailing_stop(self, product_id: str, current_price: float, atr: float) -> None:
        pos = self.positions.get(product_id)
        if pos:
            pos.update_trail(current_price, atr)

    def check_exits(self, product_id: str, current_price: float) -> str | None:
        pos = self.positions.get(product_id)
        if pos is None:
            return None
        # Active stop is whichever is higher — the original floor or the trailing stop
        active_stop = max(pos.stop_loss, pos.trailing_stop)
        if current_price <= active_stop:
            return "trailing_stop" if pos.trailing_stop > pos.stop_loss else "stop_loss"
        if current_price >= pos.take_profit:
            return "take_profit"
        return None

    # ------------------------------------------------------------------
    # Reporting
    # ------------------------------------------------------------------

    def summary(self) -> dict:
        wins = [r for r in self.trade_log if r["pnl"] > 0]
        losses = [r for r in self.trade_log if r["pnl"] <= 0]
        return {
            "total_trades": len(self.trade_log),
            "wins": len(wins),
            "losses": len(losses),
            "win_rate": len(wins) / len(self.trade_log) if self.trade_log else 0.0,
            "total_pnl": sum(r["pnl"] for r in self.trade_log),
            "open_positions": len(self.positions),
        }
