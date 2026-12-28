from __future__ import annotations

from typing import Final
from unittest.mock import patch

import pytest

import litellm
from litellm.litellm_core_utils.exception_mapping_utils import exception_type
from litellm.litellm_core_utils.llm_response_utils.convert_dict_to_response import (
    convert_to_model_response_object,
)
from litellm.llms.openai.common_utils import OpenAIError
from litellm.router import Router
from litellm.types.utils import Choices, Message, ModelResponse


@pytest.mark.parametrize(
    ("raw_code", "expected_status"),
    [
        ("capacity_exhausted", 500),
        ("service_unavailable", 500),
        ("", 500),
        ("503", 503),
        (" 429 ", 429),
        ("400", 400),
        (500, 500),
        (429, 429),
        (400, 400),
        (True, 500),
        (10001, 500),
        ({"nested": 503}, 500),
        (None, 422),
    ],
)
def test_convert_to_model_response_object_normalizes_error_code(
    raw_code: object,
    expected_status: int,
) -> None:
    with pytest.raises(Exception, match=r"^$") as exc_info:
        convert_to_model_response_object(
            response_object={
                "error": {
                    "message": "model is temporarily at capacity. Retry in a few seconds.",
                    "code": raw_code,
                }
            },
            model_response_object=ModelResponse(),
            stream=False,
        )

    status_code: Final[object] = getattr(exc_info.value, "status_code", None)
    assert type(status_code) is int
    assert status_code == expected_status


@pytest.mark.parametrize(
    ("status_code", "expected"),
    [
        (500, True),
        (503, True),
        (408, True),
        (409, True),
        (429, True),
        (400, False),
        (401, False),
        (403, False),
        (404, False),
        (422, False),
        ("503", True),
        (" 429 ", True),
        ("400", False),
        ("404", False),
        ("capacity_exhausted", True),
        ("", True),
        (True, True),
        (None, True),
    ],
)
def test_should_retry_handles_non_int_status_codes(status_code: object, expected: bool) -> None:
    assert litellm.should_retry(status_code) is expected


@pytest.mark.asyncio
async def test_router_retries_and_falls_back_on_provider_string_error_code() -> None:
    router: Final = Router(
        model_list=[
            {
                "model_name": "primary-model",
                "litellm_params": {"model": "openai/primary-model", "api_key": "test-key"},
            },
            {
                "model_name": "fallback-model",
                "litellm_params": {"model": "openai/fallback-model", "api_key": "test-key"},
            },
        ],
        fallbacks=[{"primary-model": ["fallback-model"]}],
        num_retries=1,
        retry_after=0,
    )
    calls: Final[list[str]] = []  # mutable-ok: test call trace

    async def fake_make_call(original_function: object, *args: object, **kwargs: object) -> ModelResponse:
        model_name: Final = str(kwargs["model"])
        calls.append(model_name)
        if model_name == "primary-model":
            try:
                convert_to_model_response_object(
                    response_object={
                        "error": {
                            "message": "model is temporarily at capacity. Retry in a few seconds.",
                            "code": "capacity_exhausted",
                        }
                    },
                    model_response_object=ModelResponse(),
                )
            except Exception as exc:
                openai_err: Final = OpenAIError(
                    status_code=getattr(exc, "status_code", 500),
                    message=getattr(exc, "message", str(exc)),
                )
                raise exception_type(
                    model=model_name,
                    original_exception=openai_err,
                    custom_llm_provider="openai",
                )
        return ModelResponse(
            id="fallback-ok",
            model="fallback-model",
            choices=[Choices(index=0, message=Message(role="assistant", content="recovered"))],
        )

    with (
        patch.object(router, "make_call", side_effect=fake_make_call),
        patch.object(router, "_time_to_sleep_before_retry", return_value=0),
    ):
        response: Final = await router.acompletion(
            model="primary-model",
            messages=[{"role": "user", "content": "hi"}],
        )

    assert response.id == "fallback-ok"
    assert calls == ["primary-model", "primary-model", "fallback-model"]


@pytest.mark.asyncio
async def test_router_retries_transient_string_error_code_and_recovers() -> None:
    router: Final = Router(
        model_list=[
            {
                "model_name": "primary-model",
                "litellm_params": {"model": "openai/primary-model", "api_key": "test-key"},
            },
        ],
        num_retries=1,
        retry_after=0,
    )
    calls: Final[list[str]] = []  # mutable-ok: test call trace

    async def fake_make_call(original_function: object, *args: object, **kwargs: object) -> ModelResponse:
        model_name: Final = str(kwargs["model"])
        calls.append(model_name)
        if len(calls) == 1:
            raise litellm.APIError(
                status_code="capacity_exhausted",  # pyright: ignore[reportArgumentType]  # regression: non-int status_code
                message="model is temporarily at capacity. Retry in a few seconds.",
                llm_provider="openai",
                model=model_name,
            )
        return ModelResponse(
            id="retry-ok",
            model="primary-model",
            choices=[Choices(index=0, message=Message(role="assistant", content="recovered"))],
        )

    with (
        patch.object(router, "make_call", side_effect=fake_make_call),
        patch.object(router, "_time_to_sleep_before_retry", return_value=0),
    ):
        response: Final = await router.acompletion(
            model="primary-model",
            messages=[{"role": "user", "content": "hi"}],
        )

    assert response.id == "retry-ok"
    assert calls == ["primary-model", "primary-model"]


@pytest.mark.asyncio
async def test_router_does_not_retry_4xx_string_error_code() -> None:
    router: Final = Router(
        model_list=[
            {
                "model_name": "primary-model",
                "litellm_params": {"model": "openai/primary-model", "api_key": "test-key"},
            },
        ],
        num_retries=2,
        retry_after=0,
    )
    calls: Final[list[str]] = []  # mutable-ok: test call trace

    async def fake_make_call(original_function: object, *args: object, **kwargs: object) -> ModelResponse:
        model_name: Final = str(kwargs["model"])
        calls.append(model_name)
        try:
            convert_to_model_response_object(
                response_object={"error": {"message": "invalid request", "code": "400"}},
                model_response_object=ModelResponse(),
            )
        except Exception as exc:
            openai_err: Final = OpenAIError(
                status_code=getattr(exc, "status_code", 500),
                message=getattr(exc, "message", str(exc)),
            )
            raise exception_type(
                model=model_name,
                original_exception=openai_err,
                custom_llm_provider="openai",
            )
        raise AssertionError("unreachable")

    with (
        patch.object(router, "make_call", side_effect=fake_make_call),
        patch.object(router, "_time_to_sleep_before_retry", return_value=0),
        pytest.raises(litellm.BadRequestError),
    ):
        await router.acompletion(
            model="primary-model",
            messages=[{"role": "user", "content": "hi"}],
        )

    assert calls == ["primary-model"]
