from itertools import product

import pytest

from app.domain import DomainError
from app.genie.checkout import EDGES, state, transition


def test_edges():
    legal = {
        "BROWSING": ["CART_READY", "CANCEL_PENDING"],
        "CART_READY": ["PREVIEW_SHOWN", "CANCEL_PENDING"],
        "PREVIEW_SHOWN": ["AWAITING_CONSENT"],
        "AWAITING_CONSENT": ["PLACED", "HIGH_VALUE_AWAITING_AMOUNT"],
        "HIGH_VALUE_AWAITING_AMOUNT": ["PLACED"],
        "PLACED": ["BROWSING", "CANCEL_PENDING"],
        "CANCEL_PENDING": ["BROWSING"],
    }
    assert set(legal) == set(EDGES)
    for old, new in product(legal, repeat=2):
        if new in legal[old]:
            assert transition(old, new) == new
        else:
            with pytest.raises(DomainError):
                transition(old, new)


def test_empty(buyer):
    assert state(buyer)["state"] == "BROWSING"
