"""Customer portal: only its admin reaches /api/consumer/admin/*.

The real app over HTTP with the portal's database and actions replaced, so no
user is read or changed. Run from api/: pytest tests/test_consumer_admin.py -v
"""

import pytest
from fastapi.testclient import TestClient

import main
from routers import consumer
from utils.consumer_database import get_consumer_db
from utils.jwt_util import create_token

USER = {"name": "n", "email": "e@test.com", "password": "p"}
CALLS = {
    ("GET", "/api/consumer/admin/users"): {},
    ("POST", "/api/consumer/admin/users"): {"json": USER},
    ("PUT", "/api/consumer/admin/users/{uid}"): {"json": USER},
    ("PATCH", "/api/consumer/admin/users/{uid}/status"): {},
    ("POST", "/api/consumer/admin/upload"): {"data": {"uid": 3}, "files": {"file": ("a.xlsx", b"x")}},
    ("GET", "/api/consumer/admin/logs"): {},
}
ACTIONS = ["list_users", "create_user", "update_user", "toggle_user_status", "upload_meters_excel",
           "get_all_logs", "list_meters"]


@pytest.fixture
def portal(monkeypatch):
    ran = []
    for name in ACTIONS:
        async def fake(*a, _n=name, **k):
            ran.append(_n)
            return []
        monkeypatch.setattr(consumer, name, fake)

    async def no_db():
        yield None
    monkeypatch.setitem(main.app.dependency_overrides, get_consumer_db, no_db)
    api = TestClient(main.app)

    def ask(method, path, role, claims=None, **kw):
        token = create_token(3, "p", role, "p@test.com", extra_claims=claims)
        return api.request(method, path.replace("{uid}", "3"),
                           headers={"Authorization": f"Bearer {token}"}, **kw).status_code
    return ask, ran


def test_every_admin_address_is_covered():
    found = {(m, r.path) for r in main.app.routes if r.path.startswith("/api/consumer/admin") for m in r.methods}
    assert found == set(CALLS)


@pytest.mark.parametrize("role,claims", [
    ("2", None), ("None", None), ("", None), ("admin", None),
    ("1", {"modules": ["sales"]}),      # staff manager
    ("1", {"broker_id": "B1"}),         # broker portal admin
])
def test_others_are_refused_and_nothing_runs(portal, role, claims):
    ask, ran = portal
    for (method, path), kw in CALLS.items():
        assert ask(method, path, role, claims, **kw) == 403, (method, path)
    assert ran == []


def test_portal_admin_gets_in(portal):
    ask, ran = portal
    for (method, path), kw in CALLS.items():
        assert ask(method, path, "1", **kw) == 200, (method, path)
    assert ran == ACTIONS[:6]


def test_customer_still_sees_own_meters(portal):
    ask, ran = portal
    assert ask("GET", "/api/consumer/meters", "2") == 200 and ran == ["list_meters"]
