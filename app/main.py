from fastapi import FastAPI, HTTPException
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.db import engine

app = FastAPI(title="Twiggy Commerce")


@app.get("/health")
def health() -> dict[str, str]:
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT id FROM dishes LIMIT 1"))
    except SQLAlchemyError:
        raise HTTPException(
            503,
            detail={
                "code": "DATABASE_UNAVAILABLE",
                "message": "Database unavailable",
                "suggested_next": "Retry later",
            },
        ) from None
    return {"status": "ok"}
