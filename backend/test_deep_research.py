import json
import threading
import time
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from backend.adaptive_chat import AdaptiveChatOrchestrator
from backend.agent_protocol import AgentTurn
from backend.chat_cancellation import ChatStreamCancelled, stream_cancellation
from backend.chat_models import ChatRequest, ChatResponse
from backend.chat_routes import register_chat_routes
from backend.chat_service import DatabaseChatService
from backend.chat_sessions import PostgresChatSessionRepository
from backend.discord_bot_models import DiscordBotModelSettings
from backend.openai_gateway import ExternalIntegrationError
from backend.test_adaptive_chat import FakeAgentProvider, FakeArchiveTools, call, source
from backend.test_agent_gateway import (
    FakeChatClient, FakeResponsesClient, chat_session, chat_turn, function_item,
    response_session, response_turn,
)
from backend.test_chat_sessions import ScriptedConnection
from backend.test_service_contracts import CapturingTextSearch


def request():
    return ChatRequest(question="Jak to dopadlo?", retrieval_mode="deep")


def search_turn(*terms):
    return AgentTurn("", [call(term, "search_archive", {"query": term}) for term in terms])


def draft(*items):
    return json.dumps({"language": "cs", "incomplete": False, "items": [
        {"text": text, "evidence_ids": ids, "kind": kind} for text, ids, kind in items
    ]})


def test_limit_and_one_repair_keep_only_resolved_citations():
    turns = [search_turn("aa")] + [search_turn("bb", "cc", "dd", "ee") for _ in range(3)]
    turns.append(AgentTurn("not JSON", []))
    provider = FakeAgentProvider(turns)
    repairs = []
    provider.session.revise = lambda prompt: repairs.append(prompt) or AgentTurn(draft(
        ("schváleno", ["E2"], "outcome"), ("neplatné", ["E999"], "event"),
        ("odhad", [], "inference"), ("odkaz [E999]", ["E1"], "event"),
        ("pátek", ["E1"], "event"),
    ), [])
    tools = FakeArchiveTools({"aa": [source("A", "A"*24_000)], "bb": [source("B", "ok")]})
    engine = AdaptiveChatOrchestrator(provider, tools)
    start = time.monotonic()
    answer, records = engine.answer(request())

    assert 239 < provider.creation[-1] - start < 241
    assert len(provider.session.requests) + len(repairs) == 6 and len(tools.actions) == 10
    assert [r.evidence_id for r in records] == ["E1", "E2"] and all(r.cited for r in records)
    assert len(records[0].content) == 9600 and records[0].content_truncated
    assert [item.kind for item in engine.research.items] == ["event", "outcome"]
    assert engine.research.incomplete and "neúplná" in answer and "999" not in answer


def test_sorted_sources_restore_with_report_and_original_dates():
    later = source("first", "později").model_copy(update={
        "timestamp": datetime(2026, 8, 2, tzinfo=timezone.utc),
    })
    unknown = source("undated", "bez data").model_copy(update={"timestamp": None})
    tools = FakeArchiveTools({"aa": [later, unknown], "bb": [source("earlier", "dřív")]})
    provider = FakeAgentProvider([search_turn("aa"), search_turn("bb"), AgentTurn(draft(
        ("později", ["E1"], "event"), ("bez data", ["E2"], "event"),
        ("dřív", ["E3"], "event"), ("odhad", ["E3", "E1"], "inference"),
    ), [])])
    engine = AdaptiveChatOrchestrator(provider, tools)
    answer, sources = engine.answer(request())
    assert [item.text for item in engine.research.items] == ["dřív", "později", "bez data", "odhad"]
    assert "Úsudek" in answer
    response = ChatResponse(answer=answer, sources=sources, retrieval_mode="deep",
                            evidence_character_limit=24000, research=engine.research)
    connection = ScriptedConnection()
    repository = PostgresChatSessionRepository(lambda: None, lambda: connection)
    repository.save_turn(request(), response)
    row = connection.message_rows[-1]
    session = repository._detail(connection.session_row, [
        (row[2], row[3], row[4].obj, connection.timestamp, row[5].obj, row[6].obj)])
    assert session.messages[0].research == engine.research
    assert session.retrieval_mode == "deep" and session.evidence_character_limit == 24000


@pytest.mark.parametrize("reason", ["invalid_context", "time_reserve", "successful_retry"])
def test_complete_report_requires_two_executed_checks(monkeypatch, reason):
    invalid = call("c", "read_message_context", {
        "evidence_id": "E999", "before_count": 1, "after_count": 1,
    })
    turns = [search_turn("aa")]
    if reason == "time_reserve":
        monkeypatch.setattr("backend.adaptive_chat.DEEP_SECONDS", 44)
    else:
        turns.append(AgentTurn("", [invalid]))
    if reason == "successful_retry":
        turns.append(search_turn("bb"))
    turns.append(AgentTurn(draft(("Návrh", ["E1"], "event")), []))
    tools = FakeArchiveTools({"aa": [source("first", "Návrh")]})
    engine = AdaptiveChatOrchestrator(FakeAgentProvider(turns), tools)

    answer, _ = engine.answer(request())

    assert "[E1]" in answer
    assert len(tools.actions) == (2 if reason == "successful_retry" else 1)
    assert engine.research.incomplete == (reason != "successful_retry")
    assert ("neúplná" in answer) == engine.research.incomplete


def test_no_sources_never_returns_unverified_text():
    provider = FakeAgentProvider([search_turn("aa"), search_turn("bb"),
                                  AgentTurn("unsupported claims", [])])
    answer, sources = AdaptiveChatOrchestrator(provider, FakeArchiveTools({})).answer(request())
    assert "unsupported" not in answer and not sources and "neúplná" in answer
    with pytest.raises(ValidationError):
        DiscordBotModelSettings(retrieval_mode="deep")


@pytest.mark.parametrize("protocol", ["responses", "chat_completions"])
def test_both_protocols_repair_without_offering_more_tools(protocol):
    fixed = draft(("Návrh", ["E1"], "event"))
    if protocol == "responses":
        client = FakeResponsesClient([
            response_turn([function_item("one")]), response_turn([function_item("two")]),
            response_turn([], "{}"), response_turn([], fixed),
        ])
        session = response_session(client)
    else:
        def message(value="", calls=None):
            return chat_turn(SimpleNamespace(content=value, tool_calls=calls or []))

        def search(key):
            return message(calls=[SimpleNamespace(id=key, function=SimpleNamespace(
                name="search_archive", arguments='{"query":"Alice launch date"}'))])

        client = FakeChatClient([search("one"), search("two"), message("{}"), message(fixed)])
        session = chat_session(client)
    provider = SimpleNamespace(create_agent_session=lambda *_: session)
    tools = FakeArchiveTools({"Alice launch date": [source("m1", "Návrh")]})
    answer, _ = AdaptiveChatOrchestrator(provider, tools).answer(request())
    assert "[E1]" in answer and len(client.requests) == 4
    assert "tools" not in client.requests[-1]


def test_real_ndjson_route_runs_text_only_deep_research():
    search = lambda key: AgentTurn("", [call(key, "search_text_occurrences", {
        "patterns": ["deadlock"], "match_mode": "term_prefix", "operator": "all",
        "sort": "oldest", "limit": 1,
    })])
    provider = FakeAgentProvider([search("a"), search("b"),
                                  AgentTurn(draft(("Nález", ["E1"], "event")), [])])
    service = DatabaseChatService(
        None, None, None, index_repository=SimpleNamespace(active=lambda: None),
        provider_registry=SimpleNamespace(create_chat_provider=lambda *_: provider),
        default_chat_model="chat", source_context_projector=object(),
        archive_context_reader=object(), archive_text_searcher=CapturingTextSearch(),
    )
    app = FastAPI()
    register_chat_routes(app, service)
    with TestClient(app) as client:
        response = client.post("/chat/stream", json=request().model_dump(mode="json"))
    rows = [json.loads(line) for line in response.iter_lines()]
    assert [r["type"] for r in rows if "progress" not in r] == [
        "tool_started", "tool_completed"] * 2 + ["final"]
    assert [r["progress"]["phase"] for r in rows if "progress" in r] == [
        "search", "cross_check", "cross_check", "validation"]
    assert rows[-1]["response"]["research"]["items"][0]["author"] == "Ada"
    assert rows[-1]["response"]["retrieval_mode"] == "deep"


def test_cancel_before_persistence_and_deadline(monkeypatch):
    event = threading.Event()
    event.set()
    service = DatabaseChatService(None, None, None, chat_session_repository=object())
    service._answer_with_default_models = lambda *_: ChatResponse(answer="OK", sources=[])
    with stream_cancellation(event), pytest.raises(ChatStreamCancelled):
        service.answer(request())
    monkeypatch.setattr("backend.adaptive_chat.DEEP_SECONDS", 0)
    provider = FakeAgentProvider([])
    with pytest.raises(ExternalIntegrationError, match="deadline"):
        AdaptiveChatOrchestrator(provider, FakeArchiveTools({})).answer(request())
    assert provider.session.requests == []


def test_database_migration_and_research_roundtrip():
    import os
    from contextlib import nullcontext

    import psycopg
    from backend.chat_models import ResearchReport
    from backend.raw_schema import chat_session_schema_statements

    if not os.getenv("POSTGRES_TEST_DSN"):
        pytest.skip("PostgreSQL required")
    with psycopg.connect(os.environ["POSTGRES_TEST_DSN"]) as connection:
        connection.execute("CREATE TEMP TABLE fixture (id int)")
        connection.execute("SET LOCAL search_path=pg_temp")
        for _ in range(2):
            for statement in chat_session_schema_statements():
                connection.execute(statement)
        db = PostgresChatSessionRepository(lambda: None, lambda: nullcontext(connection))
        result = ChatResponse(answer="Neúplné", retrieval_mode="deep", sources=[],
                              research=ResearchReport(incomplete=True), evidence_character_limit=24000)
        session = db.save_turn(request(), result)
        detail = db.get(session.session_id)
        assert detail.messages[0].research is None
        assert detail.messages[1].research == result.research
        connection.rollback()


def test_closing_progress_stream_during_search_cancels_before_save():
    import asyncio
    from backend.chat_stream import http_chat_records
    from backend.chat_models import ResearchProgress

    resumed = threading.Event()
    finished = threading.Event()
    saved = []
    service = DatabaseChatService(None, None, None)

    def simulate(_request, publish):
        publish("research_progress", ResearchProgress(phase="search", round=1, remaining_actions=10))
        assert resumed.wait(5)
        return ChatResponse(answer="Late result", sources=[])

    service._answer_with_default_models = simulate
    service._store_answer = lambda _, result: saved.append(result) or result

    def execute(*args):
        try:
            return service.answer(*args)
        finally:
            finished.set()

    async def close_stream():
        http = SimpleNamespace(is_disconnected=lambda: asyncio.sleep(0, result=False))
        stream = http_chat_records(SimpleNamespace(answer=execute), request(), http)
        assert "research_progress" in await anext(stream)
        await stream.aclose()
        resumed.set()

    asyncio.run(close_stream())
    assert finished.wait(5) and not saved
