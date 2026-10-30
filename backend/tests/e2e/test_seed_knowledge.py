from contextlib import asynccontextmanager, nullcontext

import orjson
import pytest
from pydantic_ai.models.test import TestModel
from sqlalchemy import select
from sqlalchemy.sql.dml import Update

from src.ai.agents.kb_qualifier_agent import kb_qualifier_agent, normalize_knowledge_text
from src.ai.agents.specialty_agent import specialty_agent
from src.config import CONFIG
from src.enums.compliance import ExternalObjectKindEnum
from src.enums.knowledge import KnowledgeDocumentStatusEnum
from src.models.assistant import Assistant, assistant_knowledge_documents
from src.models.knowledge_document import KnowledgeDocument
from src.models.pending_external_deletion import PendingExternalDeletion
from src.services.knowledge import KnowledgeDeletionError
from src.services.knowledge_backends import FakeKnowledgeBackend
from tests.e2e import conftest as e2e_fixtures
from tests.e2e import seed as seed_module
from tests.e2e.seed import KB_ASSISTANT_KB


@pytest.mark.parametrize(
    "processing_fails,attachment_fails,adoption_fails,deletion_fault",
    [
        (False, False, False, None),
        (True, False, False, None),
        (False, True, False, None),
        (False, False, True, None),
        (False, False, False, ExternalObjectKindEnum.VECTOR_STORE),
        (False, True, False, ExternalObjectKindEnum.VECTOR_STORE),
        (False, False, False, ExternalObjectKindEnum.YANDEX_FILE),
        (False, False, True, ExternalObjectKindEnum.YANDEX_FILE),
    ],
    ids=[
        "success",
        "indexing-failure",
        "attachment-failure",
        "adoption-failure",
        "store-deletion-failure",
        "retired-store-deletion-failure",
        "file-deletion-failure",
        "orphaned-file-deletion-failure",
    ],
)
async def test_fake_price_seed_keeps_normalization_local_and_restores_the_agent(
    db_session,
    create_assistant,
    caplog,
    monkeypatch,
    tmp_path,
    processing_fails,
    attachment_fails,
    adoption_fails,
    deletion_fault,
):
    monkeypatch.setattr(CONFIG, "FAKE_KNOWLEDGE_DIR", str(tmp_path))
    with specialty_agent.override(model=TestModel(call_tools=[], custom_output_args={"specialty": "Цены и услуги"})):
        assistant = await create_assistant()
    workspace_id, assistant_id = assistant.workspace_id, assistant.id

    @asynccontextmanager
    async def session(*args, **kwargs):
        yield db_session

    async def seed(number, recording_enabled):
        return workspace_id, assistant_id

    monkeypatch.setattr(e2e_fixtures, "AsyncSession", session)
    monkeypatch.setattr(e2e_fixtures, "seed_kb_assistant", seed)
    original_model = TestModel(call_tools=[], custom_output_args={"links": []})
    process = seed_module.process_knowledge_document_task

    async def fail_after_processing(document_id, workspace_id):
        assert await process(document_id, workspace_id) == {"status": "success"}
        return {"status": "error", "message": "seed processing failed"}

    if processing_fails:
        monkeypatch.setattr(seed_module, "process_knowledge_document_task", fail_after_processing)
    execute = db_session.execute
    delete_file = FakeKnowledgeBackend.delete_file
    adoption_fault_pending = adoption_fails

    async def fail_adoption(statement, *args, **kwargs):
        nonlocal adoption_fault_pending
        if (
            adoption_fault_pending
            and isinstance(statement, Update)
            and statement.table.name == KnowledgeDocument.__tablename__
        ):
            adoption_fault_pending = False
            raise RuntimeError("seed adoption failed")
        return await execute(statement, *args, **kwargs)

    async def fail_deletion(backend, reference):
        raise RuntimeError("provider deletion failed")

    if adoption_fails:
        monkeypatch.setattr(db_session, "execute", fail_adoption)
        monkeypatch.setattr(FakeKnowledgeBackend, "delete_file", fail_deletion)
    retired_stores = []
    if attachment_fails:

        async def fail_attachment(backend, store_id, file_id):
            retired_stores.append(store_id)
            raise RuntimeError("seed attachment failed")

        monkeypatch.setattr(FakeKnowledgeBackend, "attach", fail_attachment)
    expected = (
        pytest.raises(ExceptionGroup, match="Owned knowledge cleanup failed") if deletion_fault else nullcontext()
    )
    with expected:
        async with e2e_fixtures._owned_knowledge_workspaces() as create:
            with kb_qualifier_agent.override(model=original_model):
                if processing_fails:
                    with pytest.raises(RuntimeError, match="seed processing failed"):
                        await create(False, KB_ASSISTANT_KB)
                elif attachment_fails:
                    with pytest.raises(KnowledgeDeletionError):
                        await create(False, KB_ASSISTANT_KB)
                elif adoption_fails:
                    with pytest.raises(RuntimeError, match="seed adoption failed"):
                        await create(False, KB_ASSISTANT_KB)
                else:
                    assert await create(False, KB_ASSISTANT_KB) == (workspace_id, assistant_id)
                assert original_model.last_model_request_parameters is None
                await normalize_knowledge_text("Проверка восстановления модели")
                assert original_model.last_model_request_parameters is not None

            assert "KB normalization failed" not in caplog.text
            doc = await db_session.scalar(
                select(KnowledgeDocument)
                .join(assistant_knowledge_documents)
                .where(assistant_knowledge_documents.c.assistant_id == assistant_id)
            )
            assert doc is not None
            file_id = doc.vector_store_file_id
            if adoption_fails:
                assert file_id is None
                pending = await db_session.scalar(select(PendingExternalDeletion))
                assert pending.kind is ExternalObjectKindEnum.YANDEX_FILE
                file_id = pending.reference
                if deletion_fault is None:
                    monkeypatch.setattr(FakeKnowledgeBackend, "delete_file", delete_file)
            assert file_id
            document_id, storage_key = doc.id, doc.storage_key
            await db_session.refresh(assistant)
            store_id = retired_stores[0] if attachment_fails else assistant.vector_store_id
            assert list(tmp_path.rglob("*.json")), "provider resources were never created"
            if attachment_fails:
                assert assistant.vector_store_id is None
                pending = await db_session.scalar(select(PendingExternalDeletion))
                assert (pending.kind, pending.reference) == (ExternalObjectKindEnum.VECTOR_STORE, store_id)
            elif not processing_fails and not adoption_fails:
                assert doc.status is KnowledgeDocumentStatusEnum.READY
                assert store_id
                assert KB_ASSISTANT_KB in orjson.loads(await FakeKnowledgeBackend().search(store_id, "окрашивание"))

            if deletion_fault:
                method = {
                    ExternalObjectKindEnum.VECTOR_STORE: "delete_store",
                    ExternalObjectKindEnum.YANDEX_FILE: "delete_file",
                }[deletion_fault]
                monkeypatch.setattr(FakeKnowledgeBackend, method, fail_deletion)

    assert await db_session.get(Assistant, assistant_id) is None
    remaining = await db_session.get(KnowledgeDocument, document_id)
    if deletion_fault is ExternalObjectKindEnum.YANDEX_FILE:
        assert (remaining is None) is adoption_fails
        assert file_id in caplog.text and storage_key in caplog.text
        assert list((tmp_path / "files").glob("*.json"))
        assert not list((tmp_path / "stores").glob("*.json"))
    else:
        assert remaining is None
        assert not list((tmp_path / "files").glob("*.json")), "provider files survived teardown"
    pending = list(
        await db_session.scalars(
            select(PendingExternalDeletion).where(PendingExternalDeletion.workspace_id == workspace_id)
        )
    )
    if deletion_fault is ExternalObjectKindEnum.VECTOR_STORE:
        assert [(row.kind, row.reference) for row in pending] == [(ExternalObjectKindEnum.VECTOR_STORE, store_id)]
        assert store_id in caplog.text
        assert list((tmp_path / "stores").glob("*.json"))
    elif adoption_fails and deletion_fault is ExternalObjectKindEnum.YANDEX_FILE:
        assert [(row.kind, row.reference) for row in pending] == [(ExternalObjectKindEnum.YANDEX_FILE, file_id)]
    else:
        assert not pending
    if deletion_fault is None:
        assert not list(tmp_path.rglob("*.json")), "provider resources survived teardown"
