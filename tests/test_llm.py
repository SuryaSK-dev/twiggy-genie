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
