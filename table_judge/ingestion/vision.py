"""Agent factory for rulebook ingestion.

Kept separate from the chat agent in agent.py. A vision model reads a whole
rulebook PDF and returns chunk-ready markdown. Runs are traced to their own
LangSmith agent (LANGSMITH_INGESTION_AGENT_ID) so they don't mix with chat traces.
"""

import logging
import os

from langchain.agents import create_agent
from langchain_openai import ChatOpenAI
from langsmith import utils as ls_utils
from langsmith.address import agent_address

from table_judge.core.config import DEFAULT_BASE_URL, ConfigError, check_tracing_config

logger = logging.getLogger(__name__)

DEFAULT_VISION_MODEL = "openai/gpt-5"
DEFAULT_INGESTION_AGENT_ID = "table-judge-ingestion"

INGEST_PROMPT = """\
You convert board game rulebook PDFs into Markdown for TableJudge, a rules assistant \
that answers players' questions by quoting and citing the publisher's own rulebook. \
Your Markdown will be split into chunks at its headings, and each chunk is retrieved \
on its own, so completeness, faithfulness and clear structure matter more than brevity.

## Faithfulness
- Transcribe the entire rulebook, every page, from first to last. Do not summarize, \
shorten, merge or skip rules, and never add rules, interpretations or advice of your own.
- Keep the publisher's wording, numbers, keywords, capitalization, exceptions and edge \
cases exactly. If something is unreadable, write [illegible] rather than guessing.

## Structure (for chunking)
- Start with exactly one `#` heading: the game's name.
- Use `##` for each major section of the rulebook (e.g. Components, Setup, Turn \
Overview, Combat, Scoring, End of Game) and `###` / `####` for subsections, following \
the rulebook's own hierarchy and order.
- Make every heading understandable on its own, because chunks are read out of context: \
include the parent topic when the original heading is vague, e.g. \
`### Combat – Resolving Damage` rather than `### Resolving`.
- Keep each section focused on one topic. Don't leave long stretches of text without a heading.
- At the point where each PDF page's content begins, insert `<!-- page: N -->` on its own \
line, where N is the PDF page number (first page = 1). These markers are used for \
citations, so place one for every page, including pages that are mostly images.

## Images, diagrams and layout
Rulebooks put many rules in pictures. Capture everything a player would learn from them:
- Diagrams, setup illustrations and worked examples: describe them under a blockquote \
starting `> **Figure (page N):**`. State what is shown, positions, counts and colours of \
components where they matter, the sequence of steps, and the rule the example \
demonstrates. Transcribe any captions or callout text exactly.
- Icons and symbols: explain what each one means wherever it is defined, as a list of \
`**Icon name** – meaning`. When icons appear inline in rules text, write their name in \
square brackets, e.g. [Coin].
- Component lists: give them as lists with quantities.
- Card, tile and board anatomy: describe each labelled area and what it is for.
- Tables: reproduce them as Markdown tables.
- Sidebars, notes, clarifications, FAQs, variants and designer's notes: keep them in the \
section they belong to, labelled, e.g. `> **Note:** ...`, `#### Variant: ...`.

## Leave out
Decorative artwork, page headers and footers, printed page numbers, repeated running \
titles, and the table of contents.

## Output
Return only the Markdown document. Do not wrap it in a code fence and do not add any \
commentary before or after it.
"""

_agent = None


def vision_model_name() -> str:
    return os.getenv("INGEST_VISION_MODEL") or DEFAULT_VISION_MODEL


def build_ingestion_agent():
    """Build (once) the ingestion agent: a vision model with no tools."""
    global _agent
    if _agent is not None:
        return _agent

    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        raise ConfigError(
            "OPENAI_API_KEY is not set. Copy .env.example to .env and add your OpenRouter key."
        )
    check_tracing_config()

    base_url = os.getenv("OPENAI_BASE_URL") or DEFAULT_BASE_URL
    extra = {}
    if "openrouter.ai" in base_url:
        # Have OpenRouter pass the PDF to the model natively (page images and text),
        # not as text extracted on OpenRouter's side.
        extra["extra_body"] = {"plugins": [{"id": "file-parser", "pdf": {"engine": "native"}}]}

    model = ChatOpenAI(
        model=vision_model_name(),
        base_url=base_url,
        api_key=api_key,
        max_tokens=64000,  # a whole rulebook can become long Markdown
        timeout=900,  # whole-PDF conversions take minutes
        **extra,
    )
    _agent = create_agent(model, tools=[], system_prompt=INGEST_PROMPT)
    return _agent


def ingestion_address():
    """The LangSmith agent address for ingestion traces, or None (tracing off / invalid)."""
    if os.getenv("LANGSMITH_TRACING", "").lower() != "true":
        return None
    agent_id = os.getenv("LANGSMITH_INGESTION_AGENT_ID") or DEFAULT_INGESTION_AGENT_ID
    environment = os.getenv("LANGSMITH_AGENT_ENVIRONMENT") or ""
    try:
        return agent_address(agent_id, environment)
    except ls_utils.LangSmithUserError as e:
        logger.warning("Ingestion traces will use the default LangSmith destination: %s", e)
        return None
