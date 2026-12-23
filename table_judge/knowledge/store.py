"""Variants and their rules ("game facts") in LangGraph's Postgres store.

A variant is a player's named set of rules for one game. The store keeps:

- its rules under ("games", "<game_id>", "variants", "<variant_id>"), with vectors in pgvector,
  so recall ranks them by meaning
- its name and creator under ("games", "<game_id>", "variant_names")
- and the publisher's clarifications under ("games", "<game_id>", "facts")

scripts/setup_db.py creates the store's tables. The store can't check who is writing or enforce
limits. The limits are here; variant_tools.py checks who is asking.
"""

import asyncio
import hashlib
import logging
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from weakref import WeakValueDictionary

from langchain_core.tools import ToolException
from langgraph.store.base import BaseStore, Item
from langgraph.store.postgres import AsyncPostgresStore

from table_judge.core import db
from table_judge.core.links import strip_links
from table_judge.knowledge.embeddings import embed_texts, embedding_dimensions

logger = logging.getLogger(__name__)

MAX_FACT_CHARS = 500
MAX_NAME_CHARS = 60
MAX_RULES = 50  # per variant
MAX_VARIANTS = 20  # per player, over all games
MAX_FACTS = 200  # publisher clarifications per game
CLOSEST_FACTS = 5  # clarifications returned for a question
# The store returns 10 results unless told otherwise.
EVERYTHING = 10_000

_store: AsyncPostgresStore | None = None


class LimitReached(ToolException):
    pass


@dataclass(frozen=True)
class Fact:
    id: str
    text: str
    score: float | None = None  # cosine similarity to the query


@dataclass(frozen=True)
class Variant:
    id: str
    game_id: int
    name: str
    creator_id: int


def index_config(embed=embed_texts) -> dict:
    return {
        "dims": embedding_dimensions(),
        "embed": embed,
        "fields": ["fact"],
        # No approximate index: a variant has few rules, so an exact scan is fast and, unlike
        # HNSW combined with a namespace filter, never misses one.
        "ann_index_config": {"kind": "flat"},
    }


def open_store() -> AsyncPostgresStore:
    """Create the store on the app's connection pool. Call after db.open_pool()."""
    global _store
    _store = AsyncPostgresStore(db.pool(), index=index_config())
    return _store


def store() -> AsyncPostgresStore:
    if _store is None:
        raise RuntimeError("The variants store is not open.")
    return _store


# One save at a time, so that two at the same moment can't pass a limit or take the same name.
# This works because the app runs as one process (see docs/production.md).
_locks: WeakValueDictionary = WeakValueDictionary()


def _lock(name: str) -> asyncio.Lock:
    return _locks.setdefault(name, asyncio.Lock())


def _rules(variant: Variant) -> tuple[str, ...]:
    return ("games", str(variant.game_id), "variants", variant.id)


def _names(game_id: int) -> tuple[str, ...]:
    return ("games", str(int(game_id)), "variant_names")


APP_CODE = re.compile(r"\[\s*(?:ref|buy)\s*:[^\[\]]*\]?", re.IGNORECASE)


def clean(text: str) -> str:
    """One line, without links or the app's own [ref:...] and [buy:...] codes, which would let a
    player's text pass itself off as the rulebook or an approved shop."""
    text = "".join(" " if unicodedata.category(c) == "Cc" else c for c in text or "")
    while True:
        cleaned = " ".join(APP_CODE.sub("", strip_links(text)).split())
        if cleaned == text:
            return cleaned
        text = cleaned


def clean_name(name: str) -> str:
    return " ".join(re.sub(r"[*`<>\[\]|]", "", clean(name)).split())


def _key(text: str) -> str:
    """Same text, ignoring case and spacing -> same key, so it can't be saved twice."""
    text = "".join(c for c in unicodedata.normalize("NFKC", text) if unicodedata.category(c) != "Cf")
    return hashlib.sha256(" ".join(text.casefold().split()).encode()).hexdigest()[:12]


def _variant(item: Item) -> Variant:
    return Variant(item.key, item.value["game_id"], item.value["name"], item.value["created_by"])


# --- Variants --------------------------------------------------------------------------------


async def find_variant(store: BaseStore, game_id: int, name: str) -> Variant | None:
    item = await store.aget(_names(game_id), _key(clean_name(name)))
    return _variant(item) if item else None


async def variants(store: BaseStore, game_id: int) -> list[tuple[Variant, int]]:
    """The game's variants by name, each with its number of rules."""
    items = await store.asearch(_names(game_id), limit=EVERYTHING)
    rules = await store.asearch(("games", str(int(game_id)), "variants"), limit=EVERYTHING)
    counts = Counter(rule.namespace[-1] for rule in rules)
    found = sorted((_variant(item) for item in items), key=lambda v: v.name.casefold())
    return [(v, counts[v.id]) for v in found]


async def create_variant(store: BaseStore, game_id: int, name: str, user_id: int) -> tuple[Variant, bool]:
    """Returns (variant, created); created is False if the game already has one with that name."""
    name = clean_name(name)
    async with _lock("create"):
        if existing := await find_variant(store, game_id, name):
            return existing, False
        own = {"kind": "variant", "created_by": user_id}
        if len(await store.asearch(("games",), filter=own, limit=EVERYTHING)) >= MAX_VARIANTS:
            raise LimitReached(f"Not created: a player can have at most {MAX_VARIANTS} variants.")
        value = {**own, "name": name, "game_id": int(game_id)}
        await store.aput(_names(game_id), _key(name), value, index=False)
    return Variant(_key(name), int(game_id), name, user_id), True


async def delete_game(store: BaseStore, game_id: int) -> int:
    """Delete all of a game's variants and their rules. Returns how many items went."""
    items = await store.asearch(("games", str(int(game_id))), limit=EVERYTHING)
    for item in items:
        await store.adelete(item.namespace, item.key)
    return len(items)


# --- Rules -----------------------------------------------------------------------------------


async def recall(store: BaseStore, variant: Variant, query: str) -> list[Fact]:
    """All of the variant's rules, closest to the query first."""
    items = await store.asearch(_rules(variant), query=query, limit=EVERYTHING)
    return [Fact(item.key, item.value["fact"], item.score) for item in items]


async def remember(store: BaseStore, variant: Variant, fact: str) -> tuple[Fact, bool, int]:
    """Save a rule. Returns (fact, created, rules in the variant); created is False if it was there."""
    value = {"game_id": variant.game_id, "created_by": variant.creator_id}
    return await _save(store, _rules(variant), fact, value, f"a variant can have at most {MAX_RULES} rules", MAX_RULES)


async def forget(store: BaseStore, variant: Variant, key: str) -> Fact | None:
    """Remove a rule. Returns it, or None if the variant has no such rule."""
    return await _remove(store, _rules(variant), key)


async def _save(store: BaseStore, namespace: tuple, fact: str, value: dict, full: str, limit: int):
    fact = clean(fact)
    key = _key(fact)
    async with _lock("/".join(namespace)):
        saved = {item.key: item for item in await store.asearch(namespace, limit=EVERYTHING)}
        if key in saved:
            return Fact(key, saved[key].value["fact"]), False, len(saved)
        if len(saved) >= limit:
            raise LimitReached(f"Not saved: {full}.")
        await store.aput(namespace, key, {"fact": fact, **value})
    return Fact(key, fact), True, len(saved) + 1


async def _remove(store: BaseStore, namespace: tuple, key: str) -> Fact | None:
    item = await store.aget(namespace, key)
    if item is None:
        return None
    await store.adelete(namespace, key)
    return Fact(key, item.value["fact"])


# --- Publisher clarifications ----------------------------------------------------------------
# Official answers from a game's publisher, saved from a clarification chat (clarifications.py).


def _facts(game_id: int) -> tuple[str, ...]:
    return ("games", str(int(game_id)), "facts")


async def recall_facts(store: BaseStore, game_id: int, query: str | None = None) -> list[Fact]:
    """The closest clarifications to the query, or all of them without one."""
    limit = CLOSEST_FACTS if query else EVERYTHING
    items = await store.asearch(_facts(game_id), query=query or None, limit=limit)
    return [Fact(item.key, item.value["fact"], item.score) for item in items]


async def remember_fact(
    store: BaseStore, game_id: int, fact: str, user_id: int, clarification_id: int | None
) -> tuple[Fact, bool, int]:
    value = {"game_id": int(game_id), "created_by": user_id, "clarification_id": clarification_id}
    return await _save(store, _facts(game_id), fact, value, f"a game can have at most {MAX_FACTS} clarifications", MAX_FACTS)


async def forget_fact(store: BaseStore, game_id: int, key: str) -> Fact | None:
    return await _remove(store, _facts(game_id), key)


async def forget_clarification(store: BaseStore, game_id: int, clarification_id: int) -> None:
    """Remove the facts saved for one clarification."""
    for item in await store.asearch(_facts(game_id), filter={"clarification_id": clarification_id}, limit=EVERYTHING):
        await store.adelete(item.namespace, item.key)
