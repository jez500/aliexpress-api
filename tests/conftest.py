from __future__ import annotations

import json
from pathlib import Path

import pytest

from aliexpress_api.models import Market

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def market() -> Market:
    return Market(currency="AUD", country="AU", language="EN")


@pytest.fixture
def fixture_text():
    def read(name: str) -> str:
        return (FIXTURES / name).read_text(encoding="utf-8")

    return read


@pytest.fixture
def pdp_data(fixture_text) -> dict:
    return json.loads(fixture_text("pdp_success.json"))
