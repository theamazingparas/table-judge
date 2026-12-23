"""Vector search over rulebook chunks (pgvector, cosine distance).

The question is embedded with the same model as the chunks, then the nearest chunk
vectors are found with pgvector's `<=>` (cosine distance) through the HNSW index,
filtered to one game and to rulebooks that finished ingesting.
"""

from dataclasses import dataclass

from table_judge.core import db
from table_judge.knowledge.embeddings import embed_query, embedding_model_name

DEFAULT_K = 6


@dataclass
class SearchHit:
    chunk_id: str
    rulebook_id: int
    game_name: str
    section_path: list[str]
    content: str
    page_start: int | None
    page_end: int | None
    similarity: float


SEARCH_SQL = """
select c.id::text as chunk_id, c.rulebook_id, c.game_name, c.section_path, c.content,
       c.page_start, c.page_end,
       1 - (e.embedding <=> %(q)s::vector) as similarity
from public.chunk_embeddings e
join public.rulebook_chunks c on c.id = e.chunk_id
join public.rulebooks r       on r.id = c.rulebook_id
where c.game_id = %(game_id)s
  and r.status = 'ready'
  and e.embedding_model = %(model)s
order by e.embedding <=> %(q)s::vector
limit %(k)s
"""


async def search_by_vector(vector: list[float], game_id: int, k: int = DEFAULT_K) -> list[SearchHit]:
    q = "[" + ",".join(repr(float(x)) for x in vector) + "]"
    async with db.pool().connection() as conn:
        async with conn.transaction():
            # With a game filter, keep scanning the HNSW index until k matches are found
            # (pgvector >= 0.8; ignored where unsupported).
            try:
                await conn.execute("set local hnsw.iterative_scan = relaxed_order")
            except Exception:
                pass
            rows = await (
                await conn.execute(SEARCH_SQL, {"q": q, "game_id": game_id, "model": embedding_model_name(), "k": k})
            ).fetchall()
    return [SearchHit(**row) for row in rows]


async def search_chunks(question: str, game_id: int, k: int = DEFAULT_K) -> list[SearchHit]:
    """Top-k rulebook chunks for a question, within one game."""
    return await search_by_vector(await embed_query(question), game_id, k)
