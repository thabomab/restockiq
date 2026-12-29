import json
from datetime import date
from decimal import Decimal

import boto3
from moto import mock_aws

from app.aws_services import ForecastQueue, ForecastStore, create_sqs_client
from app.config import Settings, settings


def _create_forecast_table():
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    return dynamodb.create_table(
        TableName="forecasts",
        KeySchema=[
            {"AttributeName": "sku", "KeyType": "HASH"},
            {"AttributeName": "forecast_date", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "sku", "AttributeType": "S"},
            {"AttributeName": "forecast_date", "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )


def test_forecast_store_round_trips_native_decimal_values() -> None:
    with mock_aws():
        _create_forecast_table()
        store = ForecastStore(table_name="forecasts")

        store.put_forecast("COFFEE", date(2026, 1, 3), Decimal("12.50"))
        result = store.get_forecast("COFFEE", "2026-01-03")

        assert result == {
            "sku": "COFFEE",
            "forecast_date": "2026-01-03",
            "expected_units": Decimal("12.50"),
        }


def test_forecast_queue_enqueues_forecast_and_refresh_messages() -> None:
    with mock_aws():
        sqs = boto3.client("sqs", region_name="us-east-1")
        queue_url = sqs.create_queue(QueueName="forecast")["QueueUrl"]
        queue = ForecastQueue(client=sqs, queue_url=queue_url)

        queue.enqueue_forecast("COFFEE", date(2026, 1, 3), Decimal("12.50"))
        queue.request_refresh()
        messages = sqs.receive_message(
            QueueUrl=queue_url,
            MaxNumberOfMessages=10,
        )["Messages"]

        bodies = [json.loads(message["Body"]) for message in messages]
        assert bodies == [
            {
                "sku": "COFFEE",
                "forecast_date": "2026-01-03",
                "expected_units": "12.50",
            },
            {"action": "forecast_refresh_requested"},
        ]


def test_service_specific_endpoint_overrides_global_endpoint(monkeypatch) -> None:
    monkeypatch.setattr(settings, "aws_endpoint_url", "http://global.invalid")
    monkeypatch.setattr(
        settings,
        "aws_endpoint_url_sqs",
        "http://sqs-endpoint.invalid",
    )
    with mock_aws():
        sqs = create_sqs_client()

    assert sqs.meta.endpoint_url == "http://sqs-endpoint.invalid"


def test_aws_environment_variables_configure_region_and_service_endpoints(monkeypatch) -> None:
    monkeypatch.setenv("AWS_REGION", "eu-west-1")
    monkeypatch.setenv("AWS_ENDPOINT_URL_DYNAMODB", "http://dynamodb.invalid")
    monkeypatch.setenv("AWS_ENDPOINT_URL_SQS", "http://sqs.invalid")

    config = Settings(_env_file=None)

    assert config.aws_region == "eu-west-1"
    assert config.aws_endpoint_url_dynamodb == "http://dynamodb.invalid"
    assert config.aws_endpoint_url_sqs == "http://sqs.invalid"
