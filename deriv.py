"""Small client for the Deriv API (Options account). Pure Python, runs on Linux."""
import json
import os
import time

import requests
import websocket    # pip install websocket-client

REST = "https://api.derivws.com/trading/v1/options"
PUBLIC_WS = "wss://api.derivws.com/trading/v1/options/ws/public"   # prices, no login


class DerivError(Exception):
    pass


def load_env(path=".env"):
    """Reads KEY=value lines from .env (real environment variables win)."""
    if os.path.exists(path):
        with open(path) as f:
            for line in f:
                if "=" in line and not line.lstrip().startswith("#"):
                    key, value = line.strip().split("=", 1)
                    os.environ.setdefault(key.strip(), value.strip())


class Deriv:
    def __init__(self):
        load_env()
        try:
            self.headers = {"Authorization": f"Bearer {os.environ['DERIV_TOKEN']}",
                            "Deriv-App-ID": os.environ["DERIV_APP_ID"]}
        except KeyError as missing:
            raise SystemExit(f"Add {missing} to your .env file.")
        self.account_type = "real" if os.environ.get("DERIV_REAL") == "yes" else "demo"
        self.ws = None
        self.req_id = 0
        self.account = None

    def _rest(self, method, path):
        r = requests.request(method, REST + path, headers=self.headers, timeout=20)
        if not r.ok:
            raise DerivError(f"{path} -> HTTP {r.status_code}: {r.text[:300]}")
        return r.json()["data"]

    def connect(self):
        self.close()
        accounts = [a for a in self._rest("GET", "/accounts")
                    if a["account_type"] == self.account_type and a["status"] == "active"]
        if not accounts:
            raise DerivError(f"No active {self.account_type} Options account found.")
        self.account = accounts[0]
        otp = self._rest("POST", f"/accounts/{self.account['account_id']}/otp")
        self.ws = websocket.create_connection(otp["url"], timeout=30)

    def close(self):
        if self.ws:
            try:
                self.ws.close()
            except Exception:
                pass
        self.ws = None

    def call(self, request: dict) -> dict:
        self.req_id += 1
        self.ws.send(json.dumps({**request, "req_id": self.req_id}))
        while True:
            reply = json.loads(self.ws.recv())
            if reply.get("req_id") != self.req_id:
                continue
            if "error" in reply:
                raise DerivError(f"{reply['error'].get('code')}: {reply['error'].get('message')}")
            return reply

    # ---- market data ----
    def candles(self, symbol, start, end, granularity=300):
        """All candles from start to end; asks in blocks because one reply holds 1000."""
        found, t, end = {}, int(start), int(end)
        while t <= end:
            stop = min(t + 900 * granularity - 1, end)
            for c in self._candle_block(symbol, t, stop, granularity):
                found[c["time"]] = c
            t = stop + 1
        return [found[k] for k in sorted(found)]

    def _candle_block(self, symbol, start, end, granularity, attempts=6):
        """One price request, retried with a growing pause if Deriv or the network fails."""
        for attempt in range(1, attempts + 1):
            try:
                return self._candle_request(symbol, start, end, granularity)
            except (DerivError, OSError, websocket.WebSocketException, ValueError) as e:
                temporary = not isinstance(e, DerivError) or \
                    str(e).startswith(("RequestTimeout", "RateLimit"))
                if not temporary or attempt == attempts:
                    raise
                wait = 5 * attempt
                print(f"Price request failed ({e}). Retry {attempt} in {wait}s...")
                time.sleep(wait)

    def _candle_request(self, symbol, start, end, granularity):
        ws = websocket.create_connection(PUBLIC_WS, timeout=30)
        try:
            ws.send(json.dumps({"ticks_history": symbol, "style": "candles",
                                "granularity": granularity, "start": int(start),
                                "end": str(int(end)), "count": 1000}))
            reply = json.loads(ws.recv())
        finally:
            ws.close()
        if "error" in reply:
            raise DerivError(f"{reply['error'].get('code')}: {reply['error'].get('message')}")
        return [{"time": int(c["epoch"]), "open": float(c["open"]), "high": float(c["high"]),
                 "low": float(c["low"]), "close": float(c["close"]), "spread": 0.0}
                for c in reply.get("candles", [])]

    def multipliers(self, symbol):
        """Multiplier choices offered for this symbol ([] if not offered)."""
        reply = self.call({"contracts_for": symbol})
        for item in reply["contracts_for"]["available"]:
            if item["contract_type"] == "MULTUP" and item.get("multiplier_range"):
                return sorted(float(m) for m in item["multiplier_range"])
        return []

    def proposal(self, symbol, contract_type, stake, multiplier, limit_order=None):
        request = {"proposal": 1, "underlying_symbol": symbol,
                   "contract_type": contract_type, "amount": round(stake, 2),
                   "basis": "stake", "currency": self.account["currency"],
                   "multiplier": multiplier}
        if limit_order:
            request["limit_order"] = limit_order
        return self.call(request)["proposal"]

    def buy(self, proposal_id, price):
        return self.call({"buy": proposal_id, "price": round(price, 2)})["buy"]

    def open_contract(self, contract_id):
        reply = self.call({"proposal_open_contract": 1, "contract_id": contract_id})
        return reply["proposal_open_contract"]

    # ---- account ----
    def balance(self):
        return float(self.call({"balance": 1})["balance"]["balance"])

    def open_positions(self):
        return self.call({"portfolio": 1})["portfolio"]["contracts"]

    def closed_since(self, epoch):
        reply = self.call({"profit_table": 1, "date_from": str(int(epoch)), "limit": 100})
        return reply["profit_table"].get("transactions", [])
