import json
import re
from collections.abc import Callable
from decimal import Decimal
from typing import Any

import httpx
from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.analytics import TOOL_DEFINITIONS, execute_read_only_tool
from app.config import settings

NUMBER_WORDS = {
    "zero",
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
    "eleven",
    "twelve",
    "thirteen",
    "fourteen",
    "fifteen",
    "sixteen",
    "seventeen",
    "eighteen",
    "nineteen",
    "twenty",
}


def _normalize_number(value: str) -> str:
    suffix = "%" if value.endswith("%") else ""
    numeric = value.removesuffix("%").replace(",", "")
    return format(Decimal(numeric).normalize(), "f") + suffix


def _numbers(value: str) -> set[str]:
    digits = set(
        re.findall(
            r"(?<![\w.])-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?%?(?![\w.])",
            value,
        )
    )
    words = {word.lower() for word in re.findall(r"\b[a-z]+\b", value, re.I)}
    return digits | (words & NUMBER_WORDS)


def _numeric_values(value: Any) -> set[str]:
    if isinstance(value, bool) or value is None:
        return set()
    if isinstance(value, int | float):
        return {_normalize_number(str(value))}
    if isinstance(value, dict):
        return set().union(*(_numeric_values(child) for child in value.values()))
    if isinstance(value, list):
        return set().union(*(_numeric_values(child) for child in value))
    return set()


def _deterministic_fallback(results: list[dict[str, Any]]) -> str:
    return "Verified analytics results: " + json.dumps(results, sort_keys=True)


def _validate_numeric_claims(answer: str, results: list[dict[str, Any]]) -> str:
    answer_numbers = _numbers(answer)
    source_numbers = _numeric_values(results)
    normalized_answer_numbers = {
        _normalize_number(number)
        if number not in NUMBER_WORDS
        else number
        for number in answer_numbers
    }
    if normalized_answer_numbers <= source_numbers:
        return answer
    return _deterministic_fallback(results)


def _call_model(
    client: httpx.Client, messages: list[dict[str, Any]]
) -> dict[str, Any]:
    try:
        response = client.post(
            f"{settings.openai_base_url.rstrip('/')}/chat/completions",
            headers={"Authorization": f"Bearer {settings.openai_api_key}"},
            json={
                "model": settings.openai_model,
                "messages": messages,
                "tools": TOOL_DEFINITIONS,
                "tool_choice": "auto",
            },
        )
        response.raise_for_status()
        body = response.json()
        if not isinstance(body, dict):
            raise HTTPException(status_code=502, detail="Assistant provider returned invalid JSON")
        return body
    except httpx.HTTPError as error:
        raise HTTPException(status_code=502, detail="Assistant provider request failed") from error
    except ValueError as error:
        raise HTTPException(
            status_code=502, detail="Assistant provider returned invalid JSON"
        ) from error


def answer_query(
    session: Session,
    question: str,
    client_factory: Callable[[], httpx.Client] = httpx.Client,
) -> dict[str, Any]:
    if not settings.openai_api_key:
        raise HTTPException(status_code=503, detail="OPENAI_API_KEY is not configured")

    messages: list[dict[str, Any]] = [
        {
            "role": "system",
            "content": (
                "Answer inventory questions only from the read-only analytics tools. "
                "Never invent quantities, use outside knowledge for stock facts, or request "
                "mutations. If the tools do not provide an answer, say that the data "
                "is unavailable."
            ),
        },
        {"role": "user", "content": question},
    ]
    results: list[dict[str, Any]] = []
    for _ in range(3):
        with client_factory() as client:
            response = _call_model(client, messages)
        choices = response.get("choices", [])
        if (
            not isinstance(choices, list)
            or not choices
            or not isinstance(choices[0], dict)
            or not isinstance(choices[0].get("message"), dict)
        ):
            raise HTTPException(status_code=502, detail="Assistant provider response is incomplete")
        message = choices[0]["message"]
        calls = message.get("tool_calls", [])
        if not isinstance(calls, list):
            raise HTTPException(
                status_code=502, detail="Assistant provider returned invalid tool calls"
            )
        if not calls:
            answer = message.get("content")
            if answer is None:
                answer = "The available analytics tools returned no answer."
            if not isinstance(answer, str):
                raise HTTPException(
                    status_code=502, detail="Assistant provider returned invalid content"
                )
            return {
                "answer": _validate_numeric_claims(answer, results),
                "tool_results": results,
            }

        messages.append(message)
        for call in calls:
            if not isinstance(call, dict) or not isinstance(call.get("function"), dict):
                raise HTTPException(
                    status_code=502, detail="Assistant provider returned invalid tool call"
                )
            function = call.get("function", {})
            name = function.get("name")
            if not isinstance(name, str):
                raise HTTPException(
                    status_code=502, detail="Assistant provider returned invalid tool name"
                )
            try:
                arguments = json.loads(function.get("arguments", "{}"))
            except (TypeError, json.JSONDecodeError) as error:
                raise HTTPException(
                    status_code=502, detail="Assistant provider returned invalid tool arguments"
                ) from error
            if not isinstance(arguments, dict):
                raise HTTPException(
                    status_code=502, detail="Assistant provider returned invalid tool arguments"
                )
            try:
                result = execute_read_only_tool(session, name, arguments)
            except HTTPException as error:
                if error.status_code == 400:
                    raise HTTPException(
                        status_code=502, detail="Assistant requested an invalid analytics tool"
                    ) from error
                raise
            results.append({"tool": name, "result": result})
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call.get("id", ""),
                    "content": json.dumps(result, sort_keys=True),
                }
            )

    return {
        "answer": _deterministic_fallback(results)
        if results
        else "The analytics tools did not return results.",
        "tool_results": results,
    }

