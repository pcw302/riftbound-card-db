"""Download the full card and set lists from the Riftcodex API.

Responses are saved unchanged in a timestamped folder under data/raw/, together
with a manifest holding each file's sha256. Later stages read only these files,
never the API, so a build can be repeated exactly from the same folder.
"""

import json
from datetime import datetime, timezone
from pathlib import Path

import httpx

from riftbound_card_db.errors import PipelineError
from riftbound_card_db.files import JsonObject, sha256_of

API_URL = "https://api.riftcodex.com"
PAGE_SIZE = 100  # the API's maximum page size
OFFLINE_FIX = "Check your internet connection, or run offline with `--source snapshot`."


def fetch_all_pages(client: httpx.Client, path: str, params: dict[str, str] | None = None) -> JsonObject:
    """Fetch every page of a paginated endpoint. Returns {"total": n, "items": [...]}."""
    items: list[JsonObject] = []
    page = 1
    while True:
        query: dict[str, str | int] = {}
        if params:
            query.update(params)  # e.g. the sort order
        query["page"] = page
        query["size"] = PAGE_SIZE
        try:
            response = client.get(path, params=query)
            response.raise_for_status()
            body: JsonObject = response.json()
        except httpx.HTTPStatusError as e:
            raise PipelineError(
                f"The API returned HTTP {e.response.status_code} for {e.request.url}.",
                OFFLINE_FIX,
            ) from e
        except httpx.HTTPError as e:
            raise PipelineError(f"Could not reach the API at {API_URL}{path}: {e}", OFFLINE_FIX) from e
        except json.JSONDecodeError as e:
            raise PipelineError(f"The API returned invalid JSON for {path} page {page}.", OFFLINE_FIX) from e

        if not isinstance(body, dict) or "items" not in body or "pages" not in body:
            raise PipelineError(
                f"Unexpected response shape from {path} page {page} (no 'items'/'pages').",
                "The API may have changed. Compare with https://api.riftcodex.com/docs, or use `--source snapshot`.",
            )
        # Check the types too: a string "pages" or an "items" that isn't a list would
        # otherwise cause a confusing crash, or silently add the wrong things.
        if not isinstance(body["items"], list) or not isinstance(body["pages"], int) or not isinstance(body.get("total"), int):
            raise PipelineError(
                f"Unexpected response from {path} page {page}: 'items' should be a list and 'pages'/'total' numbers.",
                "The API may have changed. Compare with https://api.riftcodex.com/docs, or use `--source snapshot`.",
            )
        items.extend(body["items"])
        if page >= body["pages"]:
            return {"total": body["total"], "items": items}
        page += 1


def make_client() -> httpx.Client:
    """The API client. retries=3 retries failed connections (not HTTP error codes)."""
    return httpx.Client(base_url=API_URL, timeout=30, transport=httpx.HTTPTransport(retries=3))


def api_set_ids(client: httpx.Client) -> dict[str, str]:
    """The sets the API lists now, as {set_id: name}. One small request; downloads no cards."""
    items = fetch_all_pages(client, "/sets")["items"]
    for item in items:
        if not isinstance(item, dict) or "set_id" not in item:
            raise PipelineError(
                f"A set from /sets has no 'set_id': {str(item)[:200]}",
                "The API may have changed. Compare with https://api.riftcodex.com/docs.",
            )
    return {str(item["set_id"]): str(item.get("name", item["set_id"])) for item in items}


def fetch_catalog(raw_root: Path, client: httpx.Client | None = None) -> Path:
    """Fetch cards and sets into a new folder raw_root/<UTC timestamp>/ and return it."""
    if client is None:
        client = make_client()
    with client:
        # A fixed sort order keeps pages from shifting while we page through them.
        cards = fetch_all_pages(client, "/cards", {"sort": "public_code"})
        sets = fetch_all_pages(client, "/sets")

    fetched_at = datetime.now(timezone.utc)
    out_dir = raw_root / fetched_at.strftime("%Y%m%dT%H%M%SZ")
    out_dir.mkdir(parents=True, exist_ok=False)
    files = {"cards.json": cards, "sets.json": sets}
    for name, data in files.items():
        (out_dir / name).write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")

    manifest = {
        "source": API_URL,
        "fetched_at": fetched_at.isoformat(),
        "files": {name: sha256_of(out_dir / name) for name in files},
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    return out_dir
