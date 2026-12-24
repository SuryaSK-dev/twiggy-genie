import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import Receive, Scope, Send

from app.auth import authenticate
from app.mcp_tools import install
from app.web_origins import configured_origins

hosts = ["127.0.0.1:*", "localhost:*", "[::1]:*"]
origins = ["http://" + host for host in hosts]
if public_host := os.environ.get("RENDER_EXTERNAL_HOSTNAME"):
    hosts.append(public_host)
    origins.append("https://" + public_host)
server = FastMCP(
    "Twiggy",
    transport_security=TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=hosts,
        allowed_origins=origins + configured_origins(),
    ),
    stateless_http=True,
    json_response=True,
    streamable_http_path="/mcp",
)
install(server)
transport = server.streamable_http_app()


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    async with server.session_manager.run():
        yield


async def gated(scope: Scope, receive: Receive, send: Send) -> None:
    request = Request(scope)
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    try:
        if scheme.lower() != "bearer" or not token:
            raise HTTPException(401)
        request.state.account = await run_in_threadpool(authenticate, token)
    except HTTPException:
        await JSONResponse(
            {
                "code": "UNAUTHORIZED",
                "message": "Invalid bearer token.",
                "suggested_next": "Request a fresh token.",
            },
            401,
            headers={"WWW-Authenticate": "Bearer"},
        )(scope, receive, send)
        return
    await transport(scope, receive, send)
