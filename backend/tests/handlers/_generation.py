import asyncio
from collections.abc import Generator

import orjson
from openai.types.chat import ChatCompletion, ChatCompletionChunk

CONTENT_CHUNK_SIZE = 24
CONTROL_FIELDS = ("intent", "actions", "action")


def sentence_request(request: dict) -> bool:
    return request.get("response_format", {}).get("type") == "json_schema" and not request.get("tools")


def sentence_arguments(arguments: str) -> str:
    try:
        decision = orjson.loads(arguments)
    except orjson.JSONDecodeError:
        return arguments
    if not isinstance(decision, dict):
        return arguments
    if "sentences" in decision:
        raise ValueError("A conversation_turn fake cannot supply sentences instead of speech")
    ordered = {key: decision[key] for key in CONTROL_FIELDS if key in decision}
    if "speech" in decision:
        speech = decision["speech"]
        ordered["sentences"] = [] if speech == "" else [speech]
    if "callback" in decision:
        ordered["callback"] = decision["callback"]
    ordered.update(
        (key, value) for key, value in decision.items() if key not in (*CONTROL_FIELDS, "callback", "speech", "basis")
    )
    if "basis" in decision:
        ordered["basis"] = decision["basis"]
    return orjson.dumps(ordered).decode()


def completion_response(completion: ChatCompletion, request: dict) -> "ChatCompletion | CompletionStream":
    if not sentence_request(request):
        return completion
    completion = completion.model_copy(deep=True)
    for choice in completion.choices:
        message = choice.message
        calls = message.tool_calls or []
        if len(calls) == 1 and calls[0].type == "function" and not message.content:
            function = calls[0].function
            union = "oneOf" in request["response_format"]["json_schema"]["schema"]
            if function.name == "conversation_turn":
                content = sentence_arguments(function.arguments)
                if union:
                    content = '{"kind":"conversation","turn":' + content + "}"
            elif union:
                content = (
                    '{"kind":"external","name":'
                    + orjson.dumps(function.name).decode()
                    + ',"arguments":'
                    + function.arguments
                    + "}"
                )
            else:
                continue
            message.content = content
            message.tool_calls = None
            if choice.finish_reason == "tool_calls":
                choice.finish_reason = "stop"
    if request.get("stream"):
        return CompletionStream(completion, request.get("stream_options", {}).get("include_usage", False))
    return completion


class CompletionStream:
    def __init__(self, completion: ChatCompletion, include_usage: bool) -> None:
        self.closed = False
        self.chunks = self._chunks(completion, include_usage)

    def _chunks(self, completion: ChatCompletion, include_usage: bool) -> Generator[dict]:
        envelope = {
            "id": completion.id,
            "object": "chat.completion.chunk",
            "created": completion.created,
            "model": completion.model,
            "usage": None,
        }
        for choice in completion.choices:
            message = choice.message
            delta = {"role": message.role}
            if message.refusal is not None:
                delta["refusal"] = message.refusal
            if message.tool_calls:
                delta["tool_calls"] = [
                    {"index": index, **call.model_dump(exclude_none=True)}
                    for index, call in enumerate(message.tool_calls)
                ]
            yield {**envelope, "choices": [{"index": choice.index, "delta": delta, "finish_reason": None}]}
            content = message.content or ""
            for offset in range(0, len(content), CONTENT_CHUNK_SIZE):
                yield {
                    **envelope,
                    "choices": [
                        {
                            "index": choice.index,
                            "delta": {"content": content[offset : offset + CONTENT_CHUNK_SIZE]},
                            "finish_reason": None,
                        }
                    ],
                }
            if choice.finish_reason is not None:
                yield {
                    **envelope,
                    "choices": [{"index": choice.index, "delta": {}, "finish_reason": choice.finish_reason}],
                }
        if include_usage and completion.usage is not None:
            yield {**envelope, "choices": [], "usage": completion.usage.model_dump(exclude_none=True)}

    def __aiter__(self) -> "CompletionStream":
        return self

    async def __anext__(self) -> ChatCompletionChunk:
        await asyncio.sleep(0)
        if self.closed:
            raise StopAsyncIteration()
        chunk = next(self.chunks, None)
        if chunk is None:
            raise StopAsyncIteration()
        return ChatCompletionChunk.model_validate(chunk)

    async def close(self) -> None:
        self.closed = True
        self.chunks.close()

    async def __aenter__(self) -> "CompletionStream":
        return self

    async def __aexit__(self, *args) -> None:
        await self.close()
