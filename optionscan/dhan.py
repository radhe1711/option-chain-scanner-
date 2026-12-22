"""DhanHQ v2 option chain client.

Dhan allows one request every 3 seconds for the SAME asset and expiry; different
ones can go together. Repeating one sooner is refused, and too often gets the client
id blocked, so a repeat waits its turn here.
"""
import os
import threading
import time

import requests

from . import auth
from .auth import access_token

BASE = "https://api.dhan.co/v2"
_MIN_GAP = 3.2
_free_at = {}                   # request -> when Dhan will take it again
_turn = threading.Lock()


def _post(path, token, client_id, payload, timeout=15):
    key = path, *payload.values()
    with _turn:
        start = max(time.time(), _free_at.get(key, 0.0))
        _free_at[key] = start + _MIN_GAP
    time.sleep(max(0.0, start - time.time()))
    r = requests.post(f"{BASE}{path}", json=payload, timeout=timeout, headers={
        "access-token": token, "client-id": client_id,
        "Accept": "application/json", "Content-Type": "application/json"})
    if r.status_code == 429:
        raise RuntimeError("Dhan is refusing requests because they came too fast. Wait a few "
                           "seconds and scan again")
    if r.status_code in (401, 403):
        # Several causes share this status, so Dhan's own reply is always shown.
        # A missing Data API subscription is not the token's fault: keep it.
        why = r.text.strip()[:300]
        if "subscribed" in why.lower():
            raise RuntimeError("Your Dhan account has no active Data API subscription, "
                               f"which the option chain needs. Dhan said: {why}")
        auth.invalidate()
        raise RuntimeError(
            f"Dhan rejected the login (HTTP {r.status_code}). Access tokens last 24 "
            "hours, so the usual cause is an old one: open Credentials and paste "
            f"today's token, and check the client id. Dhan said: {why}")
    r.raise_for_status()
    body = r.json()
    if body.get("status") == "failure":
        raise RuntimeError(f"Dhan error: {body.get('remarks') or body}")
    return body["data"]


def credentials():
    cid = os.environ.get("DHAN_CLIENT_ID")
    if not cid:
        raise RuntimeError(
            "No Dhan credentials yet. Open Credentials and enter your client id "
            "and today's access token, or tick 'Dry run, no broker' to try the "
            "scanner without an account.")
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
