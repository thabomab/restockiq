import json
import os
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation

import boto3


def _log(level, event, **fields):
    print(
        json.dumps(
            {
                "timestamp": datetime.now(UTC).isoformat(),
                "level": level,
                "event": event,
                **fields,
            },
            sort_keys=True,
        )
    )


def handle(event, context):
    client_options = {"region_name": os.getenv("AWS_REGION", "us-east-1")}
    endpoint = os.getenv("AWS_ENDPOINT_URL_DYNAMODB") or os.getenv("AWS_ENDPOINT_URL")
    if endpoint:
        client_options["endpoint_url"] = endpoint
    table = boto3.resource("dynamodb", **client_options).Table(os.environ["FORECAST_TABLE"])
    failures = []
    for record in event.get("Records", []):
        try:
            message = json.loads(record["body"])
            if not isinstance(message, dict):
                raise ValueError("Forecast message must be a JSON object")
            if message.get("action") == "forecast_refresh_requested":
                _log("INFO", "forecast_refresh_requested")
                continue
            sku = str(message["sku"])
            forecast_date = str(message["forecast_date"])
            expected_units = Decimal(str(message["expected_units"]))
            if not sku or not forecast_date or not expected_units.is_finite() or expected_units < 0:
                raise ValueError("Forecast message fields are invalid")
            table.put_item(
                Item={
                    "sku": sku,
                    "forecast_date": forecast_date,
                    "expected_units": expected_units,
                }
            )
            _log("INFO", "forecast_read_model_updated", sku=sku)
        except (KeyError, TypeError, ValueError, InvalidOperation, json.JSONDecodeError):
            _log("ERROR", "invalid_forecast_message", message_id=record.get("messageId"))
            failures.append({"itemIdentifier": record["messageId"]})
    return {"batchItemFailures": failures}

