from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict

from app.auth import identity
from app.cart import clear_cart, remove_item, update_quantity, view_cart
from app.tracking import track_order

router = APIRouter(prefix="/api")
Account = Annotated[UUID, Depends(identity)]


@router.get("/cart")
def cart(uid: Account) -> dict:
    return view_cart(uid)


@router.get("/orders/{id}")
def order(id: str, uid: Account) -> dict:
    return track_order(uid, id)


class Edit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    quantity: int


@router.patch("/cart/items/{dish_id}")
def edit(uid: Account, dish_id: str, change: Edit) -> dict:
    return update_quantity(uid, dish_id, change.quantity)


@router.delete("/cart/items/{dish_id}")
def remove(uid: Account, dish_id: str) -> dict:
    return remove_item(uid, dish_id)


@router.delete("/cart")
def clear(uid: Account) -> dict:
    return clear_cart(uid)
