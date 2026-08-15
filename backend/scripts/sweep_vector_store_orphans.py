import argparse
import asyncio
import sys

from openai import AsyncOpenAI
from sqlalchemy import select

from src.config import CONFIG
from src.infrastructure.db import db_context
from src.models.assistant import Assistant
from src.models.knowledge_document import KnowledgeDocument


async def _list_all(paged_call) -> list:
    items: list = []
    after = None
    while True:
        kwargs = {"limit": 100}
        if after:
            kwargs["after"] = after
        page = await paged_call(**kwargs)
        items.extend(page.data)
        if not getattr(page, "has_more", False):
            break
        after = page.last_id
    return items


async def _live_db_refs() -> tuple[set[str], set[str]]:
    async with db_context() as db:
        store_rows = await db.execute(select(Assistant.vector_store_id).where(Assistant.vector_store_id.isnot(None)))
        file_rows = await db.execute(
            select(KnowledgeDocument.vector_store_file_id).where(KnowledgeDocument.vector_store_file_id.isnot(None))
        )
        return set(store_rows.scalars().all()), set(file_rows.scalars().all())


async def main(apply: bool) -> int:
    c = AsyncOpenAI(
        api_key=CONFIG.YANDEX_API_KEY,
        base_url="https://ai.api.cloud.yandex.net/v1",
        project=CONFIG.YANDEX_FOLDER_ID,
    )

    stores = await _list_all(c.vector_stores.list)
    files = await _list_all(c.files.list)
    live_stores, live_files = await _live_db_refs()

    file_ids = {f.id for f in files}
    attached: set[str] = set()
    dangling: list[tuple[str, str]] = []
    for s in stores:
        if s.id not in live_stores:
            continue
        # Bind store_id via default arg so the closure doesn't loop-capture the var.
        sf = await _list_all(lambda store_id=s.id, **kw: c.vector_stores.files.list(vector_store_id=store_id, **kw))
        for f in sf:
            if f.id in file_ids:
                attached.add(f.id)
            else:
                dangling.append((s.id, f.id))

    orphan_stores = [s for s in stores if s.id not in live_stores]
    orphan_files = [
        f
        for f in files
        if f.id not in live_files and f.id not in attached and getattr(f, "purpose", "") == "assistants"
    ]

    print(f"Live (DB-referenced):  stores={len(live_stores)}  files={len(live_files)}")
    print(f"Server (Yandex):       stores={len(stores)}        files={len(files)}")
    print()
    print(f"=== Orphan stores ({len(orphan_stores)}) ===")
    for s in orphan_stores:
        n = getattr(getattr(s, "file_counts", None), "total", 0)
        b = getattr(s, "usage_bytes", 0)
        print(f"  {s.id}  name={getattr(s, 'name', '?')!r}  files={n}  bytes={b}")
    print()
    print(f"=== Orphan files ({len(orphan_files)}) ===")
    for f in orphan_files:
        print(f"  {f.id}  bytes={getattr(f, 'bytes', 0)}  filename={getattr(f, 'filename', '?')!r}")
    print()
    print(f"=== Dangling attachments ({len(dangling)}) ===")
    for store_id, file_id in dangling:
        print(f"  store={store_id}  file={file_id}  (file object no longer exists)")

    if not apply:
        print("\nDRY RUN — rerun with --apply to delete the above.")
        return 0

    print("\nApplying deletes...")
    deleted_stores = 0
    deleted_files = 0
    removed_attachments = 0
    for store_id, file_id in dangling:
        try:
            await c.vector_stores.files.delete(vector_store_id=store_id, file_id=file_id)
            removed_attachments += 1
            print(f"  ✓ attachment {file_id} detached from {store_id}")
        except Exception as e:
            print(f"  ✗ attachment {file_id} in {store_id}: {type(e).__name__}: {e}")
    for s in orphan_stores:
        try:
            await c.vector_stores.delete(s.id)
            deleted_stores += 1
            print(f"  ✓ store {s.id} deleted")
        except Exception as e:
            print(f"  ✗ store {s.id}: {type(e).__name__}: {e}")
    for f in orphan_files:
        try:
            await c.files.delete(f.id)
            deleted_files += 1
            print(f"  ✓ file {f.id} deleted")
        except Exception as e:
            print(f"  ✗ file {f.id}: {type(e).__name__}: {e}")
    print(
        f"\nDone: {deleted_stores}/{len(orphan_stores)} stores, {deleted_files}/{len(orphan_files)} files, "
        f"{removed_attachments}/{len(dangling)} dangling attachments removed."
    )
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Audit + optionally delete orphan Yandex vector stores and assistants-purpose files."
    )
    parser.add_argument("--apply", action="store_true", help="Actually delete (otherwise audit-only)")
    args = parser.parse_args()
    sys.exit(asyncio.run(main(args.apply)))
