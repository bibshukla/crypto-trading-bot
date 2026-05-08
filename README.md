# ⚡ CryptoBot — Coinbase Mean Reversion Trading Bot

An automated cryptocurrency trading bot built on the **Coinbase Advanced Trade API**. It uses a **mean reversion strategy** — buying oversold coins showing early signs of recovery, and exiting once the price normalises.

Includes a real-time **web dashboard** for monitoring positions, P&L, and the watchlist.

---

## 📸 Dashboard

- Portfolio equity chart
- Open position cards with trailing stop display
- Trade history
- Live watchlist with RSI, signal, volume, and confidence

---

## 🧠 Strategy

**Mean Reversion** — targets coins that have sold off significantly and are beginning to recover.

### Entry
- RSI < 40 (oversold) **AND** RSI is rising (bounce confirmed)
- Optional MACD histogram improvement for higher confidence
- Minimum confidence score gate (default 45%)
- 5-minute candle confirmation before entry

### Exit
- ✅ **Take profit** — RSI > 55 (price normalised)
- 🔴 **Stop loss** — ATR-based hard floor (capped at MAX_STOP_PCT)
- 📉 **Deepening loss** — RSI < 25 and still falling (trade not working)
- 🔄 **Trailing stop** — activates once profit > 1%, ratchets up as price climbs

### Watchlist Rotation (every 5 minutes)
- Fetches top 75 USDC pairs sorted by 24h loss (biggest losers first)
- Must be down ≥ 3% in 24h and have ≥ $500k daily volume
- Pinned pairs (BTC, ETH, XRP, SOL) always monitored

---

## 🛡️ Risk Management

| Guard | Default |
|---|---|
| Position size | 5% of portfolio per trade |
| Max simultaneous positions | 6 |
| ATR stop-loss multiplier | 1.5× ATR |
| Hard stop cap | 4% below entry |
| Trailing stop multiplier | 1.5× ATR (locked at entry) |
| Cooldown after losing trade | 3 hours |
| Daily loss limit | 2% of portfolio |
| Blackout window | 00:00–02:00 UTC |

---

## 🚀 Quick Start

### 1. Clone and install

```bash
git clone https://github.com/bibshukla/crypto-trading-bot.git
cd crypto-trading-bot
pip install -r requirements.txt
```

### 2. Configure

```bash
cp .env.example .env
# Edit .env with your Coinbase API keys and settings
```

### 3. Run in paper mode (no real money)

```bash
python bot.py
```

### 4. Open the dashboard

```
http://localhost:8080
```

### 5. Switch to live trading

```env
TRADING_MODE=live
```

---

## ⚙️ Configuration

All settings are controlled via `.env`. Copy `.env.example` to get started.

| Variable | Default | Description |
|---|---|---|
| `TRADING_MODE` | `paper` | `paper` or `live` |
| `STRATEGY` | `mean_reversion` | `mean_reversion`, `combined`, `ema_crossover`, `rsi` |
| `MAX_POSITION_PCT` | `0.05` | Fraction of portfolio per trade (5%) |
| `MAX_POSITIONS` | `6` | Max simultaneous open positions |
| `ATR_STOP_MULTIPLIER` | `1.5` | Initial stop distance in ATR units |
| `MAX_STOP_PCT` | `0.04` | Hard cap on stop distance (4%) |
| `ATR_TRAIL_MULTIPLIER` | `1.5` | Trailing stop distance in ATR units |
| `MIN_CONFIDENCE` | `0.45` | Minimum signal confidence to enter |
| `MIN_VOLUME_24H` | `500000` | Minimum 24h USD volume for watchlist |
| `COOLDOWN_HOURS` | `3` | Hours to pause a pair after a losing trade |
| `MAX_DAILY_LOSS_PCT` | `0.02` | Stop new entries if portfolio drops 2% in 24h |
| `POLL_INTERVAL` | `30` | Seconds between ticks |
| `PAPER_INITIAL_USD` | `10000` | Starting balance for paper trading |

---

## 📁 Project Structure

```
crypto-trading-bot/
├── bot.py                    # Main orchestrator, trade execution
├── strategy.py               # Signal generation (mean reversion, EMA, RSI, MACD)
├── risk_manager.py           # Position sizing, stops, trailing stop, cooldowns
├── coinbase_client.py        # Coinbase Advanced Trade API client (JWT auth)
├── indicators.py             # Technical indicators (RSI, EMA, MACD, ATR, ADX)
├── config.py                 # All configuration (reads from .env)
├── server.py                 # Flask dashboard server + event bus
├── events.py                 # Lightweight pub/sub event bus
├── main.py                   # Entry point
├── templates/
│   └── index.html            # Real-time dashboard UI
├── .env.example              # Template for environment variables
├── generate_strategy_doc.py  # Generates TradingBot_Strategy.docx
└── tradingview_strategy.pine # TradingView Pine Script for backtesting
```

---

## 🔑 Coinbase API Setup

1. Go to [Coinbase Developer Platform](https://portal.cdp.coinbase.com/)
2. Create an **Advanced Trade API** key
3. Set permissions: **View** + **Trade**
4. Copy `API Key Name` and `Private Key` into your `.env`

> **Coinbase One members** get 0% trading fees on Advanced Trade — the bot works best with a membership to avoid spread costs eroding small gains.

---

## ⚠️ Disclaimer

This bot is for **educational purposes**. Cryptocurrency trading carries significant risk. Past performance does not guarantee future results. Always start with paper trading and never risk more than you can afford to lose.

---

## 📄 Licence

MIT
