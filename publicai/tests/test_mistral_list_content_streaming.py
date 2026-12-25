from __future__ import annotations

import time
from typing import Final

import pytest

from litellm.litellm_core_utils.litellm_logging import Logging
from litellm.litellm_core_utils.streaming_handler import CustomStreamWrapper
from litellm.llms.mistral.chat.transformation import MistralChatResponseIterator
from litellm.types.utils import Delta, ModelResponseStream, StreamingChoices


def test_mistral_streaming_chunk_preserves_reference_and_grounding_blocks() -> None:
    iterator: Final = MistralChatResponseIterator(streaming_response=iter([]), sync_stream=True, json_mode=False)
    streamed_chunk: Final = {
        "id": "chunk-grounded-1",
        "object": "chat.completion.chunk",
        "created": 123456,
        "model": "mistral-large-2512",
        "choices": [
            {
                "index": 0,
                "delta": {
                    "content": [
                        {"type": "text", "text": "According to recent findings "},
                        {"type": "reference", "reference": {"url": "https://example.com/source"}},
                    ],
                },
                "finish_reason": None,
            }
        ],
    }

    parsed_chunk: Final = iterator.chunk_parser(streamed_chunk)
    delta: Final = parsed_chunk.choices[0].delta
    assert isinstance(delta.content, list)
    assert len(delta.content) == 2
    assert delta.content[0] == {"type": "text", "text": "According to recent findings "}
    assert delta.content[1] == {"type": "reference", "reference": {"url": "https://example.com/source"}}


def test_mistral_streaming_chunk_still_normalizes_thinking_and_text_only_lists() -> None:
    iterator: Final = MistralChatResponseIterator(streaming_response=iter([]), sync_stream=True, json_mode=False)
    streamed_chunk: Final = {
        "id": "chunk-thinking-1",
        "object": "chat.completion.chunk",
        "created": 123456,
        "model": "mistral-large-2512",
        "choices": [
            {
                "index": 0,
                "delta": {
                    "content": [
                        {"type": "thinking", "thinking": [{"type": "text", "text": "Step 1"}]},
                        {"type": "text", "text": "Hello"},
                    ],
                },
                "finish_reason": None,
            }
        ],
    }

    parsed_chunk: Final = iterator.chunk_parser(streamed_chunk)
    delta: Final = parsed_chunk.choices[0].delta
    assert delta.content == "Hello"
    assert delta.thinking_blocks is not None
    assert delta.reasoning_content == "Step 1"


def _build_list_content_chunks() -> tuple[ModelResponseStream, ModelResponseStream, ModelResponseStream]:
    chunk1: Final = ModelResponseStream(
        id="chatcmpl-test-1",
        choices=[
            StreamingChoices(
                index=0,
                delta=Delta(
                    role="assistant",
                    content=[
                        {"type": "text", "text": "Paris is "},
                        {"type": "reference", "url": "http://example.com"},
                    ],
                ),
                finish_reason=None,
            )
        ],
    )
    chunk2: Final = ModelResponseStream(
        id="chatcmpl-test-2",
        choices=[
            StreamingChoices(
                index=0,
                delta=Delta(
                    content=[
                        {"type": "text", "text": "the capital."},
                        {"type": "reference", "url": "http://example.com"},
                    ]
                ),
                finish_reason=None,
            )
        ],
    )
    chunk3: Final = ModelResponseStream(
        id="chatcmpl-test-3",
        choices=[StreamingChoices(index=0, delta=Delta(), finish_reason="stop")],
    )
    return (chunk1, chunk2, chunk3)


def _build_logging_obj(*, call_type: str) -> Logging:
    return Logging(
        model="mistralai/mistral-large-2512",
        messages=[{"role": "user", "content": "hi"}],
        stream=True,
        call_type=call_type,
        start_time=time.time(),
        litellm_call_id="publicai-test-call-id",
        function_id="publicai-test-fn-id",
    )


def test_is_chunk_non_empty_supports_list_content() -> None:
    handler: Final = CustomStreamWrapper(
        completion_stream=None,
        model="mistralai/mistral-large-2512",
        custom_llm_provider="openai",
        logging_obj=_build_logging_obj(call_type="completion"),
    )
    empty_model_response: Final = ModelResponseStream(
        id="chatcmpl-empty",
        choices=[StreamingChoices(index=0, delta=Delta(), finish_reason=None)],
    )
    assert (
        handler.is_chunk_non_empty(
            completion_obj={"content": [{"type": "reference", "url": "http://example.com"}]},
            model_response=empty_model_response,
            response_obj={},
        )
        is True
    )
    assert (
        handler.is_chunk_non_empty(
            completion_obj={"content": []},
            model_response=empty_model_response,
            response_obj={},
        )
        is False
    )


@pytest.mark.asyncio
async def test_custom_stream_wrapper_async_handles_list_content_deltas() -> None:
    chunks: Final = _build_list_content_chunks()

    async def async_iter():
        for chunk in chunks:
            yield chunk

    handler: Final = CustomStreamWrapper(
        completion_stream=async_iter(),
        model="mistralai/mistral-large-2512",
        custom_llm_provider="openai",
        logging_obj=_build_logging_obj(call_type="acompletion"),
    )
    received: Final[list[ModelResponseStream]] = [chunk async for chunk in handler]

    assert len(received) == 3
    assert received[0].choices[0].delta.content == [
        {"type": "text", "text": "Paris is "},
        {"type": "reference", "url": "http://example.com"},
    ]
    assert received[1].choices[0].delta.content == [
        {"type": "text", "text": "the capital."},
        {"type": "reference", "url": "http://example.com"},
    ]
    assert received[2].choices[0].finish_reason == "stop"
    assert handler.response_uptil_now == "Paris is the capital."


def test_custom_stream_wrapper_sync_handles_list_content_deltas() -> None:
    chunks: Final = _build_list_content_chunks()
    handler: Final = CustomStreamWrapper(
        completion_stream=iter(chunks),
        model="mistralai/mistral-large-2512",
        custom_llm_provider="openai",
        logging_obj=_build_logging_obj(call_type="completion"),
    )
    received: Final[list[ModelResponseStream]] = list(handler)

    assert len(received) == 3
    assert received[0].choices[0].delta.content == [
        {"type": "text", "text": "Paris is "},
        {"type": "reference", "url": "http://example.com"},
    ]
    assert handler.response_uptil_now == "Paris is the capital."
