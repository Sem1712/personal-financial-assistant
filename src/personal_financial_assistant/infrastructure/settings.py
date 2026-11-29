"""Load local application settings without exposing connection secrets."""

import asyncio
from ipaddress import ip_address
from urllib.parse import urlsplit

from pydantic import GetCoreSchemaHandler, SecretStr, ValidationError, field_validator
from pydantic_core import InitErrorDetails, PydanticCustomError, core_schema
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError


class DatabaseSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="PFA_", env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    database_url: SecretStr

    @classmethod
    def __get_pydantic_core_schema__(
        cls, source: object, handler: GetCoreSchemaHandler
    ) -> core_schema.CoreSchema:
        schema = handler(source)

        def validate(
            value: object, inner: core_schema.ValidatorFunctionWrapHandler
        ) -> object:
            try:
                return inner(value)
            except ValidationError as error:
                safe_fields = {
                    "database_url",
                    "model_base_url",
                    "model_name",
                    "model_provider",
                    "model_api_key",
                }
                errors: list[InitErrorDetails] = [
                    {
                        "type": PydanticCustomError(
                            "settings_validation", "Invalid configuration"
                        ),
                        "loc": (
                            item["loc"][0]
                            if item["loc"] and item["loc"][0] in safe_fields
                            else "settings",
                        ),
                        "input": None,
                    }
                    for item in error.errors(include_input=False, include_url=False)
                ]
                sanitized = ValidationError.from_exception_data(cls.__name__, errors)
            raise sanitized from None

        return core_schema.no_info_wrap_validator_function(validate, schema)

    @field_validator("database_url")
    @classmethod
    def validate_database_url(cls, value: SecretStr) -> SecretStr:
        try:
            url = make_url(value.get_secret_value())
        except ArgumentError:
            raise ValueError("Invalid database URL") from None
        if (
            url.drivername != "postgresql+asyncpg"
            or not url.host
            or not url.database
            or "host" in url.query
            or "hostaddr" in url.query
        ):
            raise ValueError("Expected an async PostgreSQL URL")
        if url.host.lower() != "localhost":
            try:
                local = ip_address(url.host).is_loopback
            except ValueError:
                local = False
            if not local:
                raise ValueError("Expected a local PostgreSQL URL")
        return value


class Settings(DatabaseSettings):
    model_base_url: str | None = None
    model_name: str | None = None
    model_provider: str | None = None
    model_api_key: SecretStr = SecretStr("local")

    @field_validator("model_base_url")
    @classmethod
    def validate_model_base_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if any(ord(char) <= 32 or ord(char) == 127 for char in value) or any(
            char in value for char in "?#\\%"
        ):
            raise ValueError("Invalid local model URL")
        try:
            url = urlsplit(value)
            host = url.hostname
            port = url.port
        except ValueError:
            raise ValueError("Invalid model URL") from None
        if (
            url.scheme not in {"http", "https"}
            or host is None
            or port == 0
            or url.username is not None
            or url.password is not None
        ):
            raise ValueError("Invalid model URL")
        return value

    @field_validator("model_name", "model_provider")
    @classmethod
    def validate_model_name(cls, value: str | None) -> str | None:
        if value is not None and (not value.strip() or "\x00" in value):
            raise ValueError("Invalid model setting")
        return value


class SettingsError(Exception):
    """A sanitized configuration error."""

    def __init__(self, message: str, *, fields: tuple[str, ...] = ()) -> None:
        super().__init__(message)
        self.fields = fields


async def _load_settings[SettingsT: DatabaseSettings](
    settings_type: type[SettingsT], values: dict[str, object]
) -> SettingsT:
    try:
        return await asyncio.to_thread(settings_type.model_validate, values)
    except ValidationError as exc:
        fields = tuple(sorted({str(error["loc"][0]) for error in exc.errors()}))
        raise SettingsError(
            f"Invalid or missing settings: {', '.join(fields)}", fields=fields
        ) from None
    except OSError, UnicodeError:
        raise SettingsError("Unable to read local configuration") from None


async def load_database_settings() -> DatabaseSettings:
    """Load database configuration independently of model configuration."""
    return await _load_settings(DatabaseSettings, {})


async def load_settings() -> Settings:
    """Read environment and local dotenv settings outside the event loop."""
    return await _load_settings(Settings, {})


async def load_model_settings(database: DatabaseSettings) -> Settings:
    """Validate model configuration using the already validated database URL."""
    return await _load_settings(Settings, {"database_url": database.database_url})
