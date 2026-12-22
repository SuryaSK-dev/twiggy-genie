from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from app import db
from app.main import app


def test_ping_without_database(monkeypatch):
    unavailable = Mock()
    unavailable.connect.side_effect = AssertionError("unexpected DB access")
    monkeypatch.setattr(db, "engine", unavailable)
    assert TestClient(app).get("/ping").json() == {"status": "ok"}
    unavailable.connect.assert_not_called()


@pytest.mark.parametrize("failures", [1, 2, 3])
def test_checkout(monkeypatch, failures):
    fake = Mock()
    error = OperationalError(None, None, Exception("idle"))
    fake.connect.side_effect = [error] * failures + ["ready"]
    pause = Mock()
    monkeypatch.setattr(db, "engine", fake)
    monkeypatch.setattr(db, "sleep", pause)
    if failures == 3:
        with pytest.raises(OperationalError):
            db.connect()
    else:
        assert db.connect() == "ready"
    assert fake.connect.call_count == min(failures + 1, 3)
    assert pause.call_count == min(failures, 2)
