import pytest
from pydantic import ValidationError

from opspilot.config import Settings


@pytest.mark.parametrize(
    "override",
    [
        {"llm_timeout": 0},
        {"llm_timeout": -1},
        {"llm_max_retries": -1},
        {"llm_model": " "},
        {"llm_api_key": " "},
    ],
)
def test_invalid_settings(override):
    values = {"llm_api_key": "mock-key", "llm_model": "mock-model"} | override
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **values)


def test_secret_redacted():
    settings = Settings(_env_file=None, llm_api_key="mock-secret-value", llm_model="mock")
    assert "mock-secret-value" not in repr(settings)
    assert "mock-secret-value" not in settings.model_dump_json()
