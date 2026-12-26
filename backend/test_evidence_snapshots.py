from types import SimpleNamespace

import pytest

from backend.adaptive_evidence import EvidenceRegistry
from backend.chat_evidence import deterministic_answer, validate_citations
from backend.chat_models import ChatRequest, ChatSource
from backend.chat_service import DatabaseChatService
from backend.chat_session_access import ChatSessionAccess
from backend.openai_gateway import ExternalIntegrationError
from backend.test_service_contracts import CapturingTextSearch, FakeDirectTextChatProvider


def source(text="sobota"):
    return ChatSource(author="Ada", content=text, timestamp=None, channel="room",
                      similarity_score=1, source_message_ids=["123"])


def test_restored_snapshot_keeps_only_the_visible_text_and_original_origin():
    registry = EvidenceRegistry(6)
    output = registry.add_sources([source("sobota, změna")], "text_search")
    session = ChatSessionAccess()
    session.source_context_projector = object()  # a snapshot must not reread mutable raw rows
    restored = session._restore_sources(registry.sources())[0]
    assert restored.evidence_id == "E1" and restored.evidence_origin == "text_search"
    assert restored.content == output["messages"][0]["content"] == "sobota"
    assert restored.content_truncated and output["messages"][0]["content_truncated"]


def test_citation_validation_is_response_local():
    records = [source().model_copy(update={"evidence_id": "E1"})]
    assert validate_citations("Změna [E1] [E1]", records)[0].cited
    assert not validate_citations("Nedostatek údajů", records)[0].cited
    with pytest.raises(ExternalIntegrationError):
        validate_citations("Návrh [E999]", records)


def test_deterministic_citations_match_visible_messages_instead_of_chunk_positions():
    def respond(question, history, evidence, instructions, effort):
        assert [(key, item.content) for key, item in evidence] == [
            ("E1", "pátek"), ("E2", "sobota"), ("E3", "neděle"),
        ]
        return "Rozhodnuto [E3]"

    answer, records = deterministic_answer(
        SimpleNamespace(answer_with_evidence=respond), ChatRequest(question="Kdy?"),
        [source("pátek"), source(), source("neděle")], [],
    )
    assert answer.endswith("[E3]")
    assert [s.cited for s in records] == [False, False, True]


def test_raw_search_without_an_active_embedding_index():
    service = DatabaseChatService(
        None, None, None, index_repository=SimpleNamespace(active=lambda: None),
        provider_registry=SimpleNamespace(create_chat_provider=lambda *_: FakeDirectTextChatProvider()),
        default_chat_model="chat", source_context_projector=object(),
        archive_context_reader=object(), archive_text_searcher=CapturingTextSearch(),
    )
    result = service.answer(ChatRequest(question="Kdy?", retrieval_mode="adaptive"))
    assert result.embedding_index_id is None and result.sources[0].cited


@pytest.mark.parametrize("text", ["[ E999 ]", "[e999]", "[E1, E999]", "[E1–E999]"])
def test_noncanonical_references_cannot_bypass_validation(text):
    provider = SimpleNamespace(answer_with_evidence=lambda *_: f"Odpověď {text}")
    with pytest.raises(ExternalIntegrationError):
        deterministic_answer(provider, ChatRequest(question="Kdy?"), [source()], [])


def test_grouped_real_references_render_as_individually_clickable_ids():
    provider = SimpleNamespace(answer_with_evidence=lambda *_: "Odpověď [ e1, E2 ] [Eva]")
    answer, records = deterministic_answer(
        provider, ChatRequest(question="Kdy?"), [source("one"), source("two")], [],
    )
    assert answer == "Odpověď [E1] [E2] [Eva]"
    assert [record.cited for record in records] == [True, True]
