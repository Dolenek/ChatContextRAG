import math
import uuid
from typing import Callable

from backend.models import EmbeddingIndexCreate
from backend.openai_gateway import ExternalIntegrationError
from backend.provider_registry import ProviderRegistry


class PostgresEmbeddingIndexCreator:
    def __init__(
        self, registry: ProviderRegistry, connect: Callable,
        queue_messages: Callable, read_model_store=None,
    ) -> None:
        self.registry = registry
        self.connect = connect
        self.queue_messages = queue_messages
        self.read_model_store = read_model_store

    def create(self, request: EmbeddingIndexCreate) -> str:
        dimensions = self._probe_dimensions(request)
        index_id = str(uuid.uuid4())
        with self.connect() as connection:
            connection.execute(
                """INSERT INTO embedding_indexes
                   (id,name,provider_id,model,dimensions,requested_dimensions,status,auto_sync)
                   VALUES (%s,%s,%s,%s,%s,%s,'building',%s)""",
                (
                    index_id, request.name, request.provider_id, request.model,
                    dimensions, request.requested_dimensions, request.auto_sync,
                ),
            )
            job_id = self.queue_messages(connection, index_id, "rebuild")
            if not job_id:
                connection.execute(
                    "UPDATE embedding_indexes SET status='ready',updated_at=NOW() WHERE id=%s",
                    (index_id,),
                )
            if self.read_model_store:
                self.read_model_store.ensure_index_state(connection, index_id)
        return index_id

    def _probe_dimensions(self, request: EmbeddingIndexCreate) -> int:
        provider = self.registry.create_embedding_provider(
            request.provider_id, request.model, request.requested_dimensions,
        )
        vectors = provider.embed_texts(["Chat Context embedding dimension probe."])
        if not isinstance(vectors, (list, tuple)) or len(vectors) != 1:
            raise ExternalIntegrationError("Embedding dimension probe returned an invalid vector count.")
        if not isinstance(vectors[0], (list, tuple)) or not vectors[0]:
            raise ExternalIntegrationError("Embedding dimension probe returned an empty or invalid vector.")
        if any(not self._valid_coordinate(value) for value in vectors[0]):
            raise ExternalIntegrationError("Embedding dimension probe returned invalid vector coordinates.")
        dimensions = len(vectors[0])
        if request.requested_dimensions and dimensions != request.requested_dimensions:
            raise ValueError("Embedding provider returned a different vector dimension.")
        if not 1 <= dimensions <= 4000:
            raise ValueError("HNSW halfvec dimensions must be between 1 and 4000.")
        return dimensions

    @staticmethod
    def _valid_coordinate(value) -> bool:
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            return False
        try:
            return math.isfinite(value)
        except OverflowError:
            return False
