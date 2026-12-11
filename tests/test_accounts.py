"""Login accounts, roles and what each role may do. Demo passwords below are public demo values from data/demo/accounts.csv."""
import logging

import pytest
from fastapi.testclient import TestClient

from app import accounts, data_import as di
from app.db import conn
from app.guardrails import gateway

PW = {"admin": "Admin#Demo2026", "approver1": "Approve#Demo2026", "alice": "Alice#Demo2026", "bob": "Bob#Demo2026"}


@pytest.fixture
def client(monkeypatch):
    from app import main
    monkeypatch.setenv("ALLOW_DEV_LOGIN", "0")
    return TestClient(main.app)


def login(c, user):
    r = c.post("/api/v1/auth/login", json={"username": user, "password": PW[user]})
    assert r.status_code == 200, r.text
    return r.json()


def H(c, user):
    return {"Authorization": "Bearer " + login(c, user)["token"]}


# ------------------------------------------------------------------ hashing
def test_hash_and_verify():
    h = accounts.hash_password("Secret#1234")
    assert h.startswith("pbkdf2_sha256$") and "Secret" not in h
    assert accounts.verify_password("Secret#1234", h)
    assert not accounts.verify_password("secret#1234", h)
    assert accounts.hash_password("Secret#1234") != h          # salted


@pytest.mark.parametrize("pw", ["short1", "allletters", "12345678", "password1", "admin123"])
def test_weak_passwords_refused(pw):
    assert accounts.password_problem(pw, "someone")


def test_password_equal_to_username_refused():
    assert accounts.password_problem("someone99", "someone99")


def test_demo_accounts_seeded():
    c = conn()
    names = {r["username"] for r in c.execute("SELECT username FROM accounts")}
    c.close()
    assert {"admin", "approver1", "alice", "bob", "carol", "dave"} <= names


# ------------------------------------------------------------------ login
def test_login_ok_and_no_hash_leak(client):
    d = login(client, "alice")
    assert d["role"] == "user" and d["customer_id"] == "user-alice"
    assert "password" not in str(d).lower() or "password_hash" not in d
    assert "pbkdf2" not in str(d)


def test_login_failures_are_generic(client):
    a = client.post("/api/v1/auth/login", json={"username": "alice", "password": "wrong"})
    b = client.post("/api/v1/auth/login", json={"username": "nobody", "password": "wrong"})
    assert a.status_code == b.status_code == 401 and a.json() == b.json()


def test_lockout_after_repeated_failures(client):
    for _ in range(accounts.MAX_FAILS):
        client.post("/api/v1/auth/login", json={"username": "bob", "password": "bad"})
    r = client.post("/api/v1/auth/login", json={"username": "bob", "password": PW["bob"]})
    assert r.status_code == 401                                   # even the right password is refused while locked
    gateway._hits.clear()
    adm = H(client, "admin")
    assert client.post("/api/v1/admin/accounts/bob/unlock", headers=adm).status_code == 200
    assert client.post("/api/v1/auth/login", json={"username": "bob", "password": PW["bob"]}).status_code == 200


def test_disabled_account_token_rejected_immediately(client):
    h = H(client, "bob")
    assert client.post("/api/v1/chat", json={"message": "Where is my order?"}, headers=h).status_code == 200
    assert client.post("/api/v1/admin/accounts/bob/active", json={"active": False}, headers=H(client, "admin")).status_code == 200
    assert client.post("/api/v1/chat", json={"message": "hi"}, headers=h).status_code == 401
    assert client.post("/api/v1/auth/login", json={"username": "bob", "password": PW["bob"]}).status_code == 401


def test_dev_token_disabled_by_default(client):
    dev = {"Authorization": "Bearer " + gateway.issue_token("user-alice", "customer")}
    assert client.get("/api/v1/auth/me", headers=dev).status_code == 401


def test_bad_token(client):
    assert client.get("/api/v1/auth/me", headers={"Authorization": "Bearer junk"}).status_code == 401
    assert client.get("/api/v1/auth/me").status_code == 401


# ------------------------------------------------------------------ role matrix
def test_user_role_limits(client):
    h = H(client, "alice")
    assert client.post("/api/v1/chat", json={"message": "Where is my order?"}, headers=h).status_code == 200
    assert client.post("/api/v1/chat", json={"message": "hi", "act_as": "user-bob"}, headers=h).status_code == 403
    for path in ("/api/v1/customers", "/api/v1/refunds/pending", "/api/v1/admin/accounts", "/api/v1/admin/users"):
        assert client.get(path, headers=h).status_code == 403, path


def test_approver_role(client):
    h = H(client, "approver1")
    assert client.get("/api/v1/customers", headers=h).status_code == 200
    assert client.get("/api/v1/refunds/pending", headers=h).status_code == 200
    r = client.post("/api/v1/chat", json={"message": "Where is my order?", "act_as": "user-bob"}, headers=h)
    assert r.status_code == 200
    assert client.post("/api/v1/chat", json={"message": "hi", "act_as": "ghost"}, headers=h).status_code == 404
    assert client.post("/api/v1/chat", json={"message": "hi"}, headers=h).status_code == 400   # must pick a customer
    for path in ("/api/v1/admin/accounts", "/api/v1/admin/users", "/api/v1/admin/orders", "/api/v1/admin/inventory"):
        assert client.get(path, headers=h).status_code == 403, path
    assert client.post("/api/v1/admin/import", json={"kind": "users", "csv_text": "x"}, headers=h).status_code == 403


def test_admin_role(client):
    h = H(client, "admin")
    for path in ("/api/v1/customers", "/api/v1/refunds/pending", "/api/v1/admin/accounts", "/api/v1/admin/users"):
        assert client.get(path, headers=h).status_code == 200, path
    assert client.post("/api/v1/chat", json={"message": "Where is my order?", "act_as": "user-alice"}, headers=h).status_code == 200


def test_accounts_list_has_no_hashes(client):
    rows = client.get("/api/v1/admin/accounts", headers=H(client, "admin")).json()
    assert rows and all("password" not in k for r in rows for k in r) and "pbkdf2" not in str(rows)


def test_admin_cannot_disable_self_or_last_admin(client):
    h = H(client, "admin")
    assert client.post("/api/v1/admin/accounts/admin/active", json={"active": False}, headers=h).status_code == 400


def test_admin_can_decide_refund_and_decider_recorded(client):
    c = conn()
    c.execute("INSERT INTO refunds(order_id,user_id,amount,status) VALUES('ORD-X','user-alice',99,'PENDING_HITL')")
    c.commit()
    rid = c.execute("SELECT id FROM refunds WHERE order_id='ORD-X'").fetchone()[0]
    c.close()
    assert client.post(f"/api/v1/refunds/{rid}/decision", json={"approve": True}, headers=H(client, "alice")).status_code == 403
    assert client.post(f"/api/v1/refunds/{rid}/decision", json={"approve": True}, headers=H(client, "approver1")).status_code == 200
    c = conn()
    row = c.execute("SELECT status, decided_by FROM refunds WHERE id=?", (rid,)).fetchone()
    c.close()
    assert row["status"] == "APPROVED" and row["decided_by"] == "approver1"


# ------------------------------------------------------------------ password change / reset
def test_change_password(client):
    h = H(client, "alice")
    assert client.post("/api/v1/auth/change-password", json={"old_password": "nope", "new_password": "Newpass#2026"}, headers=h).status_code == 400
    assert client.post("/api/v1/auth/change-password", json={"old_password": PW["alice"], "new_password": "weak"}, headers=h).status_code == 400
    assert client.post("/api/v1/auth/change-password", json={"old_password": PW["alice"], "new_password": "Newpass#2026"}, headers=h).status_code == 200
    assert client.post("/api/v1/auth/login", json={"username": "alice", "password": PW["alice"]}).status_code == 401
    assert client.post("/api/v1/auth/login", json={"username": "alice", "password": "Newpass#2026"}).status_code == 200


def test_admin_reset_password(client):
    assert client.post("/api/v1/admin/accounts/alice/password", json={"password": "Reset#Pass2026"}, headers=H(client, "admin")).status_code == 200
    assert client.post("/api/v1/auth/login", json={"username": "alice", "password": "Reset#Pass2026"}).status_code == 200


# ------------------------------------------------------------------ accounts CSV import
HDR = "username,display_name,role,customer_id,password\n"


def imp(rows, **kw):
    return di.import_csv("accounts", HDR + rows, **kw)


def test_import_good_accounts_and_login(client):
    rep = imp("zed,Zed,user,user-alice,Zed#Pass2026\nboss,Boss,admin,,Boss#Pass2026\n")
    assert rep["committed"] and rep["added"] == 2 and not rep["errors"]
    assert client.post("/api/v1/auth/login", json={"username": "zed", "password": "Zed#Pass2026"}).status_code == 200


@pytest.mark.parametrize("row", [
    "x1,X,superuser,,Good#Pass2026",            # bad role
    "x2,X,user,,Good#Pass2026",                 # user needs customer
    "x3,X,user,user-ghost,Good#Pass2026",       # unknown customer
    "x4,X,approver,user-alice,Good#Pass2026",   # approver must not have customer
    "x5,X,admin,,",                             # no password
    "x6,X,admin,,weak",                         # weak password
    "Bad Name,X,admin,,Good#Pass2026",          # bad username
])
def test_import_rejects_bad_rows(row):
    rep = imp(row + "\n")
    assert rep["errors"] and not rep["committed"]


def test_import_dry_run_saves_nothing():
    rep = imp("dry,Dry,admin,,Dry#Pass2026\n", dry_run=True)
    assert not rep["errors"] and not rep["committed"]
    assert accounts.get_account("dry") is None


def test_cannot_demote_last_admin_by_import():
    c = conn()
    c.execute("UPDATE accounts SET active=0 WHERE role='admin' AND username!='admin'")
    c.commit()
    c.close()
    rep = imp("admin,Admin,approver,,Admin#Demo2026\n")
    assert rep["errors"]
    assert accounts.get_account("admin")["role"] == "admin"


def test_passwords_never_logged_or_echoed(caplog):
    caplog.set_level(logging.DEBUG)
    rep = imp("quiet,Quiet,admin,,Quiet#Pass2026\n")
    assert "Quiet#Pass2026" not in str(rep) and "Quiet#Pass2026" not in caplog.text


def test_login_log_never_contains_password(client, caplog):
    caplog.set_level(logging.DEBUG)
    client.post("/api/v1/auth/login", json={"username": "alice", "password": "Super#Secret123"})
    client.post("/api/v1/auth/login", json={"username": "Super#Secret123", "password": "x"})   # password pasted as username
    assert "Super#Secret123" not in caplog.text
