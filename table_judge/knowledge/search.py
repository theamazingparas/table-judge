"""Hybrid search over rulebook chunks: pgvector plus Postgres full-text search.

Two rankings of one game's chunks, from rulebooks that finished ingesting:
- by meaning: the question's embedding against the chunk vectors (cosine distance, HNSW index);
- by words: the question's words against each chunk's text and heading (GIN index). Any word
  may match, so a whole question still finds passages with its exact game terms.
They're merged by reciprocal rank fusion: each chunk scores 1/(60 + rank) in each ranking.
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


CANDIDATES = 20  # from each ranking, before fusing

SEARCH_SQL = """
with chunks as (
  select c.* from public.rulebook_chunks c
  join public.rulebooks r on r.id = c.rulebook_id
  where c.game_id = %(game_id)s and r.status = 'ready'
),
by_meaning as (
  select c.id, row_number() over (order by e.embedding <=> %(q)s::vector) as rank,
         1 - (e.embedding <=> %(q)s::vector) as similarity
  from public.chunk_embeddings e join chunks c on c.id = e.chunk_id
  where e.embedding_model = %(model)s
  order by e.embedding <=> %(q)s::vector
  limit %(n)s
),
by_words as (
  select c.id, row_number() over (order by ts_rank_cd(c.search_text, q) desc) as rank
  from chunks c,
       to_tsquery('english', replace(plainto_tsquery('english', %(text)s)::text, ' & ', ' | ')) q
  where c.search_text @@ q
  order by ts_rank_cd(c.search_text, q) desc
  limit %(n)s
)
select c.id::text as chunk_id, c.rulebook_id, c.game_name, c.section_path, c.content,
       c.page_start, c.page_end, coalesce(m.similarity, 0) as similarity
from (select id from by_meaning union select id from by_words) ids
join chunks c on c.id = ids.id
left join by_meaning m on m.id = ids.id
left join by_words w on w.id = ids.id
order by coalesce(1.0 / (60 + m.rank), 0) + coalesce(1.0 / (60 + w.rank), 0) desc
limit %(k)s
"""


async def search_by_vector(vector: list[float], game_id: int, k: int = DEFAULT_K, text: str = "") -> list[SearchHit]:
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
                await conn.execute(
                    SEARCH_SQL,
                    {"q": q, "text": text, "game_id": game_id, "model": embedding_model_name(), "k": k, "n": CANDIDATES},
                )
            ).fetchall()
    return [SearchHit(**row) for row in rows]


async def search_chunks(question: str, game_id: int, k: int = DEFAULT_K) -> list[SearchHit]:
    """Top-k rulebook chunks for a question, within one game."""
    return await search_by_vector(await embed_query(question), game_id, k, question)
