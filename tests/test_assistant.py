import json

import pytest
from fastapi import HTTPException

from app.analytics import TOOL_DEFINITIONS, execute_read_only_tool
from app.assistant import _validate_numeric_claims, answer_query
from app.config import settings
from app.main import app


def test_assistant_exposes_only_read_only_analytics_tools() -> None:
    names = {tool["function"]["name"] for tool in TOOL_DEFINITIONS}

    assert names == {"get_item_inventory", "get_forecast", "get_stockout_summary"}
    assert all(
        tool["function"]["parameters"]["additionalProperties"] is False
        for tool in TOOL_DEFINITIONS
    )


def test_numeric_claim_without_tool_evidence_falls_back_to_tool_data() -> None:
    tool_results = [{"tool": "get_item_inventory", "result": {"sku": "COFFEE", "on_hand": 12}}]

    answer = _validate_numeric_claims("You have 99 bags.", tool_results)

    assert json.loads(answer.split(": ", 1)[1]) == tool_results


def test_numeric_grounding_does_not_treat_dates_as_quantity_evidence() -> None:
    tool_results = [
        {
            "tool": "get_forecast",
            "result": {"forecast_date": "2026-01-03", "expected_units": 9},
        }
    ]

    answer = _validate_numeric_claims("There are 3 units.", tool_results)

    assert json.loads(answer.split(": ", 1)[1]) == tool_results
    assert _validate_numeric_claims("There are 9.0 units.", tool_results) == "There are 9.0 units."


def test_tool_executor_rejects_non_allowlisted_operations() -> None:
    with pytest.raises(HTTPException) as error:
        execute_read_only_tool(None, "delete_inventory", {})  # type: ignore[arg-type]

    assert error.value.status_code == 400


def test_tool_read_returns_inventory_without_mutating_it(client) -> None:
    client.post(
        "/items",
        json={
            "sku": "COFFEE",
            "name": "Coffee beans",
            "opening_stock": 9,
        },
    )
    from app.db import get_session

    session_generator = app.dependency_overrides[get_session]()
    original_session = next(session_generator)
    try:
        result = execute_read_only_tool(original_session, "get_item_inventory", {"sku": "COFFEE"})
    finally:
        session_generator.close()

    assert result["on_hand"] == 9
    assert client.get("/items/COFFEE").json()["on_hand"] == 9


def test_assistant_rejects_unverified_quantity_and_returns_tool_result(
    client, monkeypatch
) -> None:
    client.post(
        "/items",
        json={
            "sku": "COFFEE",
            "name": "Coffee beans",
            "opening_stock": 9,
        },
    )
    from app.db import get_session

    responses = iter(
        [
            {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "tool_calls": [
                                {
                                    "id": "call-1",
                                    "type": "function",
                                    "function": {
                                        "name": "get_item_inventory",
                                        "arguments": '{"sku":"COFFEE"}',
                                    },
                                }
                            ],
                        }
                    }
                ]
            },
            {"choices": [{"message": {"role": "assistant", "content": "There are 91 bags."}}]},
        ]
    )

    class FakeResponse:
        def __init__(self, value):
            self.value = value

        def raise_for_status(self):
            return None

        def json(self):
            return self.value

    class FakeClient:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def post(self, *args, **kwargs):
            return FakeResponse(next(responses))

    monkeypatch.setattr(settings, "openai_api_key", "test-key")
    session_generator = app.dependency_overrides[get_session]()
    session = next(session_generator)
    try:
        result = answer_query(session, "How many bags are available?", client_factory=FakeClient)
    finally:
        session_generator.close()

    assert "91 bags" not in result["answer"]
    assert '"on_hand": 9' in result["answer"]
    assert client.get("/items/COFFEE").json()["on_hand"] == 9

