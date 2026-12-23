"""Are the facts listed in seed/ingestion.yaml in what ingestion makes of the PDF?"""

import asyncio

import pytest
import yaml
from conftest import ROOT
from deepeval import assert_test
from deepeval.metrics import ContextualRecallMetric
from deepeval.test_case import LLMTestCase
from langsmith import tracing_context

from table_judge.ingestion import page_images
from table_judge.ingestion import pipeline as ingestion
from table_judge.ingestion.chunking import chunk_markdown
from table_judge.ingestion.vision import ingestion_address

_sections: dict[str, list[str]] = {}
CHECKS = yaml.safe_load((ROOT / "evals" / "seed" / "ingestion.yaml").read_text())


async def ingest(pdf: str) -> list[str]:
    """The sections the app would save and search. Each PDF is converted once per run."""
    if pdf not in _sections:
        path = ROOT / pdf
        assert path.is_file(), f"PDF not found: {pdf} (paths start at the project folder)"
        data = path.read_bytes()
        with tracing_context(address=ingestion_address(), tags=["ingestion", "eval"]):
            markdown = await ingestion._convert(data, path.name, {"eval": True})
        chunks = ingestion.fit_chunk_pages(chunk_markdown(markdown), page_images.count_pages(data))
        _sections[pdf] = [chunk.embedding_text for chunk in chunks]
    return _sections[pdf]


@pytest.mark.parametrize(
    "check",
    # With -n, checks on the same PDF go to one worker, so it's still converted once.
    [pytest.param(c, id=c["name"], marks=pytest.mark.xdist_group(c["pdf"])) for c in CHECKS],
)
async def test_facts_are_present(check, judge):
    case = LLMTestCase(
        name=check["name"],
        input=check["pdf"],
        expected_output="\n".join(check["facts"]),
        retrieval_context=await ingest(check["pdf"]),
    )
    # The score is the share of facts found.
    await asyncio.to_thread(assert_test, case, [ContextualRecallMetric(threshold=1.0, model=judge)])
