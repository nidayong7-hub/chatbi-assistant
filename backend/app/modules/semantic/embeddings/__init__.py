"""Local-first configurable Embedding service and isolated index lifecycle."""

from app.modules.semantic.embeddings.config import (
    SILICONFLOW_DEFAULT_EMBEDDINGS_URL,
    EmbeddingProfile,
    classify_embedding_endpoint,
    normalize_embedding_endpoint,
    resolve_embedding_api_key,
    resolve_embedding_profile,
)
from app.modules.semantic.embeddings.indexer import (
    EmbeddingSyncReport,
    SemanticEmbeddingIndexer,
    SyncMode,
    get_embedding_index_status,
    invalidate_dataset_embeddings,
    invalidate_domain_embeddings,
    invalidate_entity_embeddings,
    list_embedding_entries,
    load_embedding_documents,
    mark_entity_stale,
)
from app.modules.semantic.embeddings.provider import (
    EmbeddingProvider,
    EmbeddingProviderError,
    OllamaEmbeddingProvider,
    OpenAICompatibleEmbeddingProvider,
    resolve_embedding_provider,
    validate_embedding_vectors,
)

__all__ = [
    "SILICONFLOW_DEFAULT_EMBEDDINGS_URL",
    "EmbeddingProfile",
    "EmbeddingProvider",
    "EmbeddingProviderError",
    "EmbeddingSyncReport",
    "OllamaEmbeddingProvider",
    "OpenAICompatibleEmbeddingProvider",
    "SemanticEmbeddingIndexer",
    "SyncMode",
    "classify_embedding_endpoint",
    "get_embedding_index_status",
    "invalidate_dataset_embeddings",
    "invalidate_domain_embeddings",
    "invalidate_entity_embeddings",
    "load_embedding_documents",
    "list_embedding_entries",
    "mark_entity_stale",
    "normalize_embedding_endpoint",
    "resolve_embedding_api_key",
    "resolve_embedding_profile",
    "resolve_embedding_provider",
    "validate_embedding_vectors",
]
