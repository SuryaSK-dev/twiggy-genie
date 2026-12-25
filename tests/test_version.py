import httpx


def test_version(host, monkeypatch):
    monkeypatch.delenv("RENDER_GIT_COMMIT", raising=False)
    assert httpx.get(host + "/version").json() == {"commit": "unknown"}
    monkeypatch.setenv("RENDER_GIT_COMMIT", "test-revision")
    assert httpx.get(host + "/version").json() == {"commit": "test-revision"}
