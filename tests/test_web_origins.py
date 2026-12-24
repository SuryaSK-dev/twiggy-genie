import httpx
import pytest
from fastapi import FastAPI

from app.main import app
from app.web_origins import configure_cors, configured_origins


@pytest.mark.anyio
async def test_browser_allowlist(monkeypatch):
    allowed = "http://localhost:5173"
    monkeypatch.setenv("WEB_ORIGINS", allowed + ", https://ui.example")
    wrapper = FastAPI()
    configure_cors(wrapper)
    wrapper.mount("/", app)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=wrapper), base_url="http://127.0.0.1:8000"
    ) as client:
        for origin in [
            allowed,
            "https://ui.example",
            "https://ui.example.evil",
            "null",
        ]:
            headers = {
                "Origin": origin,
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "Authorization, Content-Type",
            }
            pre = await client.options("/api/genie/chat", headers=headers)
            ok = origin in {allowed, "https://ui.example"}
            assert pre.status_code == (200 if ok else 400)
            assert pre.headers.get("access-control-allow-origin") == (
                origin if ok else None
            )
        for path in ["/mcp", "/api/genie/chat"]:
            res = await client.post(
                path, headers={"Origin": allowed}, json={"message": "cart"}
            )
            assert res.status_code == 401
            assert res.headers["access-control-allow-origin"] == allowed
    monkeypatch.setenv("WEB_ORIGINS", "*")
    with pytest.raises(ValueError):
        configured_origins()
    monkeypatch.delenv("WEB_ORIGINS")
    assert configured_origins() == []
