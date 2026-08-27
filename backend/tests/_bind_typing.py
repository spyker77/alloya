import enum
from datetime import datetime

from sqlalchemy import event
from sqlalchemy.sql.sqltypes import NullType


class BindInvariantError(BaseException):
    pass


def untyped_enum_binds(bind_types: dict, params: dict) -> list[str]:
    return [
        f"{name}={value!r}"
        for name, value in params.items()
        if isinstance(value, enum.Enum) and isinstance(bind_types.get(name), NullType)
    ]


def naive_datetime_binds(bind_types: dict, params: dict) -> list[str]:
    return [
        f"{name}={value!r}"
        for name, value in params.items()
        if isinstance(value, datetime)
        and value.tzinfo is None
        and getattr(bind_types.get(name), "timezone", False) is True
    ]


def install(engine) -> None:
    @event.listens_for(engine.sync_engine, "before_cursor_execute")
    def _enforce_bind_invariants(conn, cursor, statement, parameters, context, executemany):
        compiled = getattr(context, "compiled", None)
        if compiled is None:
            return
        bind_types = {name: bind.type for name, bind in getattr(compiled, "binds", {}).items()}
        for params in getattr(context, "compiled_parameters", None) or []:
            if untyped := untyped_enum_binds(bind_types, params):
                raise BindInvariantError(
                    "An enum member is bound with no type, so its bind processor never runs and Postgres "
                    f"stores the lowercase .value instead of the NAME: {', '.join(untyped)}\n{statement}"
                )
            if naive := naive_datetime_binds(bind_types, params):
                raise BindInvariantError(
                    "A naive datetime is bound to a timestamptz column, so Postgres reads it in the server's "
                    f"timezone instead of UTC: {', '.join(naive)}\n{statement}"
                )
