import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _no_llm_provider(monkeypatch):
    """Tests never reach a real LLM, whatever LLM_PROVIDER a local .env sets.

    Tests that exercise the LLM path patch in a fake provider themselves.
    """
    monkeypatch.setattr("app.api.routes.get_provider", lambda: None)
