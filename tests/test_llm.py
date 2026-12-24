import httpx
import pytest

from app.genie import llm


def test_limits():
    q = llm.Rate(1, 2)
    q.take("a")
    with pytest.raises(llm.Limited):
        q.take("a")
    q.take("b")
    with pytest.raises(llm.Limited):
        q.take("c")


@pytest.mark.anyio
async def test_retry(monkeypatch):
    responses = iter([429, 503, 500, 200])

    async def post(self, url, **kwargs):
        code = next(responses)
        if code == 200:
            assert "groq" in url
        return httpx.Response(
            code,
            json={
                "usage": {"total_tokens": 17},
                "choices": [{"message": {"content": "ok"}}],
            },
        )

    for key in ("GEMINI_API_KEY", "GROQ_API_KEY"):
        monkeypatch.setenv(key, "mock")
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    answer = await llm.Providers().propose("a", "hello", [], [])
    assert answer.tokens == 17 and answer.text == "ok"


@pytest.mark.anyio
async def test_429_pacing_across_fallback(monkeypatch):
    from types import SimpleNamespace

    now = 100.0

    async def sleep(seconds):
        nonlocal now
        now += seconds

    monkeypatch.setattr(
        llm, "time", SimpleNamespace(monotonic=lambda: now, time=lambda: now)
    )
    monkeypatch.setattr(
        llm, "asyncio", SimpleNamespace(sleep=sleep, Lock=llm.asyncio.Lock)
    )
    monkeypatch.setenv("GENIE_RPM", "30")
    monkeypatch.setenv("GENIE_RPD", "4")
    for key in ("GEMINI_API_KEY", "GROQ_API_KEY"):
        monkeypatch.setenv(key, "mock")
    monkeypatch.setattr(llm, "pacer", llm.ProviderPacer())
    attempts = []
    responses = iter(
        [(429, "7"), (503, None), (429, "Thu, 01 Jan 1970 00:01:54 GMT"), (200, None)]
    )

    async def post(self, url, **kwargs):
        attempts.append(("groq" if "groq" in url else "gemini", now))
        code, delay = next(responses)
        return httpx.Response(
            code,
            headers={"Retry-After": delay} if delay else {},
            json={"choices": [{"message": {"content": "ok"}}]},
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    provider = llm.Providers()
    assert (await provider.propose("a", "hello", [], [])).text == "ok"
    assert attempts == [
        ("gemini", 100),
        ("gemini", 107),
        ("gemini", 109),
        ("groq", 114),
    ]
    with pytest.raises(llm.Limited):
        await provider.propose("b", "hello", [], [])
    assert len(attempts) == 4
    now += 86400
    await llm.pacer.take("a", False)
    assert llm.retry_after("invalid") == 0


@pytest.mark.anyio
async def test_turn_deadline(monkeypatch):
    import asyncio

    monkeypatch.setenv("GEMINI_API_KEY", "mock")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.setattr(llm, "pacer", llm.ProviderPacer())

    async def stall(*args, **kwargs):
        model.deadline = llm.time.monotonic()
        await asyncio.sleep(5)

    monkeypatch.setattr(httpx.AsyncClient, "post", stall)
    model = llm.Providers()
    monkeypatch.setattr(llm, "REQUEST_SECONDS", 0.05)
    with pytest.raises(TimeoutError):
        await model.propose("u", "cart", [], [])
    assert len(model.attempts) == 1 and model.attempts[0]["outcome"] == "timeout"
