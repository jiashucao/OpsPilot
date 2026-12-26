from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from opspilot.harness.timeouts import TimeoutSeconds


class Settings(BaseSettings):
    """LLM 配置；密钥只在创建 SDK 客户端时解包。"""

    llm_api_key: SecretStr
    llm_base_url: str | None = None
    llm_model: str = Field(min_length=1)
    llm_max_output_tokens: int | None = Field(default=None, gt=0)
    llm_timeout: TimeoutSeconds = None
    llm_max_retries: int = Field(default=0, ge=0)

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
    )

    @field_validator("llm_api_key")
    @classmethod
    def validate_api_key(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().strip():
            raise ValueError("LLM_API_KEY must not be blank")
        return value

    @field_validator("llm_model")
    @classmethod
    def validate_model(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("LLM_MODEL must not be blank")
        return value.strip()
