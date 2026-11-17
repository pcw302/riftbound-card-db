"""Fetch tests use httpx.MockTransport, so they never touch the network."""

import json
import math
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from conftest import BASE_SET, make_card
from riftbound_card_db.catalog.checks import validate_raw
from riftbound_card_db.catalog.fetch import API_URL, api_set_ids, fetch_catalog
from riftbound_card_db.errors import PipelineError


Handler = Callable[[httpx.Request], httpx.Response]


def fake_api(cards: list[dict[str, Any]], page_size: int = 2) -> Handler:
    """A tiny fake of the Riftcodex API that pages results like the real one."""

    def handler(request: httpx.Request) -> httpx.Response:
        items = cards if request.url.path == "/cards" else [BASE_SET]
        page = int(request.url.params["page"])
        pages = max(1, math.ceil(len(items) / page_size))  # at least one page, even when empty
        chunk = items[(page - 1) * page_size: page * page_size]  # the items on this page
        return httpx.Response(200, json={"items": chunk, "total": len(items), "page": page, "size": page_size, "pages": pages})

    return handler


def client_for(handler: Handler) -> httpx.Client:
    return httpx.Client(base_url=API_URL, transport=httpx.MockTransport(handler))


def test_fetch_collects_every_page(tmp_path: Path) -> None:
    cards = [make_card(n) for n in range(1, 6)]  # 5 cards over 3 pages of 2
    raw = fetch_catalog(tmp_path, client_for(fake_api(cards)))
    saved = json.loads((raw / "cards.json").read_text())
    assert [c["id"] for c in saved["items"]] == ["c1", "c2", "c3", "c4", "c5"]
    # The saved folder passes validation, so the manifest checksums are right.
    # (5 cards vs the set's card_count of 3 is only a warning.)
    assert len(validate_raw(raw).cards) == 5


def test_http_error_suggests_snapshot(tmp_path: Path) -> None:
    client = client_for(lambda request: httpx.Response(500))
    with pytest.raises(PipelineError) as exc:
        fetch_catalog(tmp_path, client)
    assert "HTTP 500" in str(exc.value)
    assert "--source snapshot" in str(exc.value)
    assert list(tmp_path.iterdir()) == []  # nothing half-saved


def test_unreachable_api_suggests_snapshot(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no network")

    with pytest.raises(PipelineError, match="--source snapshot"):
        fetch_catalog(tmp_path, client_for(handler))


def test_unexpected_response_shape(tmp_path: Path) -> None:
    client = client_for(lambda request: httpx.Response(200, json={"cards": []}))
    with pytest.raises(PipelineError, match="Unexpected response shape"):
        fetch_catalog(tmp_path, client)



def test_wrong_types_in_response(tmp_path: Path) -> None:
    def text_instead_of_numbers(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"items": [], "total": "lots", "page": 1, "size": 100, "pages": "one"})

    with pytest.raises(PipelineError, match="'pages'/'total' numbers"):
        fetch_catalog(tmp_path, client_for(text_instead_of_numbers))


def test_api_set_ids_maps_id_to_name() -> None:
    assert api_set_ids(client_for(fake_api([]))) == {"TST": "Test Set"}


def test_api_set_ids_offline_is_a_pipeline_error() -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no network")

    with pytest.raises(PipelineError):
        api_set_ids(client_for(down))


def test_api_set_ids_item_without_set_id_is_a_pipeline_error() -> None:
    for bad in ({"name": "No id"}, "TST"):
        def handler(request: httpx.Request, bad: object = bad) -> httpx.Response:
            return httpx.Response(200, json={"items": [bad], "total": 1, "page": 1, "size": 1, "pages": 1})

        with pytest.raises(PipelineError, match="set_id") as caught:
            api_set_ids(client_for(handler))
        assert "API may have changed" in caught.value.fix
