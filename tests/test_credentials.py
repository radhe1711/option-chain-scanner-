"""The in-dashboard credentials pane.

Credentials live in this process and nowhere else. These tests never touch the
real ~/.optionscan or ~/.dhan: both paths are redirected to a tmp_path first,
so a test cannot delete a real user's file.
"""
import os

import pytest

from optionscan import app as webapp
from optionscan import auth, dhan, settings

SECRET = "JBSWY3DPEHPK3PXP"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "USER_DIR", tmp_path / ".optionscan")
    monkeypatch.setattr(webapp, "LEGACY_FILES",
                        (tmp_path / ".optionscan" / ".env", tmp_path / ".dhan" / "token.json"))
    monkeypatch.setattr(webapp, "_HOST", "127.0.0.1")
    monkeypatch.chdir(tmp_path)          # keep settings.load_env off the repo .env
    for k in webapp.CRED_FIELDS:
        monkeypatch.delenv(k, raising=False)
    auth.forget()
    yield webapp.app.test_client()
    auth.forget()


def hdr(extra=None):
    h = {"X-Optionscan-Token": webapp._CSRF, "Content-Type": "application/json"}
    h.update(extra or {})
    return h


def test_page_carries_a_token_and_no_placeholder(client):
    body = client.get("/").data.decode("utf-8")
    assert "__CSRF__" not in body
    assert webapp._CSRF in body


@pytest.mark.parametrize("method,path", [
    ("get", "/api/credentials"),
    ("post", "/api/credentials"),
    ("post", "/api/credentials/test"),
])
def test_rejected_without_the_page_token(client, method, path):
    """A site the user has open must not be able to drive this endpoint."""
    r = getattr(client, method)(path, json={})
    assert r.status_code == 403
    assert "token" in r.get_json()["error"]


def test_rejected_when_not_bound_to_localhost(client, monkeypatch):
    monkeypatch.setattr(webapp, "_HOST", "0.0.0.0")
    r = client.get("/api/credentials", headers=hdr())
    assert r.status_code == 403
    assert "localhost" in r.get_json()["error"]


def test_status_reports_presence_only(client):
    d = client.get("/api/credentials", headers=hdr()).get_json()
    assert d["fields"] == {k: False for k in webapp.CRED_FIELDS}
    assert d["stored"] == "memory"
    assert d["token_held"] is False and d["legacy_files"] == []


def test_save_keeps_the_values_in_memory_and_never_echoes_them(client):
    r = client.post("/api/credentials", headers=hdr(), json={
        "DHAN_CLIENT_ID": "1000000001", "DHAN_PIN": "1234",
        "DHAN_TOTP_SECRET": SECRET})
    assert r.status_code == 200, r.data
    body = r.data.decode("utf-8")
    for secret in ("1234", SECRET):
        assert secret not in body, "a credential value came back to the browser"
    d = r.get_json()
    assert d["stored"] == "memory"
    assert d["fields"]["DHAN_CLIENT_ID"] and d["fields"]["DHAN_PIN"]
    assert os.environ["DHAN_PIN"] == "1234"      # live process picks it up, no restart


def test_saving_credentials_writes_no_file_at_all(client, tmp_path):
    """The whole point. A 24-hour token in a file is a dead token tomorrow and
    account access on the disk today."""
    client.post("/api/credentials", headers=hdr(), json={
        "DHAN_CLIENT_ID": "1000000001", "DHAN_PIN": "1234",
        "DHAN_TOTP_SECRET": SECRET, "DHAN_ACCESS_TOKEN": "tok"})
    written = [p for p in tmp_path.rglob("*") if p.is_file()]
    assert written == [], f"credentials reached the disk: {written}"


def test_forget_clears_everything_held(client):
    client.post("/api/credentials", headers=hdr(), json={
        "DHAN_CLIENT_ID": "1000000001", "DHAN_PIN": "1234", "DHAN_TOTP_SECRET": SECRET})
    auth.remember("live-token")
    d = client.post("/api/credentials/forget", headers=hdr(), json={}).get_json()
    assert d["fields"] == {k: False for k in webapp.CRED_FIELDS}
    assert d["token_held"] is False
    assert auth.held() == (False, 0.0)


def test_forget_deletes_what_an_older_version_wrote(client):
    env, tok = webapp.LEGACY_FILES
    for f in (env, tok):
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("DHAN_PIN=1234")
    d = client.post("/api/credentials/forget", headers=hdr(),
                    json={"delete_files": True}).get_json()
    assert sorted(d["deleted"]) == sorted([str(env), str(tok)])
    assert not env.exists() and not tok.exists()
    assert d["legacy_files"] == []


def test_blank_field_keeps_the_stored_value(client):
    client.post("/api/credentials", headers=hdr(), json={
        "DHAN_CLIENT_ID": "1000000001", "DHAN_PIN": "1234",
        "DHAN_TOTP_SECRET": SECRET})
    client.post("/api/credentials", headers=hdr(), json={"DHAN_PIN": "9999"})
    assert os.environ["DHAN_TOTP_SECRET"] == SECRET, "changing the PIN wiped the secret"
    assert os.environ["DHAN_PIN"] == "9999"


def test_save_drops_a_token_derived_from_the_previous_credentials(client):
    auth.remember("token-for-the-old-client", expires_at=1e12)
    client.post("/api/credentials", headers=hdr(), json={"DHAN_CLIENT_ID": "1000000002"})
    assert auth.held() == (False, 0.0), "token for the previous client id was kept"


def test_non_numeric_client_id_is_refused(client):
    r = client.post("/api/credentials", headers=hdr(), json={"DHAN_CLIENT_ID": "abc"})
    assert r.status_code == 400
    assert not os.environ.get("DHAN_CLIENT_ID")


def test_empty_save_is_refused(client):
    r = client.post("/api/credentials", headers=hdr(), json={})
    assert r.status_code == 400


def test_test_endpoint_reports_the_failure_instead_of_crashing(client):
    """No credentials are set, so this must come back as a 400 with a message.

    Before the SystemExit fix this killed the worker and returned nothing at all.
    """
    r = client.post("/api/credentials/test", headers=hdr(), json={})
    assert r.status_code == 400
    # The message has to tell the user what to do, not name an environment
    # variable they were never asked to set.
    assert "Credentials" in r.get_json()["error"]


def test_client_id_and_token_alone_are_enough(client, monkeypatch):
    """What the dialog promises: those two fields reach Dhan and nothing else is
    asked for. A token without the client id is refused at once, because Dhan
    would refuse it later with a less useful message."""
    r = client.post("/api/credentials", headers=hdr(), json={"DHAN_ACCESS_TOKEN": "tok"})
    assert r.status_code == 400 and "client id" in r.get_json()["error"]

    sent = {}
    monkeypatch.setattr(dhan, "_post", lambda path, token, cid, payload:
                        sent.update(token=token, cid=cid) or ["2026-12-29"])
    client.post("/api/credentials", headers=hdr(),
                json={"DHAN_CLIENT_ID": "1000000001", "DHAN_ACCESS_TOKEN": "tok"})
    r = client.post("/api/credentials/test", headers=hdr(), json={})
    assert r.status_code == 200, r.data
    assert sent == {"token": "tok", "cid": "1000000001"}


@pytest.mark.parametrize("reply,kept", [
    ('{"data":{"807":"Access token is expired"},"status":"failed"}', False),
    ('{"data":{"806":"Data APIs not Subscribed"},"status":"failed"}', True),
])
def test_a_refusal_shows_dhans_reason_and_drops_only_a_bad_token(client, monkeypatch,
                                                                 reply, kept):
    class Resp:
        status_code, text = 401, reply

    monkeypatch.setattr(dhan.requests, "post", lambda *a, **k: Resp())
    monkeypatch.setattr(dhan, "_MIN_GAP", 0)
    monkeypatch.setenv("DHAN_ACCESS_TOKEN", "tok")
    with pytest.raises(RuntimeError) as e:
        dhan._post("/optionchain/expirylist", "tok", "1", {})
    assert reply in str(e.value)
    assert bool(os.environ.get("DHAN_ACCESS_TOKEN")) is kept


def test_the_page_never_puts_a_css_variable_in_an_svg_attribute():
    """var() is not substituted inside SVG presentation attributes in any engine.

    The chart therefore has to read the palette out of the stylesheet and write
    real values; a var() that slips back into stroke=, fill= or font-family=
    paints the curve black on black, which no unit test would otherwise catch.
    """
    import re
    from optionscan import app as webapp
    page = webapp.UI.read_text(encoding="utf-8")
    assert not re.findall(r'(?:stroke|fill|font-family|opacity)="var\(', page)


class Reply:
    def __init__(self, status, text="", data=None):
        self.status_code, self.text, self.data = status, text, data

    def json(self):
        return {"data": self.data, "status": "success"}


def ask(expiry, token="t"):
    return dhan._post("/optionchain", token, "1", {"UnderlyingScrip": 13, "Expiry": expiry})


@pytest.fixture
def wire(monkeypatch):
    """Replies to hand out in order, and a log of what was sent."""
    replies, sent = [], []
    monkeypatch.setattr(dhan, "_recent", {})
    monkeypatch.setattr(dhan, "_MIN_GAP", 0.3)
    monkeypatch.setattr(dhan, "_REFUSED", 0.0)
    monkeypatch.setattr(dhan.requests, "post", lambda url, json, headers, **k: (
        sent.append((json["Expiry"], headers["access-token"])) or replies.pop(0)))
    return replies, sent


def test_no_request_waits_and_a_quick_repeat_reuses_the_answer(wire):
    """Dhan's limit is per asset and expiry. Waiting before every request made each
    scan six seconds slower than it had to be."""
    import time
    replies, sent = wire
    replies += [Reply(200, data="A"), Reply(200, data="B"), Reply(200, data="C"), Reply(200, data="D")]
    start = time.time()
    assert (ask("dec"), ask("jan"), ask("dec")) == ("A", "B", "A")
    assert ask("dec", token="new login") == "C", "an old login's answer was reused"
    assert time.time() - start < 0.2
    time.sleep(0.3)
    assert ask("dec") == "D", "a stale chain was reused"


def test_a_refusal_for_being_too_fast_is_tried_once_more(wire):
    replies, sent = wire
    replies += [Reply(429), Reply(200, data="A")]
    assert ask("dec") == "A" and len(sent) == 2
    replies += [Reply(429), Reply(429)]
    with pytest.raises(RuntimeError, match="too fast"):
        ask("jan")
    assert len(sent) == 4, "kept asking, which can get the account blocked"


def test_failures_name_the_cause(wire, monkeypatch):
    replies, _ = wire
    replies += [Reply(400, text='{"data":{"811":"Invalid Expiry Date"}}')]
    with pytest.raises(RuntimeError, match="Invalid Expiry Date"):
        ask("dec")

    def offline(*a, **k):
        raise dhan.requests.ConnectionError("no route")
    monkeypatch.setattr(dhan.requests, "post", offline)
    with pytest.raises(RuntimeError, match="internet connection"):
        ask("dec")


# --- a new token every 24 hours --------------------------------------------

def jwt(hours, tag="a"):
    import base64
    import json
    import time
    body = json.dumps({"iss": "dhan", "exp": int(time.time() + hours * 3600), "tag": tag}).encode()
    return "eyJhbGciOiJIUzUxMiJ9." + base64.urlsafe_b64encode(body).decode().rstrip("=") + ".c2ln"


@pytest.fixture
def dhan_login(client, monkeypatch):
    """Dhan's two token calls, answering from a list; the log says which were made."""
    log, replies = [], []

    def call(kind):
        def reply(url, **kw):
            log.append(kind)
            r = replies.pop(0)
            if isinstance(r, Exception):
                raise r
            return Reply(*r) if kind == "renew" else type("R", (Reply,), {
                "json": lambda self: {"accessToken": self.data} if self.data else {"message": self.text}})(*r)
        return reply
    monkeypatch.setattr(auth.requests, "get", call("renew"))
    monkeypatch.setattr(auth.requests, "post", call("login"))
    monkeypatch.setenv("DHAN_CLIENT_ID", "1000000001")
    return log, replies


def with_pin(monkeypatch):
    monkeypatch.setenv("DHAN_PIN", "123456")
    monkeypatch.setenv("DHAN_TOTP_SECRET", SECRET)


def test_a_pasted_token_is_renewed_before_it_runs_out(dhan_login, monkeypatch):
    log, replies = dhan_login
    fresh, new = jwt(20), jwt(24, "new")
    monkeypatch.setenv("DHAN_ACCESS_TOKEN", fresh)
    assert auth.access_token() == fresh and log == []       # 20 hours left: leave it be
    monkeypatch.setenv("DHAN_ACCESS_TOKEN", jwt(0.2))
    replies.append((200, '{"token":"%s","expiryTime":"x"}' % new))
    assert auth.access_token() == new
    assert auth.access_token() == new and log == ["renew"]
    assert 23 * 3600 < auth.held()[1] <= 24 * 3600


def test_a_failed_renewal_keeps_the_token_that_still_works(dhan_login, monkeypatch):
    log, replies = dhan_login
    old = jwt(0.2)
    monkeypatch.setenv("DHAN_ACCESS_TOKEN", old)
    replies.append((400, "no"))
    assert [auth.access_token() for _ in range(5)] == [old] * 5
    assert log == ["renew"], "asked again on every price refresh"


def test_the_pin_brings_a_new_token_after_the_old_one_has_died(dhan_login, monkeypatch):
    log, replies = dhan_login
    with_pin(monkeypatch)
    monkeypatch.setenv("DHAN_ACCESS_TOKEN", jwt(-3))
    new = jwt(24, "new")
    replies.append((200, "", new))
    assert auth.access_token() == new and auth.access_token() == new and log == ["login"]


def test_a_wrong_pin_is_never_sent_more_than_twice(dhan_login, monkeypatch):
    """The page asks every 5 seconds, and Dhan locks an account after a few wrong PINs."""
    log, replies = dhan_login
    with_pin(monkeypatch)
    replies += [(200, "Invalid Pin")] * 9
    clock = [1e9]
    monkeypatch.setattr(auth.time, "time", lambda: clock[0])
    for _ in range(500):
        with pytest.raises(RuntimeError, match="Invalid Pin"):
            auth.access_token()
        clock[0] += 5
    assert log == ["login"] * 2
    auth.forget()                                           # the user typed it again
    with pytest.raises(RuntimeError):
        auth.access_token()
    assert len(log) == 3


def test_a_network_failure_never_shows_the_pin(dhan_login, monkeypatch):
    log, replies = dhan_login
    with_pin(monkeypatch)
    replies.append(auth.requests.ConnectionError("Max retries: /app/generateAccessToken?pin=123456"))
    with pytest.raises(RuntimeError) as e:
        auth.access_token()
    assert "123456" not in str(e.value) and "could not reach Dhan" in str(e.value)


def test_a_late_refusal_of_the_old_token_does_not_drop_the_new_one(client, monkeypatch):
    monkeypatch.setenv("DHAN_ACCESS_TOKEN", "new")
    auth.invalidate("old")
    assert os.environ["DHAN_ACCESS_TOKEN"] == "new"
    auth.invalidate("new")
    assert "DHAN_ACCESS_TOKEN" not in os.environ
