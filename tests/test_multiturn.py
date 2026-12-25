import httpx
import pytest

from evals.multiturn import CASES, exercise


@pytest.mark.anyio
@pytest.mark.parametrize("case", CASES, ids=lambda case: case["name"])
async def test_multiturn(host, account, monkeypatch, case):
    monkeypatch.setenv("GENIE_MCP_BASE", host)
    monkeypatch.setenv("GENIE_PROVIDER", "fake")
    token, uid = account()
    async with httpx.AsyncClient(
        base_url=host, headers={"Authorization": "Bearer " + token}, timeout=60
    ) as client:
        await exercise(client, uid, case)
