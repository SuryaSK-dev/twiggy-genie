from uuid import uuid4

import httpx

from app.cart import add_to_cart
from app.confirm import preview_order
from app.orders import place_order


def test_owner_scoped_reads(host, account):
    a, uid = account()
    b, _ = account()
    add_to_cart(uid, "D0618")
    owner = {"Authorization": "Bearer " + a}
    other = {"Authorization": "Bearer " + b}
    with httpx.Client(base_url=host) as client:
        assert client.get("/api/cart").status_code == 401
        assert (
            client.get("/api/cart", headers=owner).json()["items"][0]["id"] == "D0618"
        )
        assert client.get("/api/cart", headers=other).json()["items"] == []
        placed = place_order(uid, preview_order(uid)["confirmation_id"])
        path = f"/api/orders/{placed['order_id']}"
        assert client.get(path).status_code == 401
        assert client.get(path, headers=owner).json()["status"] == "PLACED"
        assert client.get("/api/cart", headers=owner).json()["items"] == []
        inaccessible = client.get(path, headers=other)
        missing = client.get(f"/api/orders/{uuid4()}", headers=other)
        assert inaccessible.status_code == missing.status_code == 400
        assert inaccessible.json() == missing.json()
        assert missing.json()["code"] == "ORDER_NOT_FOUND"
