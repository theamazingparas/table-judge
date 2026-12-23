"""Chunk embeddings (text-embedding-3-small by default) through an OpenAI-compatible API.

Defaults to the same endpoint and key as the chat (OpenRouter). EMBEDDING_BASE_URL and
EMBEDDING_API_KEY can point it elsewhere, e.g. https://api.openai.com/v1 with model
text-embedding-3-small.
"""

import os
from collections.abc import Awaitable, Callable, Sequence

from langchain_openai import OpenAIEmbeddings
from langsmith import traceable

from table_judge.core.config import DEFAULT_BASE_URL, ConfigError

DEFAULT_EMBEDDING_MODEL = "openai/text-embedding-3-small"
DEFAULT_DIMENSIONS = 1536  # must match chunk_embeddings.embedding vector(1536)
BATCH_SIZE = 64

_embedder: OpenAIEmbeddings | None = None


def embedding_model_name() -> str:
    return os.getenv("EMBEDDING_MODEL") or DEFAULT_EMBEDDING_MODEL


def embedding_dimensions() -> int:
    return int(os.getenv("EMBEDDING_DIMENSIONS") or DEFAULT_DIMENSIONS)


def get_embedder() -> OpenAIEmbeddings:
    global _embedder
    if _embedder is None:
        api_key = os.getenv("EMBEDDING_API_KEY") or os.getenv("OPENAI_API_KEY")
        if not api_key:
            raise ConfigError("Set OPENAI_API_KEY (or EMBEDDING_API_KEY) in .env to create embeddings.")
        _embedder = OpenAIEmbeddings(
            model=embedding_model_name(),
            dimensions=embedding_dimensions(),
            base_url=os.getenv("EMBEDDING_BASE_URL") or os.getenv("OPENAI_BASE_URL") or DEFAULT_BASE_URL,
            api_key=api_key,
            # Send plain strings: OpenAI-compatible endpoints don't accept pre-tokenized input.
            check_embedding_ctx_length=False,
        )
    return _embedder


@traceable(run_type="embedding", name="Embed chunks")
async def embed_texts(
    texts: Sequence[str],
    on_batch: Callable[[int, int], Awaitable[None] | None] | None = None,
) -> list[list[float]]:
    """Embed texts in batches; on_batch(done, total) is called after each batch."""
    embedder = get_embedder()
    vectors: list[list[float]] = []
    for start in range(0, len(texts), BATCH_SIZE):
        batch = list(texts[start : start + BATCH_SIZE])
        vectors.extend(await embedder.aembed_documents(batch))
        if on_batch is not None:
            result = on_batch(len(vectors), len(texts))
            if result is not None:
                await result
    expected = embedding_dimensions()
    if vectors and len(vectors[0]) != expected:
        raise ConfigError(
            f"Embedding model returned {len(vectors[0])} dimensions, expected {expected} "
            "(EMBEDDING_DIMENSIONS and the database column must match)."
        )
    return vectors


@traceable(run_type="embedding", name="Embed query")
async def embed_query(text: str) -> list[float]:
    return await get_embedder().aembed_query(text)
