"""DhanHQ v2 option chain client.

The chain endpoint is capped at one unique request every 3 seconds, so the
throttle is not optional; exceeding it gets the client id blocked.
"""
import os
import time

import requests

from .auth import access_token

BASE = "https://api.dhan.co/v2"
_MIN_GAP = 3.05
_last = [0.0]


def _post(path, token, client_id, payload, timeout=15):
    wait = _MIN_GAP - (time.time() - _last[0])
    if wait > 0:
        time.sleep(wait)
    r = requests.post(f"{BASE}{path}", json=payload, timeout=timeout, headers={
        "access-token": token, "client-id": client_id,
        "Accept": "application/json", "Content-Type": "application/json"})
    _last[0] = time.time()
    if r.status_code == 429:
        raise RuntimeError("Dhan rate limit hit: option chain allows 1 request per 3 seconds")
    r.raise_for_status()
    body = r.json()
    if body.get("status") == "failure":
        raise RuntimeError(f"Dhan error: {body.get('remarks') or body}")
    return body["data"]


def credentials():
    cid = os.environ.get("DHAN_CLIENT_ID")
    if not cid:
        raise RuntimeError("set DHAN_CLIENT_ID in the environment")
    return access_token(), cid


def expiry_list(scrip, segment):
    token, cid = credentials()
    return _post("/optionchain/expirylist", token, cid,
                 {"UnderlyingScrip": int(scrip), "UnderlyingSeg": segment})


def option_chain(scrip, segment, expiry):
    token, cid = credentials()
    d = _post("/optionchain", token, cid,
              {"UnderlyingScrip": int(scrip), "UnderlyingSeg": segment, "Expiry": expiry})
    return d["oc"], float(d["last_price"])
