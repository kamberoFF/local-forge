from typing import Annotated

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL

from document_models import PdfLimits


class DocumentSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="DOCUMENTS_", env_nested_delimiter="__"
    )

    limits: PdfLimits = Field(default_factory=PdfLimits)
    extraction_timeout_seconds: Annotated[float, Field(gt=0, allow_inf_nan=False)] = 20


class DatabaseSettings(BaseSettings):
    postgres_host: str = "127.0.0.1"
    postgres_port: int = 5433
    postgres_db: str = "local_forge"
    postgres_user: str = "local_forge"
    postgres_password: Annotated[SecretStr, Field(min_length=1)]

    @property
    def database_url(self) -> URL:
        return URL.create(
            "postgresql+psycopg",
            username=self.postgres_user,
            password=self.postgres_password.get_secret_value(),
            host=self.postgres_host,
            port=self.postgres_port,
            database=self.postgres_db,
        )


class IngestionSettings(DatabaseSettings):
    minio_host: str = "127.0.0.1"
    minio_port: int = 9000
    minio_user: str = "local-forge"
    minio_password: Annotated[SecretStr, Field(min_length=1)]
    minio_bucket: str = "documents"
    minio_secure: bool = False


class BrokerSettings(BaseSettings):
    rabbitmq_host: str = "127.0.0.1"
    rabbitmq_port: int = 5672
    rabbitmq_user: str = "local_forge"
    rabbitmq_password: Annotated[SecretStr, Field(min_length=1)]
    rabbitmq_vhost: str = "/"


class IndexWorkerSettings(DatabaseSettings, BrokerSettings):
    pass


class WorkerSettings(IngestionSettings, BrokerSettings):
    pass
