import json
import runpy
from decimal import Decimal
from pathlib import Path

import boto3
from moto import mock_aws


def test_lambda_worker_writes_decimal_and_reports_bad_batch_record(
    monkeypatch, capsys
) -> None:
    with mock_aws():
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        table = dynamodb.create_table(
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
        monkeypatch.setenv("AWS_REGION", "us-east-1")
        monkeypatch.setenv("FORECAST_TABLE", "forecasts")
        worker = runpy.run_path(
            str(Path(__file__).parents[1] / "terraform" / "lambda" / "handler.py")
        )

        result = worker["handle"](
            {
                "Records": [
                    {
                        "messageId": "valid",
                        "body": (
                            '{"sku":"COFFEE","forecast_date":"2026-01-03",'
                            '"expected_units":1.25}'
                        ),
                    },
                    {"messageId": "invalid", "body": '{"sku":"COFFEE","expected_units":"bad"}'},
                    {
                        "messageId": "schedule",
                        "body": '{"action":"forecast_refresh_requested"}',
                    },
                ]
            },
            None,
        )

        assert table.get_item(
            Key={"sku": "COFFEE", "forecast_date": "2026-01-03"}
        )["Item"]["expected_units"] == Decimal("1.25")
        assert result == {"batchItemFailures": [{"itemIdentifier": "invalid"}]}
        logs = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
        assert [entry["event"] for entry in logs] == [
            "forecast_read_model_updated",
            "invalid_forecast_message",
            "forecast_refresh_requested",
        ]
