from datetime import UTC, datetime
from unittest.mock import patch
from uuid import UUID

from src.enums.common import WorkspaceRoleEnum
from src.mcp_server import MCP_DEDUP_WINDOW_SECONDS, McpPrincipal, _principal_ctx, make_call


def at(hour: int, minute: int, second: int) -> datetime:
    return datetime(2026, 8, 15, hour, minute, second, tzinfo=UTC)


def login(test_user):
    _principal_ctx.set(
        McpPrincipal(
            workspace_id=test_user.workspace_id,
            role=WorkspaceRoleEnum.OWNER,
            email_verified=True,
        )
    )
    return test_user


async def place(number: str, assistant_id: str, moment: datetime, context: str | None = None):
    with patch("src.mcp_server.utcnow", return_value=moment):
        return await make_call(called_number=number, assistant_id=UUID(assistant_id), context=context)


async def test_two_seconds_across_a_minute_boundary_is_still_one_dial(test_user, create_assistant, create_phone_number):
    as_owner = login(test_user)
    await create_phone_number(owner=test_user)
    assistant = await create_assistant(owner=as_owner)
    number = "+70001112233"

    first = await place(number, str(assistant.id), at(10, 0, 59))
    second = await place(number, str(assistant.id), at(10, 1, 1))

    assert first.call_id == second.call_id


async def test_a_repeat_well_after_the_window_really_dials_again(test_user, create_assistant, create_phone_number):
    as_owner = login(test_user)
    await create_phone_number(owner=test_user)
    assistant = await create_assistant(owner=as_owner)
    number = "+70001112244"

    first = await place(number, str(assistant.id), at(10, 0, 0))
    later = await place(number, str(assistant.id), at(10, 3 * MCP_DEDUP_WINDOW_SECONDS // 60, 0))

    assert first.call_id != later.call_id


async def test_a_replay_says_so_instead_of_claiming_a_fresh_queue(test_user, create_assistant, create_phone_number):
    as_owner = login(test_user)
    await create_phone_number(owner=test_user)
    assistant = await create_assistant(owner=as_owner)
    number = "+70001112255"

    first = await place(number, str(assistant.id), at(11, 0, 10))
    repeat = await place(number, str(assistant.id), at(11, 0, 20))

    assert repeat.call_id == first.call_id
    assert repeat.message != first.message


async def test_a_different_number_is_never_collapsed(test_user, create_assistant, create_phone_number):
    as_owner = login(test_user)
    await create_phone_number(owner=test_user)
    assistant = await create_assistant(owner=as_owner)

    first = await place("+70001112266", str(assistant.id), at(12, 0, 5))
    other = await place("+70001112277", str(assistant.id), at(12, 0, 6))

    assert first.call_id != other.call_id


async def test_a_different_assistant_is_never_collapsed(test_user, create_assistant, create_phone_number):
    as_owner = login(test_user)
    await create_phone_number(owner=test_user)
    one = await create_assistant(owner=as_owner)
    two = await create_assistant(owner=as_owner)
    number = "+70001112288"

    first = await place(number, str(one.id), at(13, 0, 5))
    other = await place(number, str(two.id), at(13, 0, 6))

    assert first.call_id != other.call_id


async def test_a_different_context_is_a_different_call_not_a_replay(test_user, create_assistant, create_phone_number):
    as_owner = login(test_user)
    await create_phone_number(owner=test_user)
    assistant = await create_assistant(owner=as_owner)
    number = "+70001112299"

    first = await place(number, str(assistant.id), at(14, 0, 5), context="Заказ №1 готов")
    other = await place(number, str(assistant.id), at(14, 0, 6), context="Заказ №2 задерживается")

    assert first.call_id != other.call_id


async def test_a_retry_with_the_same_context_still_replays(test_user, create_assistant, create_phone_number):
    as_owner = login(test_user)
    await create_phone_number(owner=test_user)
    assistant = await create_assistant(owner=as_owner)
    number = "+70001112300"

    first = await place(number, str(assistant.id), at(15, 0, 5), context="Заказ №1 готов")
    repeat = await place(number, str(assistant.id), at(15, 0, 7), context="Заказ №1 готов")

    assert repeat.call_id == first.call_id
