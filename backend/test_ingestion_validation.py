from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from backend.app import create_app
from backend.indexing_job_repository import PostgresIndexingJobRepository
from backend.raw_message_writer import RawMessageWriter


class SessionConnection:
    def __init__(self, status=None):
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *_arguments):
        return False

    def execute(self, statement, _parameters):
        if statement.startswith("UPDATE"):
            return SimpleNamespace(fetchone=lambda: None)
        row = (self.status, 0) if self.status else None
        return SimpleNamespace(fetchone=lambda: row)


def ingestion_client(status=None):
    connection = SessionConnection(status)
    repository = PostgresIndexingJobRepository(lambda: None, lambda: connection)
    service = SimpleNamespace(
        get_session=repository.get_session,
        finish_session=lambda session_id, request: repository.finish_session(session_id, request.reason),
        queue_session_indexing=repository.queue_session_indexing,
        ingest=lambda request: RawMessageWriter().store_messages(connection, request.session_id, []),
    )
    return TestClient(create_app(service, object(), object(), internal_token="test-token"),
                      headers={"X-Chat-Context-Token": "test-token"})


@pytest.mark.parametrize("method,path,payload", [
    ("GET", "/ingestion/sessions/missing", None),
    ("POST", "/ingestion/sessions/missing/finish", {"reason": "completed"}),
    ("POST", "/ingestion/sessions/missing/index", None),
    ("POST", "/messages/import", {"session_id": "missing", "messages": [
        {"external_id": "1", "content": "valid"},
    ]}),
])
def test_missing_ingestion_session_returns_404(method, path, payload):
    response = ingestion_client().request(method, path, json=payload)
    assert response.status_code == 404
    assert response.json() == {"detail": "Ingestion session was not found."}


@pytest.mark.parametrize("path,payload", [
    ("/ingestion/sessions/existing/finish", {"reason": "completed"}),
    ("/messages/import", {"session_id": "existing", "messages": [
        {"external_id": "1", "content": "valid"},
    ]}),
])
def test_completed_session_rejects_writes_with_409(path, payload):
    assert ingestion_client("completed").post(path, json=payload).status_code == 409


@pytest.mark.parametrize("field,value", [
    ("external_id", " \t\n"), ("content", " \t\r\n"), ("content", "\u3000\u00a0"),
])
def test_normalized_empty_input_returns_422_before_ingestion(field, value):
    message = {"external_id": "1", "content": "valid", field: value}
    response = ingestion_client().post("/messages/import", json={"messages": [message]})
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"][-1] == field
