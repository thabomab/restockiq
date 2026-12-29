# RestockIQ

Local-first inventory management and stockout-aware demand forecasting. The Python API uses PostgreSQL as its source of truth. Terraform provides an optional AWS event-pipeline/read-model scaffold; no AWS resources are required for local development.

## Run locally

```sh
python3 -m venv .venv
. .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
createuser --pwprompt restockiq
createdb --owner=restockiq restockiq
alembic upgrade head
uvicorn app.main:app --reload
```

This uses your native PostgreSQL installation. Set the local database user's password in `.env`'s `DATABASE_URL` to match what you created. The API is available at <http://localhost:8000>; interactive OpenAPI docs are at <http://localhost:8000/docs>.

Useful endpoints:

- `POST /items` creates an SKU and optional per-item `lead_time_days` and `target_cover_days`.
- `POST /items/{sku}/movements` records a stock change; pass a unique `Idempotency-Key` header. Replaying the same key and payload returns the original movement without applying stock twice.
- `POST /items/{sku}/sales` upserts one daily sales observation. Mark `stockout=true` when demand was censored by unavailable inventory.
- `GET /items/{sku}/forecast` calculates weekday forecasts, days of cover, and a suggested order quantity. A forecast requires at least one eligible sales observation and both per-item policy values.
- `GET /analytics/...` provides read-only inventory and recorded stockout summaries.
- `POST /assistant/query` uses the configured OpenAI-compatible chat-completions endpoint and an allowlist of deterministic read-only analytics tools. Configure `OPENAI_API_KEY` in `.env`; numeric answers not grounded in tool results fall back to the verified tool data. The core app, tests, and backtest do not need a model key.

The forecast uses average sales by weekday and excludes stockout-affected observations rather than treating censored sales as full demand. It is intentionally a small, explainable baseline, not a claim of production-grade statistical forecasting.

## POS Webhook Integration

POS providers are isolated behind adapters; the shared ingestion service maps external item IDs to RestockIQ SKUs, records idempotent stock movements, and adjusts daily demand using the receipt's UTC date. Unknown items and sales that would create negative stock are acknowledged and quarantined for mapping or stock reconciliation. Refunds and voids add compensating movements and reverse that day's recorded demand without deleting the original sale.

Signatures are checked against the raw request bytes before JSON parsing. Fast acknowledgements prevent POS retry storms, while deterministic provider/event/item idempotency keys make retries safe. Loyverse sends itemized `receipts.update` data signed with HMAC-SHA1; Yoco sends ID-only Standard Webhooks HMAC-SHA256 notifications, so RestockIQ fetches order details through its `OrderFetcher`. Set webhook secrets in `.env`; Yoco additionally needs `YOCO_API_KEY` to fetch order data. Neither key is required by the test suite.

With native PostgreSQL running, install the project, migrate, and start the API as in [Run locally](#run-locally). Add `POS_WEBHOOK_SECRET_LOYVERSE` to `.env` (the simulator's chosen local secret), then run:

```sh
POS_WEBHOOK_SECRET_LOYVERSE=local-simulator-secret .venv/bin/uvicorn app.main:app --reload
```

In another terminal, run the simulator with the same secret:

```sh
POS_WEBHOOK_SECRET_LOYVERSE=local-simulator-secret .venv/bin/python scripts/simulate_pos.py
```

The simulator creates café items and mappings, sends three weeks of signed receipts, and prints checks for duplicate retries, refunds, unmapped products, rejected signatures, forecasts, and inventory analytics.

## Backtest and tests

```sh
pytest -q
ruff check .
python -m app.backtest
```

API tests use isolated in-memory SQLite; the Alembic migration remains PostgreSQL-compatible. AWS unit/integration tests use Moto and need no AWS account or credentials.

The seeded backtest simulates 180 evaluation days after 30 uncensored warmup days. It compares an adaptive forecast policy (120 opening units, 2-day lead time, 5-day target cover) with a fixed-quantity reorder baseline (60 units per order). Overstock is average daily excess on-hand units above that day's demand; stockout rate is unmet demand divided by total simulated demand. With the default seed (`42`), the forecast policy measured 19.55% lower average excess stock (23.64 to 19.02 units/day), but the stockout rate increased from 0.06% to 0.54% (1 to 9 unmet units). The backtest intentionally reports this trade-off rather than claiming both metrics improved. Output includes raw metrics and relative changes; a zero baseline metric produces `null` rather than a misleading percentage. This is one synthetic scenario, not a production or real-café result.

## AWS scaffold

`terraform/` defines an EventBridge schedule, SQS queue and DLQ, a Lambda SQS consumer, an on-demand DynamoDB forecast table, and CloudWatch alarms for Lambda errors and DLQ messages. The schedule enqueues a refresh-request control message. A forecast producer must read the source inventory/sales data and enqueue records with `sku`, `forecast_date`, and `expected_units`; the scaffold intentionally does not deploy that PostgreSQL-connected producer or AWS resources. The worker writes those forecast records to DynamoDB and emits structured JSON logs. Terraform validation is included in CI; deployment is intentionally not automated.

For real AWS, configure credentials using the standard boto3 credential chain and set `AWS_REGION`, `FORECAST_TABLE_NAME`, and `FORECAST_QUEUE_URL`. Leave endpoint overrides empty to use normal AWS endpoints. To point at a custom endpoint, set `AWS_ENDPOINT_URL_DYNAMODB` and/or `AWS_ENDPOINT_URL_SQS`; `AWS_ENDPOINT_URL` is supported as a shared fallback.

```sh
terraform -chdir=terraform init
terraform -chdir=terraform validate
```

Do not run `terraform apply` without reviewing the resources, IAM scope, region, naming, and AWS account first.

