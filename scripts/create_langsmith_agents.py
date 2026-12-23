"""One-time setup: create the LangSmith agents that TableJudge traces to.

LangSmith agents must exist before they can receive traces. This creates:
- LANGSMITH_AGENT_ID           (chat)       default "table-judge"
- LANGSMITH_INGESTION_AGENT_ID (ingestion)  default "table-judge-ingestion"

Each comes with the local, development, staging and production environments.
Safe to re-run: agents that already exist are reported and left alone.
Uses LANGSMITH_API_KEY from .env, which needs permission to create projects.

Run with: uv run python scripts/create_langsmith_agents.py
"""

import os
import sys

from dotenv import load_dotenv
from langsmith import Client
from langsmith._exceptions import ConflictError


def main() -> int:
    load_dotenv()
    if not os.getenv("LANGSMITH_API_KEY"):
        print("LANGSMITH_API_KEY is not set in .env.", file=sys.stderr)
        return 1

    agents = {
        os.getenv("LANGSMITH_AGENT_ID") or "table-judge": "TableJudge chat",
        os.getenv("LANGSMITH_INGESTION_AGENT_ID") or "table-judge-ingestion": "TableJudge ingestion",
    }
    client = Client()
    failed = False
    for agent_id, name in agents.items():
        try:
            client.agents.create(id=agent_id, name=name)
            print(f"created: {agent_id} ({name})")
        except ConflictError:
            print(f"already exists: {agent_id}")
        except Exception as e:
            failed = True
            print(f"failed: {agent_id}: {e}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
