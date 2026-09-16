import os
from dataclasses import asdict, dataclass
from typing import Any

import orjson
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

OUTPUT_TOOL = "final_result"  # pydantic-ai names EVERY agent's structured-output tool this
MARKER = "e2e-fake"


def _resolve(schema: dict, defs: dict) -> dict:
    ref = schema.get("$ref")
    if ref:
        return defs.get(ref.rsplit("/", 1)[-1], {})
    branches = schema.get("anyOf") or []
    return _resolve(branches[0], defs) if branches else schema


def _string(schema: dict) -> str:
    value = MARKER.ljust(schema.get("minLength", 0), "-")
    maximum = schema.get("maxLength")
    return value[:maximum] if maximum is not None else value


def _number(schema: dict) -> float:
    return max(schema.get("minimum", 0.0), min(schema.get("maximum", 0.0), 0.0))


def _satisfy(schema: dict, defs: dict) -> Any:
    if "default" in schema:
        return schema["default"]
    schema = _resolve(schema, defs)
    if "default" in schema:
        return schema["default"]
    if "enum" in schema:
        return schema["enum"][0]
    match schema.get("type"):
        case "string":
            return _string(schema)
        case "integer":
            return int(_number(schema))
        case "number":
            return _number(schema)
        case "boolean":
            return False
        case "array":
            return [_satisfy(schema.get("items", {}), defs) for _ in range(schema.get("minItems", 0))]
        case "object":
            return {name: _satisfy(spec, defs) for name, spec in schema.get("properties", {}).items()}
        case _:
            return None


def _arguments(parameters: dict, overrides: dict) -> str:
    defs = parameters.get("$defs", {})
    properties = parameters.get("properties", {})
    payload = {name: _satisfy(spec, defs) for name, spec in properties.items()}
    payload.update({name: value for name, value in overrides.items() if name in properties})
    return orjson.dumps(payload).decode()


def _completion(tool_name: str | None, arguments: str) -> dict:
    message: dict = {"role": "assistant", "content": None if tool_name else arguments}
    if tool_name:
        message["tool_calls"] = [
            {"id": "call_fake", "type": "function", "function": {"name": tool_name, "arguments": arguments}}
        ]
    return {
        "id": "chatcmpl-fake",
        "object": "chat.completion",
        "created": 0,
        "model": "fake-classifier",
        "choices": [{"index": 0, "message": message, "finish_reason": "tool_calls" if tool_name else "stop"}],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    }


def _env_list(name: str) -> list[str]:
    return [item for item in os.environ.get(name, "").split(",") if item]


SHAPE_PATH = "/shape"


@dataclass(frozen=True)
class ClassifierShape:
    action: str = "stay"
    target_index: int = 0
    confidence: float = 0.95
    actions: tuple[str, ...] = ()
    pending_actions: tuple[str, ...] = ()
    target_sequence: tuple[int, ...] = ()

    @classmethod
    def from_env(cls) -> "ClassifierShape":
        return cls(
            action=os.environ.get("FAKE_CLASSIFIER_ACTION", "stay"),
            target_index=int(os.environ.get("FAKE_CLASSIFIER_TARGET_INDEX", "0")),
            confidence=float(os.environ.get("FAKE_CLASSIFIER_CONFIDENCE", "0.95")),
            actions=tuple(_env_list("FAKE_CLASSIFIER_ACTIONS")),
            pending_actions=tuple(_env_list("FAKE_CLASSIFIER_PENDING_ACTIONS")),
            target_sequence=tuple(int(i) for i in _env_list("FAKE_CLASSIFIER_TARGET_SEQUENCE")),
        )

    @classmethod
    def parse(cls, payload: dict) -> "ClassifierShape":
        unknown = set(payload) - set(cls.__dataclass_fields__)
        if unknown:
            raise ValueError(f"unknown shape fields: {sorted(unknown)}")
        merged = {**asdict(cls.from_env()), **payload}
        return cls(
            action=str(merged["action"]),
            target_index=int(merged["target_index"]),
            confidence=float(merged["confidence"]),
            actions=tuple(str(item) for item in merged["actions"]),
            pending_actions=tuple(str(item) for item in merged["pending_actions"]),
            target_sequence=tuple(int(item) for item in merged["target_sequence"]),
        )

    def as_dict(self) -> dict:
        return {
            "action": self.action,
            "target_index": self.target_index,
            "confidence": self.confidence,
            "actions": list(self.actions),
            "pending_actions": list(self.pending_actions),
            "target_sequence": list(self.target_sequence),
        }

    def overrides(self) -> dict:
        return {
            "action": self.action,
            "target_index": self.target_index,
            "confidence": self.confidence,
            "reason": MARKER,
            "actions": list(self.actions),
            "pending_actions": list(self.pending_actions),
        }


def build_app(
    action: str = "",
    target_index: int = 0,
    confidence: float = 0.0,
    actions: list[str] | None = None,
    pending_actions: list[str] | None = None,
    target_sequence: list[int] | None = None,
) -> Starlette:
    initial = ClassifierShape.from_env().as_dict()
    if action:
        initial["action"] = action
    if target_index:
        initial["target_index"] = target_index
    if confidence:
        initial["confidence"] = confidence
    if actions is not None:
        initial["actions"] = list(actions)
    if pending_actions is not None:
        initial["pending_actions"] = list(pending_actions)
    if target_sequence is not None:
        initial["target_sequence"] = list(target_sequence)
    state = {"shape": ClassifierShape.parse(initial), "consumed": 0}

    async def chat_completions(request: Request) -> JSONResponse:
        body = await request.json()
        tools = body.get("tools") or []
        output_tool = next((t["function"] for t in tools if t.get("function", {}).get("name") == OUTPUT_TOOL), None)
        if output_tool is None:
            return JSONResponse(_completion(None, MARKER))
        parameters = output_tool.get("parameters", {})
        shape: ClassifierShape = state["shape"]
        call_overrides = shape.overrides()
        if shape.target_sequence and "target_index" in parameters.get("properties", {}):
            position = min(state["consumed"], len(shape.target_sequence) - 1)
            call_overrides["target_index"] = shape.target_sequence[position]
            state["consumed"] += 1
        return JSONResponse(_completion(OUTPUT_TOOL, _arguments(parameters, call_overrides)))

    async def shape(request: Request) -> JSONResponse:
        if request.method == "POST":
            try:
                state["shape"] = ClassifierShape.parse(await request.json())
            except (ValueError, TypeError) as exc:
                return JSONResponse({"error": str(exc)}, status_code=400)
            state["consumed"] = 0
        return JSONResponse({"shape": state["shape"].as_dict(), "consumed": state["consumed"]})

    return Starlette(
        routes=[
            Route("/v1/chat/completions", chat_completions, methods=["POST"]),
            Route(SHAPE_PATH, shape, methods=["GET", "POST"]),
        ]
    )


if __name__ == "__main__":
    import sys

    import uvicorn

    port = int(sys.argv[1]) if len(sys.argv) > 1 else 9102
    host = sys.argv[2] if len(sys.argv) > 2 else "0.0.0.0"
    uvicorn.run(build_app(), host=host, port=port, log_level="warning")
