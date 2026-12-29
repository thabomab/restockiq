from datetime import date, timedelta

from fastapi.testclient import TestClient


def create_item(client: TestClient, **overrides: object) -> None:
    payload = {
        "sku": "COFFEE",
        "name": "Coffee beans",
        "opening_stock": 20,
        "lead_time_days": 2,
        "target_cover_days": 4,
    }
    payload.update(overrides)
    response = client.post("/items", json=payload)
    assert response.status_code == 201


def test_idempotent_movement_replay_does_not_change_stock_twice(client: TestClient) -> None:
    create_item(client)
    headers = {"Idempotency-Key": "order-123"}
    body = {"delta": -3, "reason": "sale"}

    first = client.post("/items/COFFEE/movements", headers=headers, json=body)
    replay = client.post("/items/COFFEE/movements", headers=headers, json=body)

    assert first.status_code == 201
    assert replay.status_code == 200
    assert first.json()["id"] == replay.json()["id"]
    assert client.get("/items/COFFEE").json()["on_hand"] == 17


def test_idempotency_key_cannot_be_reused_for_another_operation(client: TestClient) -> None:
    create_item(client)
    headers = {"Idempotency-Key": "same-key"}
    client.post(
        "/items/COFFEE/movements",
        headers=headers,
        json={"delta": -2, "reason": "sale"},
    )

    response = client.post(
        "/items/COFFEE/movements",
        headers=headers,
        json={"delta": 5, "reason": "restock"},
    )

    assert response.status_code == 409
    assert client.get("/items/COFFEE").json()["on_hand"] == 18


def test_stockout_sales_are_excluded_from_weekday_forecast(client: TestClient) -> None:
    create_item(client)
    today = date.today()
    non_stockout_day = today - timedelta(days=7)
    stockout_day = today - timedelta(days=14)
    for sales_date, units, stockout in (
        (non_stockout_day, 10, False),
        (stockout_day, 0, True),
    ):
        response = client.post(
            "/items/COFFEE/sales",
            json={
                "sales_date": sales_date.isoformat(),
                "sold_units": units,
                "stockout": stockout,
            },
        )
        assert response.status_code == 204

    forecast = client.get("/items/COFFEE/forecast")

    assert forecast.status_code == 200
    assert forecast.json()["average_daily_demand"] == 10.0
    assert forecast.json()["recommended_order_units"] == 40


def test_forecast_requires_lead_time_and_target_cover(client: TestClient) -> None:
    create_item(client, lead_time_days=None, target_cover_days=None)
    client.post(
        "/items/COFFEE/sales",
        json={
            "sales_date": date.today().isoformat(),
            "sold_units": 5,
            "stockout": False,
        },
    )

    response = client.get("/items/COFFEE/forecast")

    assert response.status_code == 422
    assert "lead_time_days" in response.json()["detail"]

