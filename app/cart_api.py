from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict

from app.auth import identity
from app.cart import clear_cart, remove_item, update_quantity

router = APIRouter(prefix="/api/cart")
Account = Annotated[UUID, Depends(identity)]


class Edit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    quantity: int


@router.patch("/items/{dish_id}")
def edit(uid: Account, dish_id: str, change: Edit) -> dict:
    return update_quantity(uid, dish_id, change.quantity)


@router.delete("/items/{dish_id}")
def remove(uid: Account, dish_id: str) -> dict:
    return remove_item(uid, dish_id)


@router.delete("")
def clear(uid: Account) -> dict:
    return clear_cart(uid)
