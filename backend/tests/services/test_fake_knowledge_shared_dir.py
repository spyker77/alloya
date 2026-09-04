from src.services.knowledge_backends import FakeKnowledgeBackend


async def test_a_configured_directory_is_read_by_a_backend_that_never_wrote_it(monkeypatch, tmp_path):
    monkeypatch.setattr("src.services.knowledge_backends.CONFIG.FAKE_KNOWLEDGE_DIR", str(tmp_path / "kb"))
    FakeKnowledgeBackend.reset()
    writer = FakeKnowledgeBackend()
    store_id = await writer.create_store("salon")
    file_id = await writer.upload_file("price.md", "Балаяж — 6000 рублей.".encode(), "text/markdown")
    await writer.attach(store_id, file_id)

    reader = FakeKnowledgeBackend()

    assert await reader.attached_file_ids(store_id) == {file_id}
    assert "6000" in await reader.search(store_id, "сколько стоит балаяж")
    await reader.detach(store_id, file_id)
    assert await reader.search(store_id, "балаяж") == ""
    FakeKnowledgeBackend.reset()
    assert list((tmp_path / "kb").iterdir()) == []


async def test_without_a_configured_directory_the_fake_lives_in_a_process_temp_directory(monkeypatch, tmp_path):
    monkeypatch.setattr("src.services.knowledge_backends.CONFIG.FAKE_KNOWLEDGE_DIR", "")
    FakeKnowledgeBackend.reset()
    backend = FakeKnowledgeBackend()
    store_id = await backend.create_store("salon")

    assert FakeKnowledgeBackend._dir().name.startswith("fake-knowledge-")
    assert (FakeKnowledgeBackend._dir() / "stores" / f"{store_id}.json").exists()
    assert list(tmp_path.iterdir()) == []
