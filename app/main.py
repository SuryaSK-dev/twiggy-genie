import os
from dataclasses import asdict

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from starlette.routing import Route

from app.auth import router
from app.cart_api import router as cart_router
from app.db import connect
from app.domain import DomainError
from app.genie.api import router as genie_router
from app.spike import gated, lifespan
from app.web_origins import configure_cors

app = FastAPI(title="Twiggy Commerce", lifespan=lifespan)
configure_cors(app)


@app.get("/version")
def version() -> dict[str, str]:
    return {"commit": os.getenv("RENDER_GIT_COMMIT") or "unknown"}


@app.get("/ping")
def ping() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/health")
def health() -> dict[str, str]:
    try:
        with connect() as conn:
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


app.include_router(router)
app.include_router(cart_router)


@app.exception_handler(HTTPException)
async def errors(request: Request, exc: HTTPException) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content=exc.detail)


@app.exception_handler(RequestValidationError)
async def invalid(request: Request, exc: RequestValidationError) -> JSONResponse:
    return JSONResponse(
        status_code=422,
        content={
            "code": "INVALID_INPUT",
            "message": "Invalid request fields.",
            "suggested_next": "Check the documented request schema.",
        },
    )


@app.exception_handler(SQLAlchemyError)
async def database_failure(request: Request, exc: SQLAlchemyError) -> JSONResponse:
    return JSONResponse(
        status_code=503,
        content={
            "code": "DATABASE_UNAVAILABLE",
            "message": "Database operation failed.",
            "suggested_next": "Retry later.",
        },
    )


class MCPRoute:
    async def __call__(self, scope, receive, send):
        await gated(scope, receive, send)


app.router.routes.append(Route("/mcp", MCPRoute(), methods=["GET", "POST", "DELETE"]))
from app.catalogue import router as catalogue_router

app.include_router(catalogue_router)


@app.exception_handler(DomainError)
async def domain_failure(request: Request, exc: DomainError) -> JSONResponse:
    return JSONResponse(status_code=400, content=asdict(exc.failure))


app.include_router(genie_router)
