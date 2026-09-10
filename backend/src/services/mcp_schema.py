import math
from collections.abc import Iterator
from functools import lru_cache
from typing import Any

import orjson
from jsonschema import Draft202012Validator, SchemaError, ValidationError
from jsonschema.validators import validator_for
from referencing import Registry, Resource
from referencing.exceptions import Unresolvable
from referencing.jsonschema import DRAFT202012, UnknownDialect, specification_with

MCP_MAX_SCHEMA_BYTES = 8192
MCP_MAX_SCHEMA_DEPTH = 8
MCP_MAX_SCHEMA_EXPANSIONS = 256
MCP_SCHEMA_CACHE_SIZE = 256
MCP_MAX_ARGUMENT_BYTES = 16 * 1024
MCP_MAX_VALUE_BYTES = 4 * 1024 * 1024
MCP_MAX_VALUE_DEPTH = 32
MCP_MAX_VALUE_NODES = 2048
MCP_UNSUPPORTED_SCHEMA_KEYWORDS = frozenset(
    {
        "pattern",
        "patternProperties",
        "$dynamicRef",
        "$recursiveRef",
        "$vocabulary",
    }
)


class McpSchemaError(ValueError):
    pass


class McpArgumentsError(ValueError):
    pass


def _bounded_json(value: Any, max_bytes: int, max_depth: int) -> bytes:
    pending = [(value, 0)]
    nodes = 0
    string_bytes = 0
    while pending:
        node, depth = pending.pop()
        nodes += 1
        if depth > max_depth or nodes > MCP_MAX_VALUE_NODES:
            raise McpSchemaError("Превышена допустимая сложность данных")
        if isinstance(node, dict):
            if len(node) > MCP_MAX_VALUE_NODES or any(not isinstance(key, str) for key in node):
                raise McpSchemaError("Некорректный объект JSON")
            pending.extend((item, depth + 1) for item in node.values())
            string_bytes += sum(len(key) for key in node)
        elif isinstance(node, list):
            if len(node) > MCP_MAX_VALUE_NODES:
                raise McpSchemaError("Превышена допустимая сложность данных")
            pending.extend((item, depth + 1) for item in node)
        elif isinstance(node, float):
            if not math.isfinite(node):
                raise McpSchemaError("Некорректное число JSON")
        elif not isinstance(node, str | int | bool | type(None)):
            raise McpSchemaError("Некорректное значение JSON")
        if isinstance(node, str):
            string_bytes += len(node)
        if string_bytes > max_bytes:
            raise McpSchemaError("Превышен допустимый размер данных")
    try:
        encoded = orjson.dumps(value)
    except (TypeError, RecursionError) as exc:
        raise McpSchemaError("Некорректные данные JSON") from exc
    if len(encoded) > max_bytes:
        raise McpSchemaError("Превышен допустимый размер данных")
    return encoded


def _check_resources(schema: dict) -> None:
    if "$schema" in schema and (not isinstance(schema["$schema"], str) or validator_for(schema, default=None) is None):
        raise McpSchemaError("Неподдерживаемая версия схемы")
    validator_for(schema).check_schema(schema)
    root = Resource.from_contents(schema, default_specification=DRAFT202012)
    resolver = Registry().resolver_with_root(root)
    pending = [(root, resolver, frozenset(), Draft202012Validator)]
    expansions = 0
    while pending:
        resource, scope, ancestors, parent_validator = pending.pop()
        expansions += 1
        node = resource.contents
        if expansions > MCP_MAX_SCHEMA_EXPANSIONS or len(ancestors) > MCP_MAX_SCHEMA_DEPTH or id(node) in ancestors:
            raise McpSchemaError("Схема содержит цикл или слишком много ссылок")
        if isinstance(node, bool):
            continue
        if not isinstance(node, dict):
            raise McpSchemaError("Ссылка должна вести на схему")
        if MCP_UNSUPPORTED_SCHEMA_KEYWORDS.intersection(node):
            raise McpSchemaError("Схема содержит неподдерживаемые ограничения")
        validator_cls = validator_for(node, default=parent_validator)
        if "$schema" in node and validator_for(node, default=None) is None:
            raise McpSchemaError("Неподдерживаемая версия схемы")
        validator_cls.check_schema(node)
        ancestors = ancestors | {id(node)}
        pending.extend(
            (child, scope.in_subresource(child), ancestors, validator_cls) for child in resource.subresources()
        )
        if "$ref" in node:
            ref = node["$ref"]
            if not isinstance(ref, str):
                raise McpSchemaError("Некорректная ссылка в схеме")
            resolved = scope.lookup(ref)
            dialect = validator_cls.META_SCHEMA.get("$id", validator_cls.META_SCHEMA.get("id"))
            target = Resource.from_contents(resolved.contents, default_specification=specification_with(dialect))
            pending.append((target, resolved.resolver, ancestors, validator_cls))


def validate_tool_schema(schema: Any) -> dict:
    if not isinstance(schema, dict):
        raise McpSchemaError("Схема инструмента должна быть объектом")
    accepted = orjson.loads(_bounded_json(schema, MCP_MAX_SCHEMA_BYTES, MCP_MAX_SCHEMA_DEPTH))
    try:
        _check_resources(accepted)
    except (SchemaError, Unresolvable, UnknownDialect, ValueError, TypeError, RecursionError) as exc:
        if isinstance(exc, McpSchemaError):
            raise
        raise McpSchemaError("Некорректная или неподдерживаемая схема инструмента") from exc
    return accepted


class LocalToolValidator:
    def __init__(self, schema: Any) -> None:
        accepted = validate_tool_schema(schema)
        self.validator = validator_for(accepted)(accepted, registry=Registry())

    def iter_errors(self, value: Any) -> Iterator[ValidationError]:
        _bounded_json(value, MCP_MAX_VALUE_BYTES, MCP_MAX_VALUE_DEPTH)
        error = next(self.validator.iter_errors(value), None)
        if error is not None:
            yield error

    def validate_arguments(self, arguments: Any) -> None:
        try:
            _bounded_json(arguments, MCP_MAX_ARGUMENT_BYTES, MCP_MAX_VALUE_DEPTH)
            if not isinstance(arguments, dict) or next(self.validator.iter_errors(arguments), None) is not None:
                raise McpArgumentsError("Аргументы не соответствуют схеме инструмента")
        except (McpSchemaError, Unresolvable, RecursionError) as exc:
            raise McpArgumentsError("Некорректные или слишком сложные аргументы инструмента") from exc


@lru_cache(maxsize=MCP_SCHEMA_CACHE_SIZE)
def _compiled_tool_validator(encoded: bytes) -> LocalToolValidator:
    return LocalToolValidator(orjson.loads(encoded))


def validate_tool_arguments(schema: Any, arguments: Any) -> None:
    encoded = _bounded_json(schema, MCP_MAX_SCHEMA_BYTES, MCP_MAX_SCHEMA_DEPTH)
    _compiled_tool_validator(encoded).validate_arguments(arguments)
