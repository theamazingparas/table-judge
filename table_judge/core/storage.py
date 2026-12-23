"""Supabase Storage: rulebook PDFs, their generated Markdown and page images.

In production this is the Supabase project; locally, Supabase's Storage server in Docker
(docker-compose.yml), which has the same API.

Uses the Storage REST API with the project's secret (service_role) key, server-side
only. Both files of a rulebook live in one folder:
    games/{game_id}/rulebooks/{rulebook_id}/{slug}.pdf
    games/{game_id}/rulebooks/{rulebook_id}/{slug}.md
    games/{game_id}/rulebooks/{rulebook_id}/pages/0001.webp   (one image per PDF page)
"""

import os
from dataclasses import dataclass
from urllib.parse import quote

import httpx

DEFAULT_BUCKET = "rulebooks"
MAX_FILE_BYTES = 50 * 1024 * 1024
ALLOWED_MIME_TYPES = ["application/pdf", "text/markdown", "image/webp"]


class StorageError(RuntimeError):
    """A Storage API call failed, or Storage isn't configured."""


@dataclass(frozen=True)
class StoredObject:
    bucket: str
    path: str
    object_id: str | None  # uuid of the storage.objects row, when Supabase returns it


def bucket_name() -> str:
    return os.getenv("SUPABASE_STORAGE_BUCKET") or DEFAULT_BUCKET


def _config() -> tuple[str, str]:
    """(Storage API address, key). STORAGE_API_URL is for the local storage container, which
    has no /storage/v1 prefix; Supabase projects only need SUPABASE_URL."""
    url, key = os.getenv("STORAGE_API_URL"), os.getenv("SUPABASE_SECRET_KEY")
    if not url and os.getenv("SUPABASE_URL"):
        url = f"{os.environ['SUPABASE_URL'].rstrip('/')}/storage/v1"
    if not url or not key:
        raise StorageError("SUPABASE_URL and SUPABASE_SECRET_KEY must be set (see docs/production.md).")
    return url.rstrip("/"), key


def _headers(key: str) -> dict[str, str]:
    # New-style secret keys (sb_secret_...) go in apikey; legacy service_role JWTs work in both.
    return {"apikey": key, "Authorization": f"Bearer {key}"}


def _client(transport: httpx.AsyncBaseTransport | None = None) -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=10.0), transport=transport)


def rulebook_folder(game_id: int, rulebook_id: int) -> str:
    return f"games/{game_id}/rulebooks/{rulebook_id}"


def page_image_path(folder: str, page_number: int, extension: str) -> str:
    return f"{folder}/pages/{page_number:04d}.{extension}"


async def upload(
    data: bytes,
    path: str,
    content_type: str,
    *,
    upsert: bool = False,
    transport: httpx.AsyncBaseTransport | None = None,
    client: httpx.AsyncClient | None = None,
) -> StoredObject:
    base, key = _config()
    bucket = bucket_name()
    url = f"{base}/object/{quote(bucket)}/{quote(path)}"
    headers = {**_headers(key), "content-type": content_type, "x-upsert": "true" if upsert else "false"}
    try:
        if client is not None:  # shared client: many page uploads reuse one connection pool
            response = await client.post(url, content=data, headers=headers)
        else:
            async with _client(transport) as own:
                response = await own.post(url, content=data, headers=headers)
    except httpx.HTTPError as e:
        raise StorageError(f"Could not reach Supabase Storage: {e}") from e
    if response.status_code >= 400:
        raise StorageError(f"Supabase Storage upload failed ({response.status_code}): {_message(response)}")
    body = response.json() if response.content else {}
    return StoredObject(bucket=bucket, path=path, object_id=body.get("Id") or body.get("id"))


async def upload_pdf(data: bytes, path: str, **kw) -> StoredObject:
    return await upload(data, path, "application/pdf", **kw)


async def upload_markdown(text: str, path: str, **kw) -> StoredObject:
    return await upload(text.encode("utf-8"), path, "text/markdown", **kw)


async def upload_page_image(data: bytes, path: str, content_type: str, **kw) -> StoredObject:
    # Upsert: a retry after a partial failure overwrites the same page.
    return await upload(data, path, content_type, upsert=True, **kw)


async def download(path: str, *, transport: httpx.AsyncBaseTransport | None = None) -> bytes:
    base, key = _config()
    url = f"{base}/object/{quote(bucket_name())}/{quote(path)}"
    async with _client(transport) as client:
        try:
            response = await client.get(url, headers=_headers(key))
        except httpx.HTTPError as e:
            raise StorageError(f"Could not reach Supabase Storage: {e}") from e
    if response.status_code >= 400:
        raise StorageError(f"Supabase Storage download failed ({response.status_code}): {_message(response)}")
    return response.content


async def delete(paths: list[str], *, transport: httpx.AsyncBaseTransport | None = None) -> None:
    """Delete these files. Paths that don't exist are skipped."""
    base, key = _config()
    async with _client(transport) as client:
        for start in range(0, len(paths), 1000):  # the most Storage deletes in one request
            try:
                response = await client.request(
                    "DELETE",
                    f"{base}/object/{quote(bucket_name())}",
                    headers=_headers(key),
                    json={"prefixes": paths[start : start + 1000]},
                )
            except httpx.HTTPError as e:
                raise StorageError(f"Could not reach Supabase Storage: {e}") from e
            if response.status_code >= 400:
                raise StorageError(f"Supabase Storage delete failed ({response.status_code}): {_message(response)}")


async def ensure_bucket(*, transport: httpx.AsyncBaseTransport | None = None) -> str:
    """Create the private bucket, or bring an existing one's settings up to date.

    Returns 'created' or 'updated'.
    """
    base, key = _config()
    bucket = bucket_name()
    settings = {"public": False, "file_size_limit": MAX_FILE_BYTES, "allowed_mime_types": ALLOWED_MIME_TYPES}
    async with _client(transport) as client:
        got = await client.get(f"{base}/bucket/{quote(bucket)}", headers=_headers(key))
        if got.status_code == 200:
            updated = await client.put(
                f"{base}/bucket/{quote(bucket)}", headers=_headers(key), json=settings
            )
            if updated.status_code >= 400:
                raise StorageError(
                    f"Could not update bucket {bucket!r} ({updated.status_code}): {_message(updated)}"
                )
            return "updated"
        created = await client.post(
            f"{base}/bucket",
            headers=_headers(key),
            json={"id": bucket, "name": bucket, **settings},
        )
    if created.status_code >= 400:
        raise StorageError(f"Could not create bucket {bucket!r} ({created.status_code}): {_message(created)}")
    return "created"


def _message(response: httpx.Response) -> str:
    try:
        body = response.json()
        return body.get("message") or body.get("error") or response.text
    except ValueError:
        return response.text[:300]
