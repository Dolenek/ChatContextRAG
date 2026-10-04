from types import SimpleNamespace
from uuid import UUID

import pytest

from backend.embedding_indexes import PostgresEmbeddingIndexRepository
from backend.models import EmbeddingIndexCreate, EmbeddingIndexView
from backend.openai_gateway import ExternalIntegrationError


class RecordingIndexConnection:
    def __init__(self):
        self.statements = []
        self.committed = False
        self.index = None

    def __enter__(self):
        return self

    def __exit__(self, error_type, *_arguments):
        self.committed = error_type is None
        return False

    def execute(self, statement, parameters):
        self.statements.append(statement)
        if statement.startswith("INSERT"):
            index_id, name, provider, model, dimensions, requested, auto_sync = parameters
            self.index = EmbeddingIndexView(
                embedding_index_id=index_id, name=name, provider_id=provider,
                model=model, dimensions=dimensions, requested_dimensions=requested,
                status="building", auto_sync=auto_sync,
            )
        elif statement.startswith("UPDATE"):
            self.index.status = "ready"


def repository_with_probe(monkeypatch, vectors, job_id=None):
    connection = RecordingIndexConnection()
    provider = SimpleNamespace(embed_texts=lambda _texts: vectors)
    registry = SimpleNamespace(create_embedding_provider=lambda *_arguments: provider)
    repository = PostgresEmbeddingIndexRepository("unused", registry, "model", 2)
    repository._initialized = True
    monkeypatch.setattr(repository, "_connect", lambda: connection)
    monkeypatch.setattr(repository, "_queue_all_messages", lambda *_arguments: job_id)
    monkeypatch.setattr(repository, "get", lambda _index_id: connection.index)
    return repository, connection


@pytest.mark.parametrize("job_id,status", [(None, "ready"), ("queued-job", "building")])
def test_index_creation_probes_dimensions_and_commits_index(monkeypatch, job_id, status):
    repository, connection = repository_with_probe(monkeypatch, [[0.1, 0.2]], job_id)
    created = repository.create(EmbeddingIndexCreate(name="Local", provider_id="test", model="model"))

    assert UUID(created.embedding_index_id)
    assert created.dimensions == 2
    assert created.status == status
    assert connection.committed


@pytest.mark.parametrize("vectors", [
    [], [[]], [[0.1], [0.2]], None, [None], [["invalid"]], [[float("nan")]], [[float("inf")]],
])
def test_invalid_probe_is_an_integration_failure_before_index_writes(monkeypatch, vectors):
    repository, connection = repository_with_probe(monkeypatch, vectors)
    with pytest.raises(ExternalIntegrationError, match="probe"):
        repository.create(EmbeddingIndexCreate(name="Local", provider_id="test", model="model"))
    assert connection.statements == []


def test_index_creation_rolls_back_when_queueing_fails(monkeypatch):
    repository, connection = repository_with_probe(monkeypatch, [[0.1, 0.2]])

    def fail_queue(*_arguments):
        raise RuntimeError("queue unavailable")

    monkeypatch.setattr(repository, "_queue_all_messages", fail_queue)
    with pytest.raises(RuntimeError, match="queue unavailable"):
        repository.create(EmbeddingIndexCreate(name="Local", provider_id="test", model="model"))
    assert not connection.committed


def test_requested_dimensions_mismatch_does_not_write_an_index(monkeypatch):
    repository, connection = repository_with_probe(monkeypatch, [[0.1, 0.2]])
    with pytest.raises(ValueError, match="different vector dimension"):
        repository.create(EmbeddingIndexCreate(
            name="Local", provider_id="test", model="model", requested_dimensions=3,
        ))
    assert connection.statements == []
