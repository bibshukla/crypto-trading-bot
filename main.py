"""
Entry point for the ETH/BTC Coinbase trading bot.

Usage:
    python main.py                  # run with settings from .env
    python main.py --paper          # force paper mode
    python main.py --strategy rsi   # override strategy
    python main.py --pairs ETH-USD  # only trade ETH
"""

import argparse
import logging
import signal
import sys

from colorama import Fore, Style, init as colorama_init

colorama_init(autoreset=True)


def setup_logging(verbose: bool) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    fmt = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
    logging.basicConfig(level=level, format=fmt, datefmt="%H:%M:%S")
    # Quiet noisy third-party loggers
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    logging.getLogger("requests").setLevel(logging.WARNING)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="ETH/BTC Coinbase Advanced Trade Bot",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python main.py                         # paper mode, combined strategy
  python main.py --paper --strategy rsi  # RSI-only paper trading
  python main.py --live                  # REAL money (requires API keys in .env)
  python main.py --pairs BTC-USD         # only trade BTC
  python main.py --interval 30           # poll every 30 seconds
        """,
    )
    parser.add_argument("--paper", action="store_true", help="Force paper trading mode")
    parser.add_argument("--live", action="store_true", help="Enable live trading (requires API keys)")
    parser.add_argument(
        "--strategy",
        choices=["ema_crossover", "rsi", "combined"],
        help="Override strategy from .env",
    )
    parser.add_argument(
        "--pairs",
        help="Comma-separated trading pairs, e.g. ETH-USD,BTC-USD",
    )
    parser.add_argument("--interval", type=int, help="Poll interval in seconds")
    parser.add_argument("--verbose", "-v", action="store_true", help="Debug logging")
    return parser.parse_args()


def apply_overrides(args: argparse.Namespace) -> None:
    from config import config

    if args.paper:
        config.TRADING_MODE = "paper"
        config.IS_PAPER = True
    elif args.live:
        config.TRADING_MODE = "live"
        config.IS_PAPER = False

    if args.strategy:
        config.STRATEGY = args.strategy

    if args.pairs:
        config.TRADING_PAIRS = [p.strip() for p in args.pairs.split(",")]

    if args.interval:
        config.POLL_INTERVAL = args.interval


def main() -> None:
    args = parse_args()
    setup_logging(args.verbose)
    apply_overrides(args)

    from config import config

    try:
        config.validate()
    except ValueError as exc:
        print(f"\n{Fore.RED}Configuration error: {exc}{Style.RESET_ALL}\n")
        sys.exit(1)

    if not config.IS_PAPER:
        print(f"\n{Fore.RED}{'!'*60}")
        print("  WARNING: LIVE TRADING MODE")
        print("  Real money will be used. Press Ctrl+C within 5 seconds to abort.")
        print(f"{'!'*60}{Style.RESET_ALL}\n")
        import time
        try:
            time.sleep(5)
        except KeyboardInterrupt:
            print("\nAborted.")
            sys.exit(0)

    from bot import TradingBot

    bot = TradingBot()

    def _shutdown(signum, frame):
        print(f"\n{Fore.YELLOW}Received signal {signum}, shutting down...{Style.RESET_ALL}")
        bot.stop()
        sys.exit(0)

    signal.signal(signal.SIGINT, _shutdown)
    signal.signal(signal.SIGTERM, _shutdown)

    try:
        bot.run()
    except KeyboardInterrupt:
        bot.stop()


if __name__ == "__main__":
    main()
