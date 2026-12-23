"""Delete guests who started more than 30 days ago, with their chats and the agent's memory of them.

A guest's session ends after 14 days and can't be renewed, so nobody can still be using these.
Run with: uv run python scripts/delete_old_guests.py
"""

import os
import sys
from pathlib import Path

import psycopg
from dotenv import load_dotenv
from langgraph.checkpoint.postgres import PostgresSaver
from psycopg.rows import dict_row

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from table_judge.core.auth import GUEST_PREFIX  # noqa: E402

DAYS = 30


def main() -> int:
    load_dotenv()
    url = os.getenv("SUPABASE_DB_URL")
    if not url:
        print("SUPABASE_DB_URL is not set in .env.", file=sys.stderr)
        return 1
    with psycopg.connect(url, autocommit=True, prepare_threshold=None, row_factory=dict_row) as conn:
        guests = conn.execute(
            'select id from public."User" where starts_with(identifier, %s)'
            ' and "createdAt" < now() - make_interval(days => %s)',
            (GUEST_PREFIX, DAYS),
        ).fetchall()
        for guest in guests:
            # The memory first: it isn't linked to the account, so it could no longer be found afterwards.
            for thread in conn.execute('select id from public."Thread" where "userId" = %s', (guest["id"],)).fetchall():
                PostgresSaver(conn).delete_thread(thread["id"])
            conn.execute('delete from public."User" where id = %s', (guest["id"],))  # and, by cascade, its chats
    print(f"Deleted {len(guests)} guests older than {DAYS} days.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
