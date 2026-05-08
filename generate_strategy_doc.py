"""
Run this once to regenerate TradingBot_Strategy.docx with the current strategy.
  python generate_strategy_doc.py
"""

from docx import Document
from docx.shared import Pt, RGBColor, Inches
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.oxml import OxmlElement
import datetime

doc = Document()

# ── Page margins ────────────────────────────────────────────────────
section = doc.sections[0]
section.top_margin    = Inches(1)
section.bottom_margin = Inches(1)
section.left_margin   = Inches(1.2)
section.right_margin  = Inches(1.2)

# ── Colour palette ──────────────────────────────────────────────────
DARK   = RGBColor(0x0d, 0x11, 0x17)
GREEN  = RGBColor(0x3f, 0xb9, 0x50)
BLUE   = RGBColor(0x58, 0xa6, 0xff)
YELLOW = RGBColor(0xd2, 0x99, 0x22)
RED    = RGBColor(0xf8, 0x51, 0x49)
GREY   = RGBColor(0x7d, 0x85, 0x90)
BLACK  = RGBColor(0x00, 0x00, 0x00)

def heading(text, level=1, colour=BLACK):
    p = doc.add_heading(text, level=level)
    for run in p.runs:
        run.font.color.rgb = colour
    p.paragraph_format.space_before = Pt(14 if level == 1 else 8)
    p.paragraph_format.space_after  = Pt(4)
    return p

def para(text, bold=False, colour=None, indent=False):
    p = doc.add_paragraph()
    p.paragraph_format.space_after = Pt(4)
    if indent:
        p.paragraph_format.left_indent = Inches(0.3)
    run = p.add_run(text)
    run.bold = bold
    run.font.size = Pt(10.5)
    if colour:
        run.font.color.rgb = colour
    return p

def bullet(text, sub=False):
    style = 'List Bullet 2' if sub else 'List Bullet'
    try:
        p = doc.add_paragraph(text, style=style)
    except Exception:
        p = doc.add_paragraph(f"{'  • ' if sub else '• '}{text}")
    p.paragraph_format.space_after = Pt(2)
    p.paragraph_format.left_indent = Inches(0.5 if sub else 0.3)
    return p

def table_2col(rows, col1_width=2.2, col2_width=4.0):
    tbl = doc.add_table(rows=len(rows)+1, cols=2)
    tbl.style = 'Table Grid'
    hdr = tbl.rows[0].cells
    hdr[0].text = 'Parameter'
    hdr[1].text = 'Value / Description'
    for cell in hdr:
        for run in cell.paragraphs[0].runs:
            run.bold = True
            run.font.size = Pt(9)
        cell.width = Inches(col1_width if cell == hdr[0] else col2_width)
    for i, (k, v) in enumerate(rows, 1):
        r = tbl.rows[i].cells
        r[0].text = k
        r[1].text = v
        for cell in r:
            for run in cell.paragraphs[0].runs:
                run.font.size = Pt(9.5)
    doc.add_paragraph()  # spacer

def divider():
    p = doc.add_paragraph('─' * 72)
    p.paragraph_format.space_before = Pt(6)
    p.paragraph_format.space_after  = Pt(6)
    for run in p.runs:
        run.font.color.rgb = GREY
        run.font.size = Pt(8)

# ════════════════════════════════════════════════════════════════════
# TITLE
# ════════════════════════════════════════════════════════════════════
title = doc.add_heading('CryptoBot — Trading Strategy Document', 0)
title.alignment = WD_ALIGN_PARAGRAPH.CENTER
for run in title.runs:
    run.font.color.rgb = DARK
    run.font.size = Pt(20)

sub = doc.add_paragraph()
sub.alignment = WD_ALIGN_PARAGRAPH.CENTER
r = sub.add_run(f'Coinbase Advanced Trade  |  Mean Reversion  |  Updated {datetime.date.today().strftime("%d %b %Y")}')
r.font.color.rgb = GREY
r.font.size = Pt(10)
doc.add_paragraph()

# ════════════════════════════════════════════════════════════════════
# 1. OVERVIEW
# ════════════════════════════════════════════════════════════════════
heading('1. Overview')
para(
    'CryptoBot is an automated cryptocurrency trading bot that connects to the Coinbase '
    'Advanced Trade API. It employs a mean-reversion strategy: it looks for coins that '
    'have sold off significantly (RSI oversold) and shows early signs of recovery, then '
    'enters a long position and exits once the price normalises. The bot supports both '
    'a paper-trading simulation mode and a live-trading mode with real funds.'
)

# ════════════════════════════════════════════════════════════════════
# 2. CORE PHILOSOPHY
# ════════════════════════════════════════════════════════════════════
divider()
heading('2. Core Philosophy — Mean Reversion')
para(
    'The strategy is built on the statistical tendency for asset prices to revert toward '
    'their mean after extreme moves. When a coin drops sharply and becomes technically '
    'oversold, institutional and retail buyers tend to step in, causing a bounce.'
)
para('Key assumptions:', bold=True)
bullet('Short-term overselling creates a predictable recovery opportunity.')
bullet('RSI below 40 with a rising trajectory (RSI turning up) confirms the bounce is beginning.')
bullet('MACD histogram improvement adds optional confirmation but is not mandatory.')
bullet('Volume context helps distinguish genuine capitulation from continued selling.')

# ════════════════════════════════════════════════════════════════════
# 3. PAIR SELECTION — WATCHLIST ROTATION
# ════════════════════════════════════════════════════════════════════
divider()
heading('3. Pair Selection — Watchlist Rotation')
para(
    'Every 5 minutes the bot fetches all USDC-quoted spot pairs from Coinbase and builds '
    'two watchlists:'
)
para('Pinned Pairs (always monitored):', bold=True)
bullet('BTC-USDC, ETH-USDC, XRP-USDC, SOL-USDC')
bullet('Evaluated with the configured momentum strategy (combined / EMA crossover etc.)')

para('Mean Reversion Watchlist (rotated every 5 min):', bold=True)
bullet('Top 75 coins sorted by 24h % change, ascending (biggest losers first).')
bullet('Must be down at least −3% in 24 hours to qualify.')
bullet('Minimum 24h USD volume: $500,000 (configurable via MIN_VOLUME_24H).')
bullet('Coins priced below $0.0001 are excluded (dust/micro-cap filter).')
bullet('Geo-restricted pairs are permanently blocked after the first rejection.')

# ════════════════════════════════════════════════════════════════════
# 4. SIGNAL GENERATION
# ════════════════════════════════════════════════════════════════════
divider()
heading('4. Signal Generation')
heading('4.1 Timeframes', level=2)
table_2col([
    ('Primary candles',  '15-minute bars — 200 candles lookback (≈ 50 hours of context)'),
    ('Confirmation',     '5-minute bars — 60 candles lookback (≈ 5 hours)'),
    ('Entry gate',       '5-min chart must confirm bullish direction before a buy is placed'),
])

heading('4.2 Technical Indicators', level=2)
table_2col([
    ('RSI',          'Period 14.  Oversold threshold: 30.  Overbought threshold: 70.'),
    ('EMA Fast',     'Period 9  — short-term momentum'),
    ('EMA Slow',     'Period 21 — medium-term trend'),
    ('MACD',         'Fast 12 / Slow 26 / Signal 9'),
    ('ATR',          'Period 14 — used for stop-loss and trailing stop sizing'),
    ('Volume Ratio', 'Last completed candle volume ÷ 20-bar average'),
])

heading('4.3 Mean Reversion Entry Logic', level=2)
para('A BUY signal is generated when ALL of the following are true:')
bullet('RSI < 40  (coin is in oversold territory)')
bullet('RSI is rising  (current RSI > previous candle RSI — bounce has started)')
bullet('Optional boost: MACD histogram is improving (turning less negative or positive)')
bullet('Confidence score ≥ MIN_CONFIDENCE threshold (default 0.45)')
doc.add_paragraph()
para('Confidence formula:', bold=True)
para(
    'conf = min(1.0,  (0.45  +  depth × 0.35  +  macd_bonus × 0.15)  ×  vol_boost)',
    indent=True
)
bullet('depth = (40 − RSI) / 40   →   deeper oversold = higher confidence', sub=True)
bullet('macd_bonus = 0.15 if MACD histogram improving, else 0', sub=True)
bullet('vol_boost = min(volume_ratio / 1.5,  1.5)', sub=True)

heading('4.4 Exit Logic', level=2)
table_2col([
    ('Take profit (RSI)',  'RSI > 55 — price has normalised, exit with profit'),
    ('Stop deepening',     'RSI < 25 AND still falling — trade not working, cut loss'),
    ('ATR stop-loss',      'Price drops below entry − (ATR_STOP_MULTIPLIER × ATR)'),
    ('Trailing stop',      'Once profit exceeds 1%, trail at highest_price − (ATR_TRAIL_MULTIPLIER × ATR_at_entry)'),
    ('Manual close',       'Dashboard "Close" button — optionally pause pair for 1 hour'),
])

# ════════════════════════════════════════════════════════════════════
# 5. RISK MANAGEMENT
# ════════════════════════════════════════════════════════════════════
divider()
heading('5. Risk Management')

heading('5.1 Position Sizing', level=2)
table_2col([
    ('MAX_POSITION_PCT',  '10% of total portfolio per trade (e.g. $38 on a $381 account)'),
    ('MAX_POSITIONS',     '6 simultaneous open positions'),
    ('Quote currency',    'All trades in USDC'),
])

heading('5.2 Stop-Loss', level=2)
table_2col([
    ('ATR stop',          'entry − (ATR_STOP_MULTIPLIER × ATR)   default multiplier = 3.0'),
    ('Hard cap',          'Stop never placed more than MAX_STOP_PCT (5%) below entry'),
    ('Fallback',          'If ATR unavailable: entry × (1 − STOP_LOSS_PCT)  = 1% fixed stop'),
])

heading('5.3 Trailing Stop', level=2)
para(
    'The trailing stop only activates once the position is at least 1% in profit. '
    'It then ratchets up as price climbs and never moves down.'
)
table_2col([
    ('Formula',           'trail = highest_price − (ATR_TRAIL_MULTIPLIER × ATR_at_entry)'),
    ('ATR_TRAIL_MULTIPLIER', '2.5 (default) — wider trail gives more room to breathe'),
    ('Break-even floor',  'Trail is always ≥ entry price once 1% profit is reached'),
    ('Locked ATR',        'ATR is frozen at entry so trail tightens as volatility subsides'),
])

heading('5.4 Portfolio-Level Guards', level=2)
table_2col([
    ('Daily loss limit',  'MAX_DAILY_LOSS_PCT = 2% — no new positions if portfolio drops 2% in 24h'),
    ('Cooldown',          'COOLDOWN_HOURS = 3 — pair frozen for 3h after any losing exit'),
    ('Blackout window',   '00:00–02:00 UTC — no new entries (low-liquidity overnight hours)'),
    ('Geo-blocked pairs', 'Permanently skipped if Coinbase returns "account not available"'),
])

# ════════════════════════════════════════════════════════════════════
# 6. TRADE LIFECYCLE
# ════════════════════════════════════════════════════════════════════
divider()
heading('6. Trade Lifecycle')
steps = [
    ('1. Watchlist rotation',  'Every 5 min: fetch top 75 losing USDC pairs with ≥ $500k volume.'),
    ('2. Signal evaluation',   'Every 30 sec: compute RSI, EMA, MACD, ATR on 15-min candles.'),
    ('3. Entry filter',        'Confidence gate → 5-min confirmation → max-positions check → cooldown check → blackout check → drawdown check.'),
    ('4. Order placement',     'Market IOC buy order on Coinbase Advanced Trade API.'),
    ('5. Position tracking',   'Entry price, quantity, ATR-based stop, trailing stop saved to state.json.'),
    ('6. Exit monitoring',     'Every tick: check trailing stop, hard stop, take-profit RSI signal.'),
    ('7. Order fill',          'Market IOC sell using actual Coinbase account balance (avoids dust).'),
    ('8. Cooldown',            'If sell was at a loss → pair paused for COOLDOWN_HOURS.'),
    ('9. State persistence',   'Positions survive bot restarts via state.json.'),
]
table_2col(steps, col1_width=1.8, col2_width=4.4)

# ════════════════════════════════════════════════════════════════════
# 7. CONFIGURATION REFERENCE
# ════════════════════════════════════════════════════════════════════
divider()
heading('7. Configuration Reference (.env)')
table_2col([
    ('TRADING_MODE',         'paper | live'),
    ('STRATEGY',             'mean_reversion | combined | ema_crossover | rsi'),
    ('MAX_POSITION_PCT',     '0.10  (10% per trade)'),
    ('MAX_POSITIONS',        '6'),
    ('STOP_LOSS_PCT',        '0.01  (1% fallback if ATR unavailable)'),
    ('TAKE_PROFIT_PCT',      '0.05  (5% fixed TP — overridden by RSI exit in mean reversion)'),
    ('ATR_STOP_MULTIPLIER',  '3.0'),
    ('MAX_STOP_PCT',         '0.05  (5% hard cap on stop distance)'),
    ('ATR_TRAIL_MULTIPLIER', '2.5'),
    ('MIN_CONFIDENCE',       '0.45  (raise to 0.60–0.70 for stricter entry)'),
    ('MIN_VOLUME_24H',       '500000  (USD)'),
    ('COOLDOWN_HOURS',       '3'),
    ('MAX_DAILY_LOSS_PCT',   '0.02  (2%)'),
    ('POLL_INTERVAL',        '30  (seconds between ticks)'),
    ('PAPER_INITIAL_USD',    '10000'),
])

# ════════════════════════════════════════════════════════════════════
# 8. DASHBOARD
# ════════════════════════════════════════════════════════════════════
divider()
heading('8. Web Dashboard')
para('The bot serves a real-time dashboard at  http://localhost:8080  with:')
bullet('Portfolio equity chart (live P&L curve)')
bullet('5 stat cards: Portfolio Value, Realised P&L, Win Rate, Open Positions, Unrealised P&L')
bullet('Open position cards: entry, current price, trailing/fixed stop, take-profit, progress bar')
bullet('Manual close button with optional "Pause 1h" checkbox')
bullet('Trade history (up to 60 recent trades)')
bullet('Watchlist table: pair, price, 24h change, signal, RSI bar, EMA trend, volume, confidence')

# ════════════════════════════════════════════════════════════════════
# 9. KNOWN LIMITATIONS
# ════════════════════════════════════════════════════════════════════
divider()
heading('9. Known Limitations & Risks')
bullet('Market orders incur bid-ask spread slippage (typically 0.1–0.5% on liquid pairs).')
bullet('Mean reversion can fail in strong sustained downtrends — the coin may not recover.')
bullet('15-min candles may lag fast-moving markets; signals can appear after the best entry.')
bullet('Small-cap pairs have wider spreads and thinner order books — slippage is higher.')
bullet('The bot does not place limit orders — all fills are at market price.')
bullet('Geo-restricted pairs (e.g. KITE, W, MEGA, IRYS) are auto-detected and skipped.')

# ════════════════════════════════════════════════════════════════════
# FOOTER
# ════════════════════════════════════════════════════════════════════
divider()
footer = doc.add_paragraph()
footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
r = footer.add_run(f'Generated {datetime.datetime.utcnow().strftime("%Y-%m-%d %H:%M UTC")}  |  CryptoBot v2  |  Coinbase Advanced Trade API')
r.font.size = Pt(8)
r.font.color.rgb = GREY

# ── Save ────────────────────────────────────────────────────────────
out = r'C:\Users\bibsh\OneDrive\Documents\Claud\ETHTradingbot\TradingBot_Strategy.docx'
doc.save(out)
print(f'Saved → {out}')
