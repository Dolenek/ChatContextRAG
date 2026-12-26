"""Measure the evidence that actually reaches a provider after projection."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from backend.adaptive_evidence import EvidenceRegistry
from backend.chat_evidence import deterministic_answer
from backend.chat_models import ChatRequest
from backend.source_context import SourceContextProjector
from backend.test_source_context import MemoryMessageReader
from backend.vector_models import NormalizedMessage, RetrievedChunk


def projected(discussions):
    messages, chunks = [], []
    for day, texts in enumerate(discussions, 1):
        instant = datetime(2026, 1, day, 12, 0, tzinfo=timezone.utc)
        ids = []
        for number, content in enumerate(texts):
            ids.append(f"day-{day}-{number}")
            messages.append(NormalizedMessage(
                ids[-1], "Jana", content, instant + timedelta(seconds=number),
                "project", "room", None, conversation_id="room",
            ))
        chunks.append(RetrievedChunk(
            f"chunk-{day}", ["Jana"], "project", instant, 1 / day, ids,
            conversation_id="room", chunk_id=str(day),
        ))
    return SourceContextProjector(MemoryMessageReader(messages)).project_chunks(chunks)


def visible_evidence(sources, mode):
    if mode == "deterministic":
        captured = []

        def answer(_question, _history, evidence, _instructions, _effort):
            captured.extend(item for _, item in evidence)
            return "Potvrzení [E1]"

        _, seen = deterministic_answer(
            SimpleNamespace(answer_with_evidence=answer), ChatRequest(question="Kdy?"),
            sources, [],
        )
        assert [x.content for x in seen] == [x.content for x in captured]
        return seen
    deep = mode == "deep"
    registry = EvidenceRegistry(1600 if deep else 24000, max_messages=38 if deep else 48)
    payload = registry.add_sources(sources, "search")
    seen = registry.sources()
    assert [row["content"] for row in payload["messages"]] == [x.content for x in seen]
    assert payload["budget_exhausted"]
    return seen


@pytest.mark.parametrize("mode", ["adaptive", "deterministic", "deep"])
@pytest.mark.parametrize("crowded", [["Ano"] * 256, ["Návrh " * 5000]], ids=["burst", "long"])
def test_a_large_first_chunk_preserves_later_corrections(mode, crowded):
    sources = projected([crowded] + [[f"Oprava termínu {n}"] for n in range(2, 9)])

    seen = visible_evidence(sources, mode)
    assert len(seen) <= (38 if mode == "deep" else 48)
    assert sum(len(item.content) for item in seen) <= (1600 if mode == "deep" else 24000)
    assert {item.timestamp.day for item in seen} == set(range(1, 9))
    assert [item.evidence_id for item in seen] == [f"E{i + 1}" for i in range(len(seen))]
    assert all(not x.content_truncated for x in seen if x.timestamp.day != 1)
    if len(crowded) == 1:
        assert seen[0].content_truncated and seen[0].chunk is None
        assert crowded[0].startswith(seen[0].content)
        assert sources[0].content == crowded[0] and sources[0].chunk


def test_a_correction_after_a_run_of_identical_messages_reaches_the_provider():
    sources = projected([["Ano"] * 100 + ["Oprava. Bude to v pátek."]])
    seen = visible_evidence(sources, "adaptive")
    assert len(seen) == 48
    assert seen[-1].content == "Oprava. Bude to v pátek."
    assert seen[0].source_message_ids == ["day-1-0"]


def test_existing_ids_are_free_and_direct_results_stay_in_requested_order():
    sources = projected([["Původní návrh"] * 5, ["Oprava"]])
    registry = EvidenceRegistry(200, max_messages=3)
    first = registry.add_sources(sources[:1], "text_search")
    assert first["messages"][0]["evidence_id"] == "E1"

    followup = registry.add_sources(sources, "search")
    assert followup["messages"][0] == {"evidence_id": "E1", "already_provided": True}
    assert [item.content for item in registry.sources()] == ["Původní návrh"] * 2 + ["Oprava"]
    text_search = EvidenceRegistry(200, max_messages=3)
    text_search.add_sources(sources, "text_search")
    assert [item.source_message_ids for item in text_search.sources()] == [
        ["day-1-0"], ["day-1-1"], ["day-1-2"],
    ]


def test_spare_slots_are_redistributed_before_breaking_ties_by_rank():
    registry = EvidenceRegistry(4000, max_messages=5)
    sources = projected([["První"], ["Druhá"] * 4, ["Třetí"] * 2])
    registry.add_sources(sources, "search")
    assert [item.timestamp.day for item in registry.sources()] == [1, 2, 2, 3, 3]
