"""Bulk Trade API Client — 단일 지갑, bulk-keychain SDK"""

import json
import math
import logging
import requests
from bulk_keychain import Keypair, Signer

log = logging.getLogger("bulkbot")


class BulkClient:
    def __init__(self, secret_b58: str, api_url: str):
        self.api_url = api_url.rstrip("/")
        self.kp = Keypair.from_base58(secret_b58)
        self.signer = Signer(self.kp)
        self.pubkey: str = self.kp.pubkey
        self._s = requests.Session()
        self._s.headers["Content-Type"] = "application/json"

    def _get(self, path: str, params=None):
        r = self._s.get(f"{self.api_url}/{path}", params=params, timeout=10)
        r.raise_for_status()
        return r.json()

    def _post(self, signed: dict):
        actions = signed.get("actions")
        if isinstance(actions, str):
            actions = json.loads(actions)
        payload = {
            "actions": actions,
            "nonce": signed["nonce"],
            "account": signed["account"],
            "signer": signed["signer"],
            "signature": signed["signature"],
        }
        r = self._s.post(f"{self.api_url}/order", json=payload, timeout=10)
        return r.json()

    # ── Public ──

    def stats(self):
        return self._get("stats")

    def exchange_info(self):
        return self._get("exchangeInfo")

    def account_info(self):
        r = self._s.post(
            f"{self.api_url}/account",
            json={"type": "fullAccount", "user": self.pubkey},
            timeout=10,
        )
        r.raise_for_status()
        return r.json()

    # ── Signed ──

    def faucet(self):
        return self._post(self.signer.sign_faucet())

    def set_leverage(self, symbol: str, leverage: int):
        return self._post(self.signer.sign_user_settings([(symbol, leverage)]))

    def market(self, symbol: str, is_buy: bool, size: float):
        return self._post(self.signer.sign({
            "type": "order",
            "symbol": symbol,
            "is_buy": is_buy,
            "price": 0,
            "size": float(size),
            "order_type": {"type": "market"},
        }))

    def limit(self, symbol: str, is_buy: bool, price: float, size: float, tif="GTC"):
        return self._post(self.signer.sign({
            "type": "order",
            "symbol": symbol,
            "is_buy": is_buy,
            "price": float(price),
            "size": float(size),
            "order_type": {"type": "limit", "tif": tif},
        }))

    def cancel_all(self, symbols=None):
        return self._post(self.signer.sign({
            "type": "cancel_all",
            "symbols": symbols or [],
        }))


def round_down(value: float, step: float) -> float:
    if step <= 0:
        return value
    return math.floor(value / step) * step


def round_to_tick(price: float, tick: float) -> float:
    if tick <= 0:
        return price
    return round(round(price / tick) * tick, 10)
