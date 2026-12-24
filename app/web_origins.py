"""Explicit browser origins shared by CORS and MCP transport checks."""

import os
from urllib.parse import urlsplit

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware


def configured_origins() -> list[str]:
    allowed = []
    for raw in os.getenv("WEB_ORIGINS", "").split(","):
        origin = raw.strip().rstrip("/")
        if not origin:
            continue
        url = urlsplit(origin)
        if (
            url.scheme not in {"http", "https"}
            or not url.hostname
            or url.username is not None
            or url.path
            or url.query
            or url.fragment
            or "*" in origin
        ):
            raise ValueError("WEB_ORIGINS requires exact HTTP(S) origins")
        allowed.append(origin)
    return allowed


def configure_cors(app: FastAPI) -> None:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=configured_origins(),
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=[
            "Authorization",
            "Content-Type",
            "MCP-Protocol-Version",
            "Last-Event-ID",
        ],
    )
