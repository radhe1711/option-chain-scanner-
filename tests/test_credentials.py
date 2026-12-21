"""The in-dashboard credentials pane.

These tests never touch the real ~/.optionscan or ~/.dhan: both paths are
redirected to a tmp_path first. A test that wrote to the real ones could delete
a working token cache.
"""
import os
import pathlib

import pytest

from optionscan import app as webapp
from optionscan import auth, settings

SECRET = "JBSWY3DPEHPK3PXP"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "USER_DIR", tmp_path / ".optionscan")
    monkeypatch.setattr(auth, "CACHE", tmp_path / ".dhan" / "token.json")
    monkeypatch.setattr(webapp, "_HOST", "127.0.0.1")
    monkeypatch.chdir(tmp_path)          # keep settings.load_env off the repo .env
    for k in webapp.CRED_FIELDS:
        monkeypatch.delenv(k, raising=False)
    return webapp.app.test_client()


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
    assert not d["env_file_exists"]


def test_save_writes_a_private_file_and_never_echoes_values(client):
    r = client.post("/api/credentials", headers=hdr(), json={
        "DHAN_CLIENT_ID": "1000000001", "DHAN_PIN": "1234",
        "DHAN_TOTP_SECRET": SECRET})
    assert r.status_code == 200, r.data
    body = r.data.decode("utf-8")
    for secret in ("1234", SECRET):
        assert secret not in body, "a credential value came back to the browser"
    d = r.get_json()
    written = pathlib.Path(d["saved"]).read_text(encoding="utf-8")
    assert f"DHAN_TOTP_SECRET={SECRET}" in written
    assert d["fields"]["DHAN_CLIENT_ID"] and d["fields"]["DHAN_PIN"]
    assert os.environ["DHAN_PIN"] == "1234"      # live process picks it up, no restart


def test_blank_field_keeps_the_stored_value(client):
    client.post("/api/credentials", headers=hdr(), json={
        "DHAN_CLIENT_ID": "1000000001", "DHAN_PIN": "1234",
        "DHAN_TOTP_SECRET": SECRET})
    client.post("/api/credentials", headers=hdr(), json={"DHAN_PIN": "9999"})
    assert os.environ["DHAN_TOTP_SECRET"] == SECRET, "changing the PIN wiped the secret"
    assert os.environ["DHAN_PIN"] == "9999"


def test_save_clears_a_stale_token_cache(client):
    auth.CACHE.parent.mkdir(parents=True, exist_ok=True)
    auth.CACHE.write_text('{"access_token": "old", "expires_at": 1e12}')
    client.post("/api/credentials", headers=hdr(), json={"DHAN_CLIENT_ID": "1000000002"})
    assert not auth.CACHE.exists(), "token for the previous client id was kept"


def test_non_numeric_client_id_is_refused(client):
    r = client.post("/api/credentials", headers=hdr(), json={"DHAN_CLIENT_ID": "abc"})
    assert r.status_code == 400
    assert not (settings.USER_DIR / ".env").exists()


def test_empty_save_is_refused(client):
    r = client.post("/api/credentials", headers=hdr(), json={})
    assert r.status_code == 400


def test_test_endpoint_reports_the_failure_instead_of_crashing(client):
    """No credentials are set, so this must come back as a 400 with a message.

    Before the SystemExit fix this killed the worker and returned nothing at all.
    """
    r = client.post("/api/credentials/test", headers=hdr(), json={})
    assert r.status_code == 400
    assert "DHAN_CLIENT_ID" in r.get_json()["error"]
