from typing import List, Optional

from backend.archive_time import ArchiveTimeRange
from backend.chat_models import ChatScope
from backend.hybrid_repository import PostgresHybridRepository
from backend.openai_gateway import EmbeddingProvider
from backend.repository import VectorRepository
from backend.vector_models import RetrievedChunk


class ChatRetrieval:
    repository: VectorRepository
    embedding_provider: EmbeddingProvider
    hybrid_repository: Optional[PostgresHybridRepository]
    retrieval_limit: int

    def _default_search(
        self, query: str, scope: Optional[ChatScope], deadline: float,
        time_range: Optional[ArchiveTimeRange],
    ):
        embedding = self._adaptive_embedding(self.embedding_provider, query, deadline)
        return self._retrieve(query, embedding, scope, time_range)

    def _selected_search(
        self, query, scope, embedding_provider, active_index, deadline, time_range,
    ):
        embedding = self._adaptive_embedding(embedding_provider, query, deadline)
        return self._selected_chunks(query, embedding, scope, active_index, time_range)

    @staticmethod
    def _adaptive_embedding(provider, query, deadline):
        bounded_embed = getattr(provider, "embed_texts_before", None)
        embeddings = bounded_embed([query], deadline) if bounded_embed else (
            provider.embed_texts([query])
        )
        return embeddings[0]

    def _selected_chunks(
        self, query, embedding, scope, active_index, time_range=None,
    ):
        arguments = (
            query, embedding, self.retrieval_limit, scope,
            active_index.embedding_index_id, active_index.dimensions,
        )
        return self.hybrid_repository.search_hybrid(
            *arguments, time_range,
        ) if time_range else self.hybrid_repository.search_hybrid(*arguments)

    def _retrieve(
        self, question: str, query_embedding: List[float], scope: Optional[ChatScope],
        time_range: Optional[ArchiveTimeRange] = None,
    ) -> List[RetrievedChunk]:
        if self.hybrid_repository:
            arguments = (question, query_embedding, self.retrieval_limit, scope)
            hybrid_chunks = self.hybrid_repository.search_hybrid(
                *arguments, time_range=time_range,
            ) if time_range else self.hybrid_repository.search_hybrid(*arguments)
            if hybrid_chunks:
                return hybrid_chunks
            if time_range:
                return []
        return self.repository.search_similar(
            query_embedding, self.retrieval_limit, scope,
        )
