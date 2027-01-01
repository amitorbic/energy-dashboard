"""Broker and customer portal logins stay inside their own portal's API.

Every address of the real app is asked with every kind of login. Only the shared
sign-in check runs: the request stops there, so no page code and no database is
touched. Run from api/: pytest tests/test_portal_logins.py -v
"""

import asyncio

import pytest
from fastapi import HTTPException, Request
from fastapi.routing import APIRoute
from fastapi.security import HTTPAuthorizationCredentials

import main
from middleware.auth import require_auth
from utils.jwt_util import create_token

# Reached without a login, or (the email pipeline) with its own key.
OPEN = {("POST", "/api/auth/login"), ("GET", "/health"), ("POST", "/api/consumer/auth/login"),
        ("POST", "/api/broker/auth/login"), ("POST", "/api/broker/auth/forgot-password"),
        ("POST", "/api/email-replies/queue")}

# The claims each portal's sign-in puts in (controllers/broker_auth.py, routers/consumer.py).
BROKER = {"broker_id": "B1"}
CUSTOMER = {}
PORTALS = [("/api/broker/", BROKER), ("/api/broker/", {"broker_id": None}), ("/api/consumer/", CUSTOMER)]


def _calls(dependant):
    for d in dependant.dependencies:
        yield d.call
        yield from _calls(d)


ROUTES = [(m, r.path, r) for r in main.app.routes if isinstance(r, APIRoute) for m in r.methods]


def _status(path, role, claims, rep_id=None, host=b"localhost", method="GET"):
    creds = HTTPAuthorizationCredentials(scheme="Bearer", credentials=create_token(
        7, "p", role, "p@test.com", rep_id=rep_id, extra_claims=claims))
    req = Request({"type": "http", "method": method, "scheme": "http", "path": path, "root_path": "",
                   "query_string": b"", "headers": [(b"host", host)], "server": ("localhost", 80)})
    try:
        asyncio.run(require_auth(req, creds))
        return 200
    except HTTPException as e:
        return e.status_code


def test_every_address_runs_the_shared_check():
    assert len(ROUTES) > 400
    missing = [(m, p) for m, p, r in ROUTES if require_auth not in _calls(r.dependant) and (m, p) not in OPEN]
    assert missing == []


@pytest.mark.parametrize("role", ["1", "2", "admin"])
@pytest.mark.parametrize("home,claims", PORTALS)
def test_portal_login_reaches_only_its_own_portal(home, claims, role):
    wrong = [p for p in {p for _, p, _ in ROUTES} if (_status(p, role, claims) == 200) != p.startswith(home)]
    assert wrong == []


def test_staff_login_is_as_before(monkeypatch):
    monkeypatch.setenv("TENANT_REP_ID", "5")
    wrong = [p for p in {p for _, p, _ in ROUTES} if _status(p, "1", {"modules": ["sales"]}, rep_id=5) != 200]
    assert wrong == []


def test_host_header_cannot_fake_the_address():
    assert _status("/api/customers", "1", BROKER, host=b"x/api/broker/a?") == 403
    assert _status("/api/customers", "1", CUSTOMER, host=b"x/api/consumer/a?") == 403


def test_look_alike_address_is_not_the_portal():
    assert _status("/api/brokers", "1", BROKER) == 403
    assert _status("/api/broker/../customers", "1", CUSTOMER) == 403


def test_over_http():
    from fastapi.testclient import TestClient
    api = TestClient(main.app)          # not entered, so nothing the app starts up with runs

    def get(path, claims):
        token = create_token(7, "p", "1", "p@test.com", extra_claims=claims)
        return api.get(path, headers={"Authorization": f"Bearer {token}"}).status_code

    assert get("/api/broker/auth/me", BROKER) == 200
    assert get("/api/consumer/auth/me", CUSTOMER) == 200
    for path in ("/api/customers", "/api/admin/billing-corrections", "/api/auth/me", "/api/oversight"):
        assert get(path, BROKER) == 403 and get(path, CUSTOMER) == 403
    assert get("/api/consumer/admin/users", BROKER) == 403
    assert get("/api/broker/profile/admin/users", CUSTOMER) == 403
