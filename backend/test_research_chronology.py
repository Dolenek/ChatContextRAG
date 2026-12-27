"""Reconstruct a same-minute exchange from original messages and replay the snapshot."""
import os
from dataclasses import replace
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from backend.adaptive_chat import AdaptiveChatOrchestrator
from backend.agent_protocol import AgentTurn
from backend.chat_models import ChatRequest, ChatScope
from backend.chat_service import DatabaseChatService
from backend.chat_sessions import PostgresChatSessionRepository
from backend.models import IngestionSessionRequest
from backend.raw_repository import PostgresRawMessageRepository
from backend.source_context import SourceContextProjector
from backend.test_adaptive_chat import FakeAgentProvider, FakeArchiveTools, call, source
from backend.test_deep_research import draft, request, search_turn
from backend.test_read_model_integration import isolated_database_dsn
from backend.vector_models import NormalizedMessage, RetrievedChunk


def reverse_draft():
    return AgentTurn(draft(
        ("Potvrzení", ["E1"], "event"),
        ("Změna", ["E3"], "event"),
        ("Návrh", ["E2"], "event"),
        ("Platí sobota", ["E1"], "outcome"),
    ), [])


def messages():
    when = datetime(2026, 8, 21, 12, 30, tzinfo=timezone.utc)
    return [
        NormalizedMessage(
            external_id=f"waexp:{key}", author=author, content=text, timestamp=when,
            channel="tým", channel_id=None, guild_id=None, source_type="whatsapp",
            conversation_id="team", message_order=1_787_315_400_000_000_000 + position,
        )
        for position, (key, author, text) in enumerate((
            ("z", "Eva", "Návrh na pátek"),
            ("b", "Ada", "Změna na sobotu"),
            ("a", "Jan", "Potvrzení soboty"),
        ))
    ]


def assert_order(report):
    assert [item.text for item in report.items] == ["Návrh", "Změna", "Potvrzení", "Platí sobota"]
    assert [item.author for item in report.items] == ["Eva", "Ada", "Jan", "Jan"]
    assert [item.evidence_ids for item in report.items] == [["E2"], ["E3"], ["E1"], ["E1"]]


def test_semantic_results_keep_archive_order_independent_of_rank_and_model_order():
    raw = messages()
    reader = SimpleNamespace(load_messages_by_ids=lambda _ids: raw)
    sources = SourceContextProjector(reader).project_chunks([RetrievedChunk(
        content="chunk", authors=["Jan"], channel="tým", started_at=raw[0].timestamp,
        similarity_score=0.1, source_message_ids=["waexp:a", "waexp:z", "waexp:b"],
    )])
    tools = FakeArchiveTools({"first": sources, "second": sources})
    provider = FakeAgentProvider([search_turn("first"), search_turn("second"), reverse_draft()])
    engine = AdaptiveChatOrchestrator(provider, tools)
    engine.answer(request())
    assert_order(engine.research)


def scripted_provider():
    return FakeAgentProvider([
        AgentTurn("", [call("last", "search_text_occurrences", {
            "patterns": ["Potvrzení"], "match_mode": "whole_term", "operator": "all",
            "sort": "newest", "limit": 1,
        })]),
        AgentTurn("", [call("before", "read_message_context", {
            "evidence_id": "E1", "before_count": 2, "after_count": 0,
        })]),
        reverse_draft(),
    ])


@pytest.mark.skipif(not os.getenv("POSTGRES_TEST_DSN"), reason="PostgreSQL is not configured")
def test_text_and_context_order_survives_an_edit_and_chat_restore():
    with isolated_database_dsn() as dsn:
        raw = PostgresRawMessageRepository(dsn)
        session = raw.create_session(IngestionSessionRequest(
            source_type="whatsapp", conversation_id="team",
        ))
        originals = messages()
        raw.store_messages(session.session_id, originals)
        chats = PostgresChatSessionRepository(raw.ensure_schema, raw.open_connection)
        service = DatabaseChatService(
            None, None, None, index_repository=SimpleNamespace(active=lambda: None),
            provider_registry=SimpleNamespace(create_chat_provider=lambda *_: scripted_provider()),
            default_chat_model="offline", source_context_projector=SourceContextProjector(raw),
            archive_context_reader=raw, chat_session_repository=chats,
        )
        response = service.answer(ChatRequest(
            question="Jak to dopadlo?", retrieval_mode="deep",
            scope=ChatScope(source_type="whatsapp", conversation_id="team"),
        ))
        assert_order(response.research)
        assert all("message_order" not in source.model_dump() for source in response.sources)
        raw.store_messages(session.session_id, [replace(originals[0], content="edited")])
        restored = service.get_session(response.chat_session_id).messages[-1]
        assert_order(restored.research)
        assert restored.sources[1].content == "Návrh na pátek"
        assert restored.content == response.answer


def test_repair_omits_spaced_inline_citations_but_retains_bracketed_names():
    provider = FakeAgentProvider([
        search_turn("one"), search_turn("two"),
        AgentTurn(draft(("Závěr [ E999 ]", ["E1"], "event")), []),
    ])
    revisions = []

    def revise(prompt):
        revisions.append(prompt)
        return AgentTurn(draft(
            ("Potvrzení od [Eva]", ["E1"], "event"),
            ("Bez důkazu [ e999 ]", ["E1"], "outcome"),
        ), [])

    provider.session.revise = revise
    tools = FakeArchiveTools({"one": [source("first", "Potvrzení")]})
    engine = AdaptiveChatOrchestrator(provider, tools)
    answer, _ = engine.answer(request())
    assert len(revisions) == 1
    assert "999" not in answer and "[Eva]" in answer
    assert engine.research.incomplete
