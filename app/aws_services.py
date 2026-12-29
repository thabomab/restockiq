import json
from datetime import date
from decimal import Decimal
from typing import Any

import boto3

from app.config import settings


def _endpoint_kwargs(service_endpoint: str | None) -> dict[str, str]:
    endpoint = service_endpoint or settings.aws_endpoint_url
    return {"endpoint_url": endpoint} if endpoint else {}


def create_dynamodb_resource():
    return boto3.resource(
        "dynamodb",
        region_name=settings.aws_region,
        **_endpoint_kwargs(settings.aws_endpoint_url_dynamodb),
    )


def create_sqs_client():
    return boto3.client(
        "sqs",
        region_name=settings.aws_region,
        **_endpoint_kwargs(settings.aws_endpoint_url_sqs),
    )


class ForecastStore:
    def __init__(self, resource: Any | None = None, table_name: str | None = None) -> None:
        dynamodb = resource or create_dynamodb_resource()
        self.table = dynamodb.Table(table_name or settings.forecast_table_name)

    def put_forecast(
        self, sku: str, forecast_date: date | str, expected_units: Decimal | float | int
    ) -> None:
        quantity = Decimal(str(expected_units))
        if not sku or not quantity.is_finite() or quantity < 0:
            raise ValueError(
                "SKU must be non-empty and expected_units must be finite and non-negative"
            )
        date_key = forecast_date.isoformat() if isinstance(forecast_date, date) else forecast_date
        if not date_key:
            raise ValueError("forecast_date must be non-empty")
        self.table.put_item(
            Item={
                "sku": sku,
                "forecast_date": date_key,
                "expected_units": quantity,
            }
        )

    def get_forecast(self, sku: str, forecast_date: date | str) -> dict[str, Any] | None:
        date_key = forecast_date.isoformat() if isinstance(forecast_date, date) else forecast_date
        response = self.table.get_item(Key={"sku": sku, "forecast_date": date_key})
        return response.get("Item")


class ForecastQueue:
    def __init__(self, client: Any | None = None, queue_url: str | None = None) -> None:
        self.client = client or create_sqs_client()
        self.queue_url = queue_url or settings.forecast_queue_url

    def enqueue_forecast(
        self, sku: str, forecast_date: date | str, expected_units: Decimal | float | int
    ) -> dict[str, Any]:
        if not self.queue_url:
            raise ValueError("FORECAST_QUEUE_URL must be configured")
        quantity = Decimal(str(expected_units))
        if not sku or not quantity.is_finite() or quantity < 0:
            raise ValueError(
                "SKU must be non-empty and expected_units must be finite and non-negative"
            )
        date_key = forecast_date.isoformat() if isinstance(forecast_date, date) else forecast_date
        if not date_key:
            raise ValueError("forecast_date must be non-empty")
        return self.client.send_message(
            QueueUrl=self.queue_url,
            MessageBody=json.dumps(
                {
                    "sku": sku,
                    "forecast_date": date_key,
                    "expected_units": str(quantity),
                }
            ),
        )

    def request_refresh(self) -> dict[str, Any]:
        if not self.queue_url:
            raise ValueError("FORECAST_QUEUE_URL must be configured")
        return self.client.send_message(
            QueueUrl=self.queue_url,
            MessageBody=json.dumps({"action": "forecast_refresh_requested"}),
        )
