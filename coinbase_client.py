"""
Coinbase Advanced Trade REST API client.
Uses JWT (ES256) authentication as required by the current API.
Docs: https://docs.cdp.coinbase.com/advanced-trade/docs/welcome
"""

import os
import time
import uuid
import json
import logging
from typing import Any
from datetime import datetime, timezone

import requests
import jwt
from cryptography.hazmat.primitives.serialization import load_pem_private_key

from config import config

logger = logging.getLogger(__name__)


class CoinbaseClient:
    BASE = config.CB_API_URL

    def __init__(self) -> None:
        self._session = requests.Session()
        self._session.headers.update({"Content-Type": "application/json"})
        self._private_key = None
        if not config.IS_PAPER:
            self._load_key()

    # ------------------------------------------------------------------
    # Auth
    # ------------------------------------------------------------------

    def _load_key(self) -> None:
        key_bytes = config.PRIVATE_KEY.encode("utf-8")
        self._private_key = load_pem_private_key(key_bytes, password=None)

    def _build_jwt(self, method: str, path: str) -> str:
        uri = f"{method} api.coinbase.com{path}"
        now = int(time.time())
        payload = {
            "sub": config.API_KEY_NAME,
            "iss": "cdp",
            "nbf": now,
            "exp": now + 120,
            "uri": uri,
        }
        token = jwt.encode(
            payload,
            self._private_key,
            algorithm="ES256",
            headers={"kid": config.API_KEY_NAME, "nonce": uuid.uuid4().hex},
        )
        return token

    def _headers(self, method: str, path: str) -> dict[str, str]:
        token = self._build_jwt(method, path)
        return {"Authorization": f"Bearer {token}"}

    # ------------------------------------------------------------------
    # HTTP helpers
    # ------------------------------------------------------------------

    def _get(self, path: str, params: dict | None = None) -> dict:
        url = self.BASE + path
        headers = self._headers("GET", path) if not config.IS_PAPER else {}
        resp = self._session.get(url, headers=headers, params=params, timeout=10)
        resp.raise_for_status()
        return resp.json()

    def _post(self, path: str, body: dict) -> dict:
        url = self.BASE + path
        headers = self._headers("POST", path)
        resp = self._session.post(url, headers=headers, json=body, timeout=10)
        if not resp.ok:
            try:
                detail = resp.json()
            except Exception:
                detail = {"message": resp.text}
            logger.error("POST %s failed %s: %s", path, resp.status_code, detail)
            cb_msg = detail.get("message", "") if isinstance(detail, dict) else str(detail)
            raise requests.HTTPError(
                f"{resp.status_code} {cb_msg}",
                response=resp,
            )
        return resp.json()

    # ------------------------------------------------------------------
    # Market data (public endpoints – no auth needed)
    # ------------------------------------------------------------------

    def get_candles(
        self,
        product_id: str,
        granularity: str,
        start: int,
        end: int,
    ) -> list[dict]:
        """Return OHLCV candles for a product."""
        path = f"/api/v3/brokerage/market/products/{product_id}/candles"
        data = self._get(path, params={"granularity": granularity, "start": start, "end": end})
        return data.get("candles", [])

    def get_product(self, product_id: str) -> dict:
        path = f"/api/v3/brokerage/market/products/{product_id}"
        return self._get(path)

    def get_current_price(self, product_id: str) -> float:
        """Use the public market ticker — no auth required."""
        path = f"/api/v3/brokerage/market/products/{product_id}/ticker"
        data = self._get(path, params={"limit": 1})
        best_bid = data.get("best_bid")
        best_ask = data.get("best_ask")
        if best_bid and best_ask:
            return (float(best_bid) + float(best_ask)) / 2
        # Fallback: last trade price
        trades = data.get("trades", [])
        if trades:
            return float(trades[0]["price"])
        raise ValueError(f"No price data for {product_id}")

    def get_watchlist(self, n: int = 20, quote: str = "USDC", mode: str = "losers") -> list[dict]:
        """Return top-n coins by 24h % change.
        mode='losers'  → biggest losers first (mean reversion)
        mode='gainers' → biggest gainers first (momentum)
        """
        path = "/api/v3/brokerage/market/products"
        data = self._get(path, params={"product_type": "SPOT", "limit": 500})
        products = data.get("products", [])
        eligible = []
        for p in products:
            if not p["product_id"].endswith(f"-{quote}"):
                continue
            if p.get("is_disabled") or p.get("trading_disabled"):
                continue
            try:
                pct = float(p.get("price_percentage_change_24h", ""))
                price = float(p.get("price", 0))
                volume = float(p.get("volume_24h", 0))
            except (ValueError, TypeError):
                continue
            if price < 0.0001:  # skip micro-price tokens
                continue
            eligible.append({
                "product_id": p["product_id"],
                "pct_change_24h": pct,
                "price": price,
                "volume_24h": volume,
                "bucket": mode,
            })
        # Minimum volume filter
        eligible = [e for e in eligible if e["volume_24h"] >= config.MIN_VOLUME_24H]
        if mode == "losers":
            # Only coins that are actually down (at least MIN_LOSER_PCT%)
            min_loss = float(os.getenv("MIN_LOSER_PCT", "-3.0"))
            eligible = [e for e in eligible if e["pct_change_24h"] <= min_loss]
            eligible.sort(key=lambda x: x["pct_change_24h"])  # most negative first
        else:
            eligible.sort(key=lambda x: x["pct_change_24h"], reverse=True)
        return eligible[:n]

    # ------------------------------------------------------------------
    # Account / portfolio (authenticated)
    # ------------------------------------------------------------------

    def get_accounts(self) -> list[dict]:
        """Fetch all accounts, following pagination cursors."""
        accounts = []
        cursor = None
        while True:
            params = {"limit": 250}
            if cursor:
                params["cursor"] = cursor
            data = self._get("/api/v3/brokerage/accounts", params=params)
            accounts.extend(data.get("accounts", []))
            cursor = data.get("cursor")
            if not cursor or not data.get("has_next"):
                break
        return accounts

    def get_portfolio_value(self) -> dict[str, float]:
        """Return {currency: balance} mapping."""
        accounts = self.get_accounts()
        return {
            acc["currency"]: float(acc["available_balance"]["value"])
            for acc in accounts
            if float(acc["available_balance"]["value"]) > 0
        }

    # ------------------------------------------------------------------
    # Orders (authenticated)
    # ------------------------------------------------------------------

    def market_buy(self, product_id: str, quote_size: float) -> dict:
        """Buy using a fixed USD (quote) amount."""
        body = {
            "client_order_id": uuid.uuid4().hex,
            "product_id": product_id,
            "side": "BUY",
            "order_configuration": {
                "market_market_ioc": {
                    "quote_size": f"{quote_size:.2f}",
                }
            },
        }
        return self._post("/api/v3/brokerage/orders", body)

    def market_sell(self, product_id: str, base_size: float) -> dict:
        """Sell a fixed amount of the base asset."""
        body = {
            "client_order_id": uuid.uuid4().hex,
            "product_id": product_id,
            "side": "SELL",
            "order_configuration": {
                "market_market_ioc": {
                    "base_size": f"{base_size:.8f}",
                }
            },
        }
        return self._post("/api/v3/brokerage/orders", body)

    def get_order(self, order_id: str) -> dict:
        return self._get(f"/api/v3/brokerage/orders/historical/{order_id}")

    def list_open_orders(self, product_id: str | None = None) -> list[dict]:
        params = {"order_status": "OPEN"}
        if product_id:
            params["product_id"] = product_id
        data = self._get("/api/v3/brokerage/orders/historical/batch", params=params)
        return data.get("orders", [])
