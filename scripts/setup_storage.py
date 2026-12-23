"""Setup: create the private Supabase Storage bucket for rulebooks, or update its settings.

The bucket (SUPABASE_STORAGE_BUCKET, default "rulebooks") is private, accepts PDFs,
Markdown and WebP page images, and limits files to 50 MB. Safe to re-run; re-run it after
upgrading so an existing bucket accepts new file types.

Run with: uv run python scripts/setup_storage.py
"""

import asyncio
import sys
from pathlib import Path

from dotenv import load_dotenv

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from table_judge.core import storage  # noqa: E402


def main() -> int:
    load_dotenv()
    try:
        result = asyncio.run(storage.ensure_bucket())
    except storage.StorageError as e:
        print(f"failed: {e}", file=sys.stderr)
        return 1
    print(f"{result}: bucket {storage.bucket_name()!r}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
