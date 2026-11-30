"""Cards for sets the Riftcodex API doesn't list yet, from RiftHunt (decided 2026-11-28).

Radiance (RAD) went on sale 2026-10-23, but Riftcodex still lacked it a month later, and on
2026-11-28 Riftcodex answered scripts with a Cloudflare check (403) as well. RiftHunt
(https://rifthunt.com/api/) is free, needs no key, takes its data from Riot's card gallery,
and its fields are close to Riftcodex's (checked against Vendetta: same printed codes,
TCGplayer ids, image addresses and alternate-art / overnumbered / signature flags).

The download is saved unchanged as supplement.json in the raw folder, with its sha256 in
the manifest like the Riftcodex files, and is turned into Riftcodex-shaped records only
when validating, so a build can still be repeated exactly from one folder.

Only the sets in SUPPLEMENT_SETS are taken, and only while Riftcodex lacks them: Riftcodex
stays the source for everything it has, so no card id already in someone's collection
changes. A supplement card's id is its printed code ("rad-001-167"), the `riftbound_id`
Riftcodex will give that printing; Riftcodex's own ids are database ids ("6a56ab96…")
that nobody can predict. When Riftcodex adds Radiance, its records take over and the ids
change: see `docs/radiance-plan.md` (what to do then).
"""

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

import httpx

from riftbound_card_db.errors import PipelineError
from riftbound_card_db.files import JsonObject, read_json_object, sha256_of

SUPPLEMENT_URL = "https://api.rifthunt.com/bulk/cards"
SUPPLEMENT_FILE = "supplement.json"
# Sets to take from RiftHunt when Riftcodex lacks them. Add a set here to take it too
# (RiftHunt also has K/DA, Secret Garden and the Worlds bundle, which we haven't needed).
SUPPLEMENT_SETS = ("RAD",)
# The same polite, contact-free User-Agent as the price download (catalog/prices.py).
USER_AGENT = "riftbound-card-db (student project; catalog refreshed at most daily)"
FIX = "Check your internet connection and try again, or build from an older raw folder with `build --raw DIR`."


def make_supplement_client() -> httpx.Client:
    return httpx.Client(timeout=60, headers={"User-Agent": USER_AGENT}, transport=httpx.HTTPTransport(retries=3))


def fetch_supplement(client: httpx.Client | None = None) -> JsonObject:
    """RiftHunt's whole catalogue ({"sets": [...], "cards": [...]}, about 2 MB), unchanged."""
    if client is None:
        client = make_supplement_client()
    with client:
        try:
            response = client.get(SUPPLEMENT_URL)
            response.raise_for_status()
            body: JsonObject = response.json()
        except httpx.HTTPStatusError as e:
            raise PipelineError(f"RiftHunt returned HTTP {e.response.status_code} for {SUPPLEMENT_URL}.", FIX) from e
        except httpx.HTTPError as e:
            raise PipelineError(f"Could not reach RiftHunt at {SUPPLEMENT_URL}: {e}", FIX) from e
        except json.JSONDecodeError as e:
            raise PipelineError(f"RiftHunt returned invalid JSON for {SUPPLEMENT_URL}.", FIX) from e
    check_shape(body)
    return body


def check_shape(body: object) -> None:
    if not (isinstance(body, dict) and isinstance(body.get("cards"), list) and isinstance(body.get("sets"), list)):
        raise PipelineError(
            "RiftHunt's bulk download has no 'cards' and 'sets' lists.",
            "RiftHunt may have changed its format: compare with https://rifthunt.com/api/ and update "
            "catalog/supplement.py.",
        )


def to_riftcodex_card(item: JsonObject) -> JsonObject:
    """One RiftHunt card as the record Riftcodex would give (only the fields models.Card
    reads, plus `source`). Missing fields are left out or None, so validation names them."""
    code = item.get("riftboundId")
    plain = item.get("text")
    return {
        "id": code,  # the printed code: see the module docstring
        "name": item.get("name"),
        "riftbound_id": code,
        "tcgplayer_id": str(item["tcgId"]) if item.get("tcgId") else None,
        "collector_number": item.get("num"),
        "attributes": {"energy": item.get("energy"), "might": item.get("might"), "power": item.get("power")},
        "classification": {"type": item.get("type"), "supertype": item.get("supertype"),
                           "rarity": item.get("rarity"), "domain": item.get("domains")},
        # Riftcodex writes "[NO TEXT]" for a card without rules text (the runes); RiftHunt gives null.
        "text": {"plain": plain if plain else "[NO TEXT]", "rich": item.get("rich") or "<p>[NO TEXT]</p>",
                 "flavour": item.get("flavour") or None},
        "set": {"set_id": item.get("set"), "label": item.get("setName")},
        # 16 Radiance printings (showcase runes, tokens) have no artist on RiftHunt: "" = unknown.
        "media": {"image_url": item.get("imgUrl"), "artist": item.get("artist") or ""},
        "tags": item.get("tags") or [],
        "orientation": item.get("orientation"),
        "metadata": {"clean_name": item.get("cleanName"), "updated_on": None,
                     "alternate_art": item.get("alt"), "overnumbered": item.get("over"),
                     "signature": item.get("sig")},
        "source": "rifthunt",
    }


def to_riftcodex_set(item: JsonObject) -> JsonObject:
    released = item.get("released")
    return {"id": item.get("id"), "set_id": item.get("id"), "name": item.get("name"),
            "card_count": item.get("count"),
            "published_on": f"{released}T00:00:00" if isinstance(released, str) else released,
            "source": "rifthunt"}


def extra_records(body: object, riftcodex_set_ids: set[str]) -> tuple[list[JsonObject], list[JsonObject]]:
    """(cards, sets) to add to Riftcodex's: the SUPPLEMENT_SETS that Riftcodex lacks."""
    check_shape(body)
    assert isinstance(body, dict)
    wanted = set(SUPPLEMENT_SETS) - riftcodex_set_ids
    sets = [to_riftcodex_set(s) for s in body["sets"] if isinstance(s, dict) and s.get("id") in wanted]
    cards = [to_riftcodex_card(c) for c in body["cards"] if isinstance(c, dict) and c.get("set") in wanted]
    return cards, sets


def save_supplement(raw_dir: Path, body: JsonObject) -> None:
    """Write the download into a raw folder this run just made, and add its sha256 to the
    manifest (Riftcodex's own files and checksums are left as they are)."""
    (raw_dir / SUPPLEMENT_FILE).write_text(json.dumps(body, indent=1, ensure_ascii=False), encoding="utf-8")
    manifest = read_json_object(raw_dir / "manifest.json", ("files",), FIX)
    manifest["files"][SUPPLEMENT_FILE] = sha256_of(raw_dir / SUPPLEMENT_FILE)
    manifest["supplement_source"] = SUPPLEMENT_URL
    manifest["supplement_fetched_at"] = datetime.now(timezone.utc).isoformat()
    (raw_dir / "manifest.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")


def copy_riftcodex_files(base_dir: Path, raw_root: Path) -> Path:
    """A new raw folder holding `base_dir`'s Riftcodex files, byte for byte, for when
    Riftcodex can't be reached: `update --source supplement` then adds only RiftHunt's."""
    out_dir = raw_root / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_dir.mkdir(parents=True, exist_ok=False)
    base = read_json_object(base_dir / "manifest.json", ("files",), FIX)
    for name in ("cards.json", "sets.json"):
        shutil.copyfile(base_dir / name, out_dir / name)
    manifest = {
        "source": base.get("source"),
        "fetched_at": base.get("fetched_at"),
        "copied_from": base_dir.name,  # Riftcodex wasn't downloaded again
        "files": {name: base["files"][name] for name in ("cards.json", "sets.json")},
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    return out_dir
