import re
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy import text

from app.auth import identity
from app.db import connect

router = APIRouter(prefix="/preferences")
Account = Annotated[UUID, Depends(identity)]


def remember(uid: UUID, message: str) -> list[str]:
    match = re.fullmatch(
        r"I prefer (spicy|mild|less spicy|South Indian|North Indian|Chinese|Biryani|Street Food|Healthy|Desserts|Seafood)[.!]?",
        message.strip(),
        re.IGNORECASE,
    )
    with connect() as c, c.begin():
        if match:
            c.execute(
                text(
                    "INSERT INTO genie_preferences(user_id,preference) VALUES(:u,:p) ON CONFLICT DO NOTHING"
                ),
                {"u": uid, "p": match[1].casefold()},
            )
        return list(
            c.scalars(
                text(
                    "SELECT preference FROM genie_preferences WHERE user_id=:u ORDER BY preference"
                ),
                {"u": uid},
            )
        )


@router.get("")
def preferences(uid: Account) -> list[dict]:
    with connect() as c:
        return [
            dict(row)
            for row in c.execute(
                text(
                    "SELECT id,preference FROM genie_preferences WHERE user_id=:u ORDER BY preference"
                ),
                {"u": uid},
            ).mappings()
        ]


@router.delete("/{preference_id}", status_code=204)
def forget(uid: Account, preference_id: UUID) -> None:
    with connect() as c, c.begin():
        c.execute(
            text("DELETE FROM genie_preferences WHERE user_id=:u AND id=:id"),
            {"u": uid, "id": preference_id},
        )
