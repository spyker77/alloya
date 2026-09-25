from datetime import UTC, datetime

from sqlalchemy import DateTime, String
from sqlalchemy.sql.sqltypes import NullType

from src.enums.telephony import EndCallReasonEnum
from tests._bind_typing import BindInvariantError, naive_datetime_binds, untyped_enum_binds


def test_the_tripwire_cannot_be_swallowed_by_a_fail_soft_except_exception():
    assert issubclass(BindInvariantError, BaseException)
    assert not issubclass(BindInvariantError, Exception)


def test_an_untyped_enum_bind_is_flagged_and_a_typed_one_is_not():
    member = EndCallReasonEnum.SILENCE_TIMEOUT

    assert untyped_enum_binds({"r": NullType()}, {"r": member}) == [f"r={member!r}"]
    assert untyped_enum_binds({"r": String()}, {"r": member}) == []
    assert untyped_enum_binds({"r": NullType()}, {"r": "silence_timeout"}) == []


def test_a_naive_datetime_into_timestamptz_is_flagged_and_an_aware_one_is_not():
    naive = datetime(2026, 2, 2)  # noqa: DTZ001 — the naive value IS the specimen under test
    aware = datetime(2026, 2, 2, tzinfo=UTC)
    tz_col = DateTime(timezone=True)

    assert naive_datetime_binds({"ts": tz_col}, {"ts": naive}) == [f"ts={naive!r}"]
    assert naive_datetime_binds({"ts": tz_col}, {"ts": aware}) == []
    assert naive_datetime_binds({"ts": DateTime(timezone=False)}, {"ts": naive}) == []
