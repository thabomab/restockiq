from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    database_url: str = (
        "postgresql+psycopg://restockiq:restockiq@localhost:5432/restockiq"
    )
    openai_base_url: str = "https://api.openai.com/v1"
    openai_api_key: str = ""
    openai_model: str = "gpt-4o-mini"
    aws_region: str = Field(
        default="us-east-1",
        validation_alias=AliasChoices("AWS_REGION", "AWS_DEFAULT_REGION"),
    )
    aws_endpoint_url: str | None = None
    aws_endpoint_url_dynamodb: str | None = None
    aws_endpoint_url_sqs: str | None = None
    forecast_table_name: str = "restockiq-forecasts"
    forecast_queue_url: str | None = None
    pos_webhook_secret_loyverse: str = ""
    pos_webhook_secret_yoco: str = ""
    pos_webhook_timestamp_tolerance_seconds: int = 300
    yoco_api_key: str = ""
    yoco_api_base_url: str = "https://api.yocosandbox.com/v1"

    model_config = SettingsConfigDict(
        env_file=".env",
        env_ignore_empty=True,
        extra="ignore",
        populate_by_name=True,
    )


settings = Settings()

