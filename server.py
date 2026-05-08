"""
Flask dashboard server.
Runs the trading bot in a background thread and exposes its state via REST.
Open http://localhost:8080 to view the dashboard.

Usage:
    python server.py [--paper] [--live] [--strategy combined] [--interval 60]
"""

import argparse
import logging
import math
import sys
import threading
from datetime import datetime, timezone

from flask import Flask, jsonify, render_template, request

from events import bus
from config import config

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s", datefmt="%H:%M:%S")
logging.getLogger("urllib3").setLevel(logging.WARNING)
logging.getLogger("werkzeug").setLevel(logging.WARNING)

app = Flask(__name__)

# ------------------------------------------------------------------
# Shared state (all writes guarded by _lock)
# ------------------------------------------------------------------

_lock = threading.Lock()

_state = {
    "portfolio": {
        "value": config.PAPER_INITIAL_USD,
        "initial": None,   # set on first tick — paper uses PAPER_INITIAL_USD, live uses real balance
        "history": [],   # [{t: iso, v: float}]
    },
    "next_rotation_ts": 0,
    "last_tick": None,
    "trades": [],        # newest first, capped at 100
    "stats": {"total_trades": 0, "wins": 0, "losses": 0, "win_rate": 0.0, "total_pnl": 0.0},
}
_watchlist_map: dict[str, dict] = {}   # product_id → row
_positions_map: dict[str, dict] = {}   # product_id → row
_bot_ref = None                        # live reference to TradingBot instance


def _safe(v) -> float | None:
    try:
        f = float(v)
        return None if (math.isnan(f) or math.isinf(f)) else f
    except Exception:
        return None


# ------------------------------------------------------------------
# Event handlers
# ------------------------------------------------------------------

def _on_tick(data: dict) -> None:
    with _lock:
        val = float(data.get("portfolio", 0))
        now_iso = datetime.now(timezone.utc).isoformat()
        _state["portfolio"]["value"] = val
        if _state["portfolio"]["initial"] is None and val > 0:
            _state["portfolio"]["initial"] = val  # anchor P&L to first real balance
        _state["last_tick"] = now_iso

        hist = _state["portfolio"]["history"]
        hist.append({"t": now_iso, "v": val})
        if len(hist) > 500:
            _state["portfolio"]["history"] = hist[-500:]

        prices: dict = data.get("prices", {})
        positions_data: dict = data.get("positions", {})

        for pid, px in prices.items():
            if pid in _watchlist_map:
                _watchlist_map[pid]["price"] = _safe(px)

        _positions_map.clear()
        for pid, pos in positions_data.items():
            ep = pos["entry_price"]
            px = prices.get(pid, ep)
            qty = pos["quantity"]
            pnl = (px - ep) * qty
            pnl_pct = (px - ep) / ep if ep else 0
            raw_sl = pos["stop_loss"]
            raw_trail = pos.get("trailing_stop", raw_sl)
            active_stop = max(raw_sl, raw_trail)
            _positions_map[pid] = {
                "product_id": pid,
                "entry_price": ep,
                "current_price": px,
                "quantity": qty,
                "usd_value": pos["usd_value"],
                "pnl": pnl,
                "pnl_pct": pnl_pct,
                "stop_loss": raw_sl,
                "trailing_stop": raw_trail,
                "active_stop": active_stop,
                "trailing_active": raw_trail > raw_sl,
                "take_profit": pos["take_profit"],
                "opened_at": pos["opened_at"],
            }


def _on_signal(data: dict) -> None:
    with _lock:
        pid = data.get("product_id")
        if not pid:
            return
        row = _watchlist_map.setdefault(pid, {"product_id": pid, "pct_change_24h": None})
        row.update({
            "price": _safe(data.get("price")),
            "signal": data.get("signal", "HOLD"),
            "confidence": _safe(data.get("confidence")),
            "reason": data.get("reason", ""),
            "rsi": _safe(data.get("rsi")),
            "macd_hist": _safe(data.get("macd_hist")),
            "ema_fast": _safe(data.get("ema_fast")),
            "ema_slow": _safe(data.get("ema_slow")),
        })


def _on_trade(data: dict) -> None:
    with _lock:
        _state["trades"].insert(0, data)
        _state["trades"] = _state["trades"][:100]


def _on_rotation(data: dict) -> None:
    with _lock:
        movers: list[dict] = data.get("movers", [])
        _state["next_rotation_ts"] = data.get("next_rotation_ts", 0)
        mover_ids = {m["product_id"] for m in movers}
        for m in movers:
            pid = m["product_id"]
            row = _watchlist_map.setdefault(pid, {"product_id": pid})
            row["pct_change_24h"] = _safe(m.get("pct_change_24h"))
            row.setdefault("price", _safe(m.get("price")))
            row["volume_24h"] = _safe(m.get("volume_24h"))
        stale = [pid for pid in list(_watchlist_map) if pid not in mover_ids and pid not in _positions_map]
        for pid in stale:
            _watchlist_map.pop(pid, None)


def _on_stats(data: dict) -> None:
    with _lock:
        _state["stats"].update(data)


bus.on("tick", _on_tick)
bus.on("signal", _on_signal)
bus.on("trade", _on_trade)
bus.on("rotation", _on_rotation)
bus.on("stats", _on_stats)


# ------------------------------------------------------------------
# Routes
# ------------------------------------------------------------------

@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/close/<product_id>", methods=["POST"])
def api_close(product_id: str):
    global _bot_ref
    if _bot_ref is None:
        return jsonify({"ok": False, "error": "Bot not running"}), 503
    pos = _bot_ref.risk.positions.get(product_id)
    if pos is None:
        return jsonify({"ok": False, "error": f"No open position for {product_id}"}), 404
    try:
        cooldown_hours = 0
        body = request.get_json(silent=True) or {}
        if body.get("cooldown"):
            cooldown_hours = int(body.get("cooldown_hours", 1))
        price = _bot_ref.client.get_current_price(product_id)
        _bot_ref._execute_sell(product_id, price, "manual_close")
        if cooldown_hours > 0:
            from datetime import datetime, timezone, timedelta
            _bot_ref.risk.cooldown_until[product_id] = (
                datetime.now(timezone.utc) + timedelta(hours=cooldown_hours)
            )
            logger.info("Manual cooldown: %s paused for %dh", product_id, cooldown_hours)
        return jsonify({"ok": True, "product_id": product_id, "price": price, "cooldown_hours": cooldown_hours})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@app.route("/api/state")
def api_state():
    with _lock:
        order = {pid: i for i, pid in enumerate(config.TRADING_PAIRS)}
        watchlist = sorted(
            _watchlist_map.values(),
            key=lambda w: order.get(w["product_id"], 999),
        )
        return jsonify({
            "portfolio": dict(_state["portfolio"]),
            "mode": config.TRADING_MODE,
            "strategy": config.STRATEGY,
            "next_rotation_ts": _state["next_rotation_ts"],
            "last_tick": _state["last_tick"],
            "watchlist": list(watchlist),
            "positions": list(_positions_map.values()),
            "trades": list(_state["trades"]),
            "stats": dict(_state["stats"]),
        })


# ------------------------------------------------------------------
# Bot thread
# ------------------------------------------------------------------

def _run_bot() -> None:
    global _bot_ref
    from bot import TradingBot
    bot = TradingBot()
    _bot_ref = bot
    try:
        bot.run()
    except Exception as exc:
        logging.getLogger(__name__).error("Bot crashed: %s", exc, exc_info=True)


# ------------------------------------------------------------------
# CLI
# ------------------------------------------------------------------

def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Trading Bot Dashboard")
    p.add_argument("--paper", action="store_true")
    p.add_argument("--live", action="store_true")
    p.add_argument("--strategy", choices=["ema_crossover", "rsi", "combined"])
    p.add_argument("--pairs")
    p.add_argument("--interval", type=int)
    p.add_argument("--port", type=int, default=8080)
    return p.parse_args()


if __name__ == "__main__":
    args = _parse_args()

    if args.paper:
        config.TRADING_MODE, config.IS_PAPER = "paper", True
    elif args.live:
        config.TRADING_MODE, config.IS_PAPER = "live", False
    if args.strategy:
        config.STRATEGY = args.strategy
    if args.pairs:
        config.TRADING_PAIRS = [p.strip() for p in args.pairs.split(",")]
    if args.interval:
        config.POLL_INTERVAL = args.interval

    try:
        config.validate()
    except ValueError as exc:
        print(f"Config error: {exc}")
        sys.exit(1)

    if config.IS_PAPER:
        _state["portfolio"]["initial"] = config.PAPER_INITIAL_USD
        _state["portfolio"]["value"] = config.PAPER_INITIAL_USD

    t = threading.Thread(target=_run_bot, daemon=True)
    t.start()

    print(f"\n  Dashboard → http://localhost:{args.port}\n")
    app.run(host="0.0.0.0", port=args.port, debug=False, use_reloader=False)
