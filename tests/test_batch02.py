from datetime import timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from hypothesis import given
from hypothesis import strategies as st
from sqlalchemy import text

from app import auth
from app.db import engine
from app.feasibility import build
from app.main import app
from app.policy import ALLERGENS, allergen, check, diet, eta
from app.seed import catalogue

client = TestClient(app)
base = {
    "city": "Bengaluru",
    "budget": 500,
    "diet": "Vegetarian",
    "allergens": ["Peanuts"],
}
food = {"veg_type": "veg", "jain_friendly": False, "allergens": ["peanut"]}


def headers(token):
    return {"Authorization": "Bearer " + token}


@pytest.fixture
def isolated(monkeypatch):
    # Roll back only identities created by this test.
    ids = []
    original = auth.issue

    def record(c, uid):
        ids.append(uid)
        return original(c, uid)

    monkeypatch.setattr(auth, "issue", record)
    yield
    with engine.begin() as c:
        for uid in set(ids):
            for statement in [
                "DELETE FROM access_tokens WHERE user_id=:uid",
                "DELETE FROM profiles WHERE user_id=:uid",
                "DELETE FROM users WHERE id=:uid",
            ]:
                c.execute(text(statement), {"uid": uid})


@pytest.mark.parametrize("value", ["Peanuts", "PEANUT"])
def test_token(isolated, value, monkeypatch):
    p = dict(base, allergens=[value])
    token = client.post("/api/eval/token", json=p).json()["token"]
    h = headers(token)
    data = client.get("/api/profile", headers=h).json()
    assert data["diet"] == "veg" and data["budget_paise"] == 50000
    assert data["allergens"] == ["peanut"]
    assert (
        check(data["diet"], data["allergens"], food, True, 100, 50000).code
        == "ALLERGEN_CONFLICT"
    )
    assert eta(15, 12.95144, 77.6187, data["latitude"], data["longitude"]) == 27
    uid = auth.authenticate(token)
    with engine.connect() as c:
        row = c.execute(
            text(
                "SELECT token_hash,expires_at-created_at FROM access_tokens WHERE user_id=:uid"
            ),
            {"uid": uid},
        ).one()
        assert row[0] == auth.digest(token) and row[1] == timedelta(days=7)
    future = auth.now_ist() + timedelta(days=8)
    monkeypatch.setattr(auth, "now_ist", lambda: future)
    assert client.get("/api/profile", headers=h).status_code == 401


def test_eval_budget_default(isolated):
    profile = base.copy()
    del profile["budget"]
    for payload, paise in [(profile, 50000), (dict(profile, budget=275), 27500)]:
        response = client.post("/api/eval/token", json=payload)
        assert response.status_code == 200
        h = headers(response.json()["token"])
        assert client.get("/api/profile", headers=h).json()["budget_paise"] == paise
        assert client.put("/api/profile", headers=h, json=profile).status_code == 422


def test_signup_requires_budget(isolated):
    profile = dict(base, address="12 Test Street")
    del profile["budget"]
    credentials = {"email": f"{uuid4()}@example.org", "password": str(uuid4())}
    response = client.post("/api/auth/signup", json=dict(credentials, profile=profile))
    assert response.status_code == 422


def test_profiles(isolated):
    a, b = [
        headers(client.post("/api/eval/token", json=base).json()["token"])
        for _ in range(2)
    ]
    assert a != b
    p = client.put(
        "/api/profile",
        headers=a,
        json=dict(base, diet="non-veg", allergens=["Tree Nuts", "Sesame"]),
    ).json()
    assert p["diet"] == "nonveg" and p["allergens"] == ["sesame", "tree_nut"]
    assert "sesame" in p["warning"]
    assert (
        check(p["diet"], p["allergens"], food, True, 100, 500).code
        == "UNVERIFIABLE_ALLERGEN"
    )
    assert client.get("/api/profile", headers=b).json()["allergens"] == ["peanut"]
    assert client.get("/api/profile").status_code == 401
    assert (
        client.post("/api/eval/token", json=dict(base, user_id="invalid")).status_code
        == 422
    )


def test_login(isolated):
    credentials = {"email": f"{uuid4()}@example.org", "password": str(uuid4())}
    assert (
        client.post(
            "/api/auth/signup", json=dict(credentials, profile=dict(base, address="  "))
        ).status_code
        == 422
    )
    first = client.post(
        "/api/auth/signup",
        json=dict(credentials, profile=dict(base, address=" 12 Test Street ")),
    ).json()["token"]
    second = client.post("/api/auth/login", json=credentials).json()["token"]
    assert (
        client.get("/api/profile", headers=headers(second)).json()["address"]
        == "12 Test Street"
    )
    assert first != second and auth.authenticate(first) == auth.authenticate(second)
    assert (
        client.post(
            "/api/auth/login", json=dict(credentials, password="wrongpassword")
        ).status_code
        == 401
    )


@given(st.sampled_from(sorted(ALLERGENS)), st.integers(0, 100000))
def test_forbidden(a, price):
    assert check("veg", [a], dict(food, allergens=[a]), True, price, 100000)
    assert check("veg", [], dict(food, veg_type="nonveg"), True, price, 100000)
    assert check("jain", [], food, True, price, 100000)


def test_rules():
    assert diet("NON vegetarian") == "nonveg" and allergen("tree nut") == "tree_nut"
    assert check("veg", [], food, True, 500, 500) is None
    assert check("veg", [], food, False, 500, 500).code == "RESTAURANT_CLOSED"
    assert check("veg", [], food, True, 501, 500).code == "BUDGET_EXCEEDED"
    for key in ["veg_type", "jain_friendly", "allergens"]:
        assert check("veg", [], dict(food, **{key: None}), True, 1, 500)
    assert len([s for s in build().splitlines() if s.startswith("|")]) == 42
    restaurants, _ = catalogue()
    assert (
        next(r["name"] for r in restaurants if r["id"] == "R007") == "Dosa Junction 7"
    )


def test_catalogue(isolated):
    h = headers(client.post("/api/eval/token", json=base).json()["token"])
    params = {
        "max_price_paise": 30000,
        "max_eta": 30,
        "cuisine": "North Indian",
        "veg": True,
    }
    restaurants = client.get("/api/restaurants", headers=h, params=params).json()
    assert any(r["id"] == "R025" for r in restaurants)
    assert all(
        "description" not in r and r["cuisine"] == "North Indian" for r in restaurants
    )
    menu = client.get("/api/restaurants/R025/menu", headers=h, params=params).json()
    assert any(d["id"] == "D0618" and d["eta_minutes"] == 27 for d in menu)
    assert all(
        d["price_paise"] <= 30000
        and d["veg_type"] == "veg"
        and "peanut" not in d["allergens"]
        for d in menu
    )
    assert client.get("/api/restaurants").status_code == 401
    assert client.post("/mcp").status_code == 401


def test_login_window(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(auth, "monotonic", lambda: now[0], raising=False)
    email = f"{uuid4()}@example.invalid"

    def attempt(address):
        return client.post(
            "/api/auth/login", json={"email": address, "password": str(uuid4())}
        ).status_code

    assert [attempt(email) for _ in range(10)] == [401] * 10
    assert attempt(email.upper()) == 429
    assert attempt("other" + email) == 401
    now[0] += 900
    assert attempt(email) == 401


def test_eval_window(monkeypatch, isolated):
    now = [1000.0]
    monkeypatch.setattr(auth, "monotonic", lambda: now[0], raising=False)
    monkeypatch.setattr(auth, "_eval_hits", [], raising=False)
    monkeypatch.setenv("EVAL_TOKEN_RPM", "2")

    def attempt():
        return client.post("/api/eval/token", json=base).status_code

    assert [attempt() for _ in range(3)] == [200, 200, 429]
    now[0] += 60
    assert attempt() == 200
