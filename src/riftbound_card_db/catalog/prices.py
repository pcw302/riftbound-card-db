"""Card prices: TCGplayer market prices, downloaded from tcgcsv.com (docs/price-plan.md).

TCGplayer's own API takes no new developers, so the prices come from tcgcsv.com, which
republishes them as JSON once a day (about 20:00 UTC). Riftbound is category 89; each
set is a "group" with its own price list. A product is priced separately for each
finish ("Normal" and "Foil").

Same rules as the catalog:
  - fetch_prices saves the replies unchanged in data/raw_prices/<UTC timestamp>/ with a
    manifest of sha256 checksums, and build_prices reads only those files, so a build
    can be repeated exactly;
  - data/prices.db is rebuilt into a .tmp file and swapped in, so a failed build never
    damages the working one. It is separate from catalog.db because prices change every
    day while the catalog only changes when a set comes out.
Our cards are matched by `cards.tcgplayer_id`, which is tcgcsv's `productId`.
"""

import json
import os
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import httpx

from riftbound_card_db.catalog.lookup import open_catalog, open_locked, placeholders
from riftbound_card_db.collection.db import FINISHES
from riftbound_card_db.errors import PipelineError
from riftbound_card_db.files import JsonObject, read_json_object, sha256_of

TCGCSV_URL = "https://tcgcsv.com"
CATEGORY_ID = 89  # "Riftbound League of Legends Trading Card Game" on TCGplayer
# tcgcsv sends an empty reply to clients without a real User-Agent.
USER_AGENT = "riftbound-card-db (student project; prices refreshed at most daily)"
# tcgcsv's subTypeName ("Normal", "Foil") -> how we store it. Built from db.FINISHES, the one
# list of finishes, so the two can't disagree. A new finish fails validation.
TCGCSV_FINISHES = {finish.title(): finish for finish in FINISHES}
MAX_SHRINK = 0.10  # like the catalog: a much shorter price list means a bad download
OFFLINE_FIX = "Check your internet connection and run `uv run riftbound-card-db prices` again."
REFETCH_FIX = "Delete that folder and run `uv run riftbound-card-db prices` again."
STALE_DAYS = 7  # the app warns when prices are older than this


# --- Download -------------------------------------------------------------------------------


def get_results(client: httpx.Client, path: str) -> JsonObject:
    """GET a tcgcsv JSON file, which looks like {"success": true, "results": [...]}."""
    try:
        response = client.get(path)
        response.raise_for_status()
        body = response.json()
    except httpx.HTTPStatusError as e:
        raise PipelineError(f"tcgcsv.com returned HTTP {e.response.status_code} for {path}.", OFFLINE_FIX) from e
    except httpx.HTTPError as e:
        raise PipelineError(f"Could not reach tcgcsv.com ({path}): {e}", OFFLINE_FIX) from e
    except json.JSONDecodeError as e:
        raise PipelineError(f"tcgcsv.com sent something that isn't JSON for {path}.", OFFLINE_FIX) from e
    if not isinstance(body, dict) or not isinstance(body.get("results"), list):
        raise PipelineError(
            f"Unexpected reply from tcgcsv.com for {path} (no 'results' list).",
            "tcgcsv may have changed its format: compare with https://tcgcsv.com/docs.",
        )
    return body


def fetch_prices(raw_root: Path, client: httpx.Client | None = None) -> Path:
    """Download every Riftbound price list into raw_root/<UTC timestamp>/ and return it."""
    if client is None:
        client = httpx.Client(
            base_url=TCGCSV_URL, timeout=30, headers={"User-Agent": USER_AGENT},
            transport=httpx.HTTPTransport(retries=3),
        )
    with client:
        groups = get_results(client, f"/tcgplayer/{CATEGORY_ID}/groups")
        prices = {}
        for group in groups["results"]:
            group_id = group.get("groupId") if isinstance(group, dict) else None
            if not isinstance(group_id, int):
                raise PipelineError("A tcgcsv group has no numeric groupId.", "tcgcsv may have changed its format.")
            prices[group_id] = get_results(client, f"/tcgplayer/{CATEGORY_ID}/{group_id}/prices")
        # When tcgcsv last refreshed its data: shown in the app as the prices' date.
        try:
            updated = client.get("/last-updated.txt").text.strip()
        except httpx.HTTPError:
            updated = ""

    fetched_at = datetime.now(timezone.utc)
    # Microseconds in the name: two downloads in the same second still get their own folder.
    out_dir = raw_root / fetched_at.strftime("%Y%m%dT%H%M%S_%fZ")
    (out_dir / "prices").mkdir(parents=True, exist_ok=False)
    files = {"groups.json": groups, **{f"prices/{group_id}.json": body for group_id, body in prices.items()}}
    for name, data in files.items():
        (out_dir / name).write_text(json.dumps(data, indent=1), encoding="utf-8")
    manifest = {
        "source": TCGCSV_URL,
        "category_id": CATEGORY_ID,
        "fetched_at": fetched_at.isoformat(),
        "tcgcsv_updated": updated or fetched_at.isoformat(),
        "files": {name: sha256_of(out_dir / name) for name in files},
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    return out_dir


# --- Validate and build ------------------------------------------------------------------------


@dataclass(frozen=True)
class PriceRow:
    tcgplayer_id: str
    finish: str  # "normal" or "foil"
    market: float | None  # TCGplayer's estimate from recent sales; None if it has none yet
    low: float | None
    mid: float | None
    high: float | None


@dataclass(frozen=True)
class RawPrices:
    rows: list[PriceRow]
    updated: str  # when tcgcsv refreshed the data (ISO time)
    raw_sha256: str  # identifies exactly which download this is


def price(value: object, where: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PipelineError(f"{where}: a price should be a number, not {value!r}.", "tcgcsv may have changed its format.")
    return float(value)


def read_raw_prices(raw_dir: Path) -> RawPrices:
    """Check every file against the manifest, then read and validate the price rows."""
    if not (raw_dir / "manifest.json").is_file():
        raise PipelineError(f"No manifest.json in {raw_dir}.", REFETCH_FIX)
    manifest = read_json_object(raw_dir / "manifest.json", ("files", "tcgcsv_updated"), REFETCH_FIX)
    for name, checksum in manifest["files"].items():
        path = raw_dir / name
        if not path.is_file() or sha256_of(path) != checksum:
            raise PipelineError(f"{path} is missing or doesn't match manifest.json (edited or corrupted).", REFETCH_FIX)

    rows: list[PriceRow] = []
    seen: set[tuple[str, str]] = set()
    for name in sorted(manifest["files"]):
        if not name.startswith("prices/"):
            continue
        for item in read_json_object(raw_dir / name, ("results",), REFETCH_FIX)["results"]:
            where = f"{name} product {item.get('productId', '?') if isinstance(item, dict) else '?'}"
            if not isinstance(item, dict) or not isinstance(item.get("productId"), int):
                raise PipelineError(f"{where}: no numeric productId.", "tcgcsv may have changed its format.")
            sub_type = item.get("subTypeName")
            if sub_type not in TCGCSV_FINISHES:
                raise PipelineError(
                    f"{where}: unknown finish {sub_type!r}.",
                    "If TCGplayer added a new finish, add it to FINISHES in collection/db.py (and a migration for its CHECK).",
                )
            key = (str(item["productId"]), TCGCSV_FINISHES[sub_type])
            if key in seen:
                continue  # the same product listed in two groups: one price is enough
            seen.add(key)
            rows.append(PriceRow(key[0], key[1], *(price(item.get(f), where) for f in
                                                   ("marketPrice", "lowPrice", "midPrice", "highPrice"))))
    if not rows:
        raise PipelineError(f"The price download in {raw_dir} has no prices at all.", REFETCH_FIX)
    combined = "".join(manifest["files"][name] for name in sorted(manifest["files"]))
    return RawPrices(rows, str(manifest["tcgcsv_updated"]), combined)


def check_shrink(prices_db: Path, new_count: int) -> None:
    if not prices_db.is_file():
        return
    con = sqlite3.connect(prices_db)
    try:
        old_count: int = con.execute("SELECT count(*) FROM prices").fetchone()[0]
    except sqlite3.Error:
        return  # an unreadable old file is simply replaced
    finally:
        con.close()
    if new_count < old_count * (1 - MAX_SHRINK):
        raise PipelineError(
            f"The new price list has {new_count} prices, much fewer than the current {old_count}.",
            "tcgcsv may be mid-update: run `prices` again later. If the drop is expected, add `--allow-shrink`.",
        )


def build_prices(raw_dir: Path, prices_db: Path, allow_shrink: bool = False) -> int:
    """Rebuild prices.db from a raw download; returns how many prices it holds."""
    raw = read_raw_prices(raw_dir)
    if not allow_shrink:
        check_shrink(prices_db, len(raw.rows))
    tmp_path = prices_db.with_suffix(".db.tmp")
    tmp_path.unlink(missing_ok=True)
    con = sqlite3.connect(tmp_path)
    try:
        with con:
            con.executescript("""
                CREATE TABLE prices (
                    tcgplayer_id TEXT NOT NULL,   -- cards.tcgplayer_id in catalog.db
                    finish       TEXT NOT NULL CHECK (finish IN ('normal', 'foil')),
                    market       REAL,            -- US dollars; NULL = no recent sales
                    low          REAL,
                    mid          REAL,
                    high         REAL,
                    PRIMARY KEY (tcgplayer_id, finish)
                );
                CREATE TABLE price_info (
                    raw_dir        TEXT NOT NULL,
                    raw_sha256     TEXT NOT NULL,
                    tcgcsv_updated TEXT NOT NULL,  -- when the prices were current
                    built_at       TEXT NOT NULL
                );
            """)
            con.executemany(
                "INSERT INTO prices VALUES (?, ?, ?, ?, ?, ?)",
                [(r.tcgplayer_id, r.finish, r.market, r.low, r.mid, r.high) for r in raw.rows],
            )
            con.execute("INSERT INTO price_info VALUES (?, ?, ?, ?)",
                        (raw_dir.name, raw.raw_sha256, raw.updated, datetime.now(timezone.utc).isoformat()))
    finally:
        con.close()
    os.replace(tmp_path, prices_db)  # atomic swap, like build_db
    return len(raw.rows)


# --- Looking prices up ------------------------------------------------------------------------


@dataclass(frozen=True)
class FinishPrice:
    market: float | None
    low: float | None
    high: float | None


@dataclass(frozen=True)
class CardPrice:
    tcgplayer_id: str
    finishes: dict[str, FinishPrice]  # only the finishes TCGplayer sells: {"normal": ..., "foil": ...}

    @property
    def url(self) -> str:
        return f"https://www.tcgplayer.com/product/{self.tcgplayer_id}"

    def for_finish(self, finish: str) -> float | None:
        """The market price of one copy in `finish`. If the card isn't sold in that finish
        (e.g. a copy recorded as 'normal' before finishes were tracked, of a card only
        printed in foil), the other finish's price: the copy can only really be that one."""
        if finish in self.finishes:
            return self.finishes[finish].market
        for other in self.finishes.values():
            return other.market
        return None

    def finish_for(self, wanted: str) -> str:
        """The finish to record for a copy: `wanted` if the card is sold that way, else the
        finish it is sold in. The camera can't see foil, so this is the one rule for it:
        a foil-only card is never saved as normal, nor a normal-only card as foil."""
        if wanted in self.finishes:
            return wanted
        return next(iter(self.finishes), wanted)


@dataclass(frozen=True)
class PriceInfo:
    updated: datetime  # when tcgcsv's prices were current

    def age_days(self, now: datetime | None = None) -> float:
        return ((now or datetime.now(timezone.utc)) - self.updated).total_seconds() / 86400

    def is_stale(self, now: datetime | None = None) -> bool:
        return self.age_days(now) > STALE_DAYS


def price_info(prices_db: Path) -> PriceInfo | None:
    """When the prices are from, or None if they were never downloaded."""
    if not prices_db.is_file():
        return None
    con = open_locked(prices_db)  # pages call this: take turns (lookup.READ_LOCK)
    try:
        row = con.execute("SELECT tcgcsv_updated FROM price_info").fetchone()
    finally:
        con.close()
    if row is None:
        return None
    updated = datetime.fromisoformat(str(row[0]))
    return PriceInfo(updated if updated.tzinfo else updated.replace(tzinfo=timezone.utc))


def card_prices(prices_db: Path, catalog_db: Path, card_ids: list[str]) -> dict[str, CardPrice]:
    """{card_id: its prices} for the cards that have any. A card without a TCGplayer id,
    or without prices, is simply absent: it has no price, never a guessed one.
    No prices.db yet means no prices, not an error, so the app works before `prices` runs."""
    if not card_ids or not prices_db.is_file():
        return {}
    con = open_catalog(catalog_db)  # a missing catalog is an error with a fix, not a new empty file
    try:
        con.execute("ATTACH DATABASE ? AS p", (str(prices_db),))
        unique_ids = sorted(set(card_ids))
        rows = con.execute(
            f"SELECT c.id, c.tcgplayer_id, p.finish, p.market, p.low, p.high "
            f"FROM cards c JOIN p.prices p ON p.tcgplayer_id = c.tcgplayer_id WHERE c.id IN ({placeholders(len(unique_ids))})",
            unique_ids,
        )
        found: dict[str, CardPrice] = {}
        for card_id, tcgplayer_id, finish, market, low, high in rows:
            card = found.setdefault(card_id, CardPrice(tcgplayer_id, {}))
            card.finishes[finish] = FinishPrice(market, low, high)
        return found
    finally:
        con.close()


@dataclass(frozen=True)
class CollectionValue:
    total: float  # US dollars: copies x market price, for every priced copy
    priced_copies: int
    unpriced_copies: int  # no TCGplayer id, no price yet, or no recent sales


def collection_value(finishes: dict[str, dict[str, int]], prices: dict[str, CardPrice]) -> CollectionValue:
    """What copies are worth: {card_id: {finish: quantity}} (db.collection_finishes) priced
    with each copy's own finish."""
    total, priced, unpriced = 0.0, 0, 0
    for card_id, by_finish in finishes.items():
        card = prices.get(card_id)
        for finish, quantity in by_finish.items():
            each = card.for_finish(finish) if card is not None else None
            if each is None:
                unpriced += quantity
            else:
                total += each * quantity
                priced += quantity
    return CollectionValue(round(total, 2), priced, unpriced)


def finish_for(prices: dict[str, CardPrice], card_id: str | None, wanted: str) -> str:
    """CardPrice.finish_for for one card; a card without a price (or no card) keeps `wanted`."""
    card = prices.get(card_id) if card_id else None
    return card.finish_for(wanted) if card is not None else wanted
