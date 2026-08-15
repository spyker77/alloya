from collections.abc import Awaitable, Callable

CONTRACT_STORE_LABEL = "contract-probe"
CONTRACT_FILENAME = "contract.md"
CONTRACT_BODY = b"# contract probe\nThis file exists only to verify backend behaviour.\n"
CONTRACT_CONTENT_TYPE = "text/markdown"


async def attach_then_listed(backend) -> None:
    store = await backend.create_store(CONTRACT_STORE_LABEL)
    file_id = await backend.upload_file(CONTRACT_FILENAME, CONTRACT_BODY, CONTRACT_CONTENT_TYPE)
    try:
        await backend.attach(store, file_id)
        assert file_id in await backend.attached_file_ids(store)
    finally:
        await backend.delete_file(file_id)
        await backend.delete_store(store)


async def attach_is_idempotent(backend) -> None:
    store = await backend.create_store(CONTRACT_STORE_LABEL)
    file_id = await backend.upload_file(CONTRACT_FILENAME, CONTRACT_BODY, CONTRACT_CONTENT_TYPE)
    try:
        await backend.attach(store, file_id)
        await backend.attach(store, file_id)
        assert await backend.attached_file_ids(store) == {file_id}
    finally:
        await backend.delete_file(file_id)
        await backend.delete_store(store)


async def detach_removes_the_attachment(backend) -> None:
    store = await backend.create_store(CONTRACT_STORE_LABEL)
    file_id = await backend.upload_file(CONTRACT_FILENAME, CONTRACT_BODY, CONTRACT_CONTENT_TYPE)
    try:
        await backend.attach(store, file_id)
        await backend.detach(store, file_id)
        assert file_id not in await backend.attached_file_ids(store)
    finally:
        await backend.delete_file(file_id)
        await backend.delete_store(store)


async def deleting_the_file_does_not_detach_it(backend) -> None:
    store = await backend.create_store(CONTRACT_STORE_LABEL)
    file_id = await backend.upload_file(CONTRACT_FILENAME, CONTRACT_BODY, CONTRACT_CONTENT_TYPE)
    try:
        await backend.attach(store, file_id)
        await backend.delete_file(file_id)
        assert file_id in await backend.attached_file_ids(store)
    finally:
        await backend.detach(store, file_id)
        await backend.delete_store(store)


CONTRACT: tuple[Callable[[object], Awaitable[None]], ...] = (
    attach_then_listed,
    attach_is_idempotent,
    detach_removes_the_attachment,
    deleting_the_file_does_not_detach_it,
)
