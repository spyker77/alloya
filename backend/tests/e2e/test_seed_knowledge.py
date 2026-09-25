import pytest
from pydantic_ai.models.test import TestModel
from sqlalchemy import select

from src.ai.agents.kb_qualifier_agent import kb_qualifier_agent, normalize_knowledge_text
from src.ai.agents.specialty_agent import specialty_agent
from src.config import CONFIG
from src.enums.knowledge import KnowledgeDocumentStatusEnum
from src.models.assistant import assistant_knowledge_documents
from src.models.knowledge_document import KnowledgeDocument
from src.services.knowledge import KnowledgeService
from src.services.knowledge_backends import FakeKnowledgeBackend
from tests.e2e.seed import KB_ASSISTANT_KB, _attach_price_list


@pytest.mark.parametrize("processing_fails", [False, True])
async def test_fake_price_seed_keeps_normalization_local_and_restores_the_agent(
    db_session,
    create_assistant,
    caplog,
    monkeypatch,
    tmp_path,
    processing_fails,
):
    monkeypatch.setattr(CONFIG, "FAKE_KNOWLEDGE_DIR", str(tmp_path))
    with specialty_agent.override(model=TestModel(call_tools=[], custom_output_args={"specialty": "Цены и услуги"})):
        assistant = await create_assistant()
    original_model = TestModel(call_tools=[], custom_output_args={"links": []})
    process = KnowledgeService.process_document

    async def fail_after_processing(service, doc, payload):
        await process(service, doc, payload)
        raise RuntimeError("seed processing failed")

    if processing_fails:
        monkeypatch.setattr(KnowledgeService, "process_document", fail_after_processing)
    with kb_qualifier_agent.override(model=original_model):
        if processing_fails:
            with pytest.raises(RuntimeError, match="seed processing failed"):
                await _attach_price_list(db_session, assistant.workspace_id, assistant, KB_ASSISTANT_KB)
        else:
            await _attach_price_list(db_session, assistant.workspace_id, assistant, KB_ASSISTANT_KB)
        assert original_model.last_model_request_parameters is None
        await normalize_knowledge_text("Проверка восстановления модели")
        assert original_model.last_model_request_parameters is not None

    assert "KB normalization failed" not in caplog.text
    if processing_fails:
        return
    doc = await db_session.scalar(
        select(KnowledgeDocument)
        .join(assistant_knowledge_documents)
        .where(assistant_knowledge_documents.c.assistant_id == assistant.id)
    )
    assert doc is not None
    assert doc.status is KnowledgeDocumentStatusEnum.READY
    assert assistant.vector_store_id
    assert KB_ASSISTANT_KB in await FakeKnowledgeBackend().search(assistant.vector_store_id, "окрашивание")
