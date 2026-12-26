from pydantic import BaseModel, Field


class ModelActionRequest(BaseModel):
    model: str = Field(..., min_length=2, max_length=200)


class GlobalLimitsRequest(BaseModel):
    key_limit_max: int = Field(0, ge=0, le=1000000)
    ip_limit_max: int = Field(0, ge=0, le=1000000)
    window_sec: int = Field(60, ge=1, le=86400)
    ip_cooldown_sec: float = Field(0.0, ge=0.0, le=86400.0)


class CreateKeyRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=60)
    allowed_model: str = Field("*", min_length=1, max_length=200)
    rate_limit_max: int = Field(0, ge=0, le=1000000)
    rate_limit_window_sec: int = Field(60, ge=1, le=86400)
    ip_limit_max: int = Field(0, ge=0, le=1000000)
    ip_cooldown_sec: float = Field(0.0, ge=0.0, le=86400.0)
    bypass_global: bool = False
    daily_request_limit: int = Field(0, ge=0, le=10000000)
    daily_token_limit: int = Field(0, ge=0, le=1000000000)
    ip_allowlist: str = Field("", max_length=500)
    expires_at: str | None = Field(default=None, max_length=40)


class UpdateKeyLimitsRequest(BaseModel):
    allowed_model: str = Field("*", min_length=1, max_length=200)
    rate_limit_max: int = Field(0, ge=0, le=1000000)
    rate_limit_window_sec: int = Field(60, ge=1, le=86400)
    ip_limit_max: int = Field(0, ge=0, le=1000000)
    ip_cooldown_sec: float = Field(0.0, ge=0.0, le=86400.0)
    bypass_global: bool = False
    daily_request_limit: int = Field(0, ge=0, le=10000000)
    daily_token_limit: int = Field(0, ge=0, le=1000000000)
    ip_allowlist: str = Field("", max_length=500)
    expires_at: str | None = Field(default=None, max_length=40)


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(..., min_length=1, max_length=128)
    new_password: str = Field(..., min_length=10, max_length=128)


class TtsRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=4000)


class DefaultPromptRequest(BaseModel):
    system_prompt: str = Field("", max_length=8000)


class PromptPresetRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=60)
    system_prompt: str = Field(..., min_length=1, max_length=8000)


class RenameConversationRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=80)


class EditMessageRequest(BaseModel):
    content: str = Field(..., min_length=1, max_length=16000)


class CustomDomainRequest(BaseModel):
    enabled: bool = False
    domain: str = Field("", max_length=253)
    mode: str = Field("caddy", max_length=20)
    email: str = Field("", max_length=120)
    proxy_trust_mode: str = Field("auto", max_length=20)


class CustomDomainCheckRequest(BaseModel):
    domain: str = Field(..., min_length=3, max_length=253)
