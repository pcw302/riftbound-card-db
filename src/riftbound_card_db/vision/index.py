"""The search index: one CLIP vector per official card image.

Files in data/index/:
  embeddings.npy  (n, 512) float32 array, row i is the vector for entries[i]
  entries.json    [{"image": "<file in data/images>", "card_ids": [...], "landscape": false}, ...]
                  card_ids is a list because several cards can share an image
  manifest.json   model name, the catalog it was built from, and checksums

The index is tied to the exact catalog it was built from (catalog_sha256). If
the catalog is rebuilt from different data, load_index() refuses to use the old
index and tells the user to run `update`, instead of silently matching photos
against an outdated card list.
"""

import json
import sqlite3
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image

from riftbound_card_db.catalog.images import image_file_name
from riftbound_card_db.errors import PipelineError
from riftbound_card_db.files import JsonObject, read_json_object, sha256_of
from riftbound_card_db.paths import MODELS_DIR
from riftbound_card_db.vision.embed import MODEL_NAME, PRETRAINED, Embedder, ImageEmbedder

UPDATE_FIX = "Run `uv run riftbound-card-db update` to rebuild the index."
# The trained identification layer (see train_identifier.py). Used when the file exists.
HEAD_PATH = MODELS_DIR / "identify_head.npy"


def project(vectors: np.ndarray, head: np.ndarray) -> np.ndarray:
    """Apply the identification layer: multiply by W, then scale each row back to length 1."""
    projected: np.ndarray = vectors @ head.T
    lengths: np.ndarray = np.linalg.norm(projected, axis=1, keepdims=True)
    normalised: np.ndarray = projected / lengths
    return normalised


@dataclass
class Entry:
    image: str
    card_ids: list[str]
    landscape: bool  # battlefield cards are printed sideways


@dataclass
class Index:
    embeddings: np.ndarray  # (n, 512), unit-length rows: what photos are compared with
    entries: list[Entry]
    # With a trained identification layer: `embeddings` are the re-mapped vectors,
    # raw_embeddings the plain CLIP ones (training needs those), head the layer itself.
    raw_embeddings: np.ndarray | None = None
    head: np.ndarray | None = None

    def project(self, vectors: np.ndarray) -> np.ndarray:
        """Re-map photo vectors the same way as the official ones (unchanged without a layer)."""
        if self.head is None:
            return vectors
        return project(vectors, self.head)

    def plain_clip_embeddings(self) -> np.ndarray:
        return self.raw_embeddings if self.raw_embeddings is not None else self.embeddings

    def card_scores(self, vector: np.ndarray, card_ids: list[str]) -> dict[str, float]:
        """How similar `vector` is to the official picture of each of card_ids (missing cards are left out)."""
        scores = {}
        for row, entry in enumerate(self.entries):
            for card_id in entry.card_ids:
                if card_id in card_ids:
                    scores[card_id] = float(self.embeddings[row] @ vector)
        return scores

    def nearest(
        self, vectors: np.ndarray, k: int = 3, landscape: bool | None = None
    ) -> list[list[tuple[Entry, float]]]:
        """For each query vector, the k most similar entries with their cosine similarity (-1..1).

        landscape=True/False only considers landscape/portrait entries; None considers all.
        """
        # One matrix multiply compares every query with every card at once:
        # scores[i, j] = query i . entry j, and a dot product of unit vectors = cosine similarity.
        scores = vectors @ self.embeddings.T
        if landscape is not None:
            other_shape = np.array([e.landscape != landscape for e in self.entries])
            scores[:, other_shape] = -np.inf  # never chosen
        # argsort sorts ascending, so sort the negated scores to get the highest first,
        # then keep the first k columns: the k best entries for each query.
        top = np.argsort(-scores, axis=1)[:, :k]
        results = []
        for query_number, best_columns in enumerate(top):
            best = []
            for column in best_columns:
                score = float(scores[query_number, column])
                if score == -np.inf:
                    continue  # an entry of the wrong shape: there were fewer than k of the right shape
                best.append((self.entries[column], score))
            results.append(best)
        return results


def catalog_sha256(catalog_db: Path) -> str:
    """The raw-data hash recorded by catalog/build.py; identifies which catalog this is."""
    if not catalog_db.is_file():
        raise PipelineError(f"{catalog_db} does not exist.", "Run `uv run riftbound-card-db update` first.")
    con = sqlite3.connect(catalog_db)
    try:
        row: tuple[str] | None = con.execute("SELECT raw_sha256 FROM build_info").fetchone()
    except sqlite3.Error:
        row = None  # no build_info table: not a catalog built by this program
    finally:
        con.close()
    if row is None:
        raise PipelineError(f"{catalog_db} has no build record, so it can't be trusted.", UPDATE_FIX)
    return row[0]


def catalog_entries(catalog_db: Path) -> list[Entry]:
    """One entry per distinct image, sorted by file name so the index order is reproducible."""
    con = sqlite3.connect(catalog_db)
    try:
        rows = con.execute("SELECT id, image_url, orientation FROM cards ORDER BY id").fetchall()
    finally:
        con.close()
    by_image: dict[str, list[str]] = defaultdict(list)
    landscape: dict[str, bool] = {}
    for card_id, url, orientation in rows:
        image = image_file_name(url)
        by_image[image].append(card_id)
        landscape[image] = orientation == "landscape"
    # Sorted by image file name.
    return [Entry(image, card_ids, landscape[image]) for image, card_ids in sorted(by_image.items())]


def previous_vectors(index_dir: Path) -> dict[str, np.ndarray]:
    """Vectors from an existing index made with the same model, keyed by image file.

    Card images never change under the same file name (the name is a content
    hash), so these can be reused and only new cards need to be embedded.
    """
    try:
        manifest: JsonObject = json.loads((index_dir / "manifest.json").read_text(encoding="utf-8"))
        if (manifest["model"], manifest["pretrained"]) != (MODEL_NAME, PRETRAINED):
            return {}
        if sha256_of(index_dir / "embeddings.npy") != manifest["embeddings_sha256"]:
            return {}  # half-written by a crashed run: rows may not line up with entries.json
        embeddings = np.load(index_dir / "embeddings.npy")
        entries = json.loads((index_dir / "entries.json").read_text(encoding="utf-8"))
        if len(entries) != len(embeddings):
            return {}
    except (OSError, ValueError, KeyError):
        return {}  # no usable old index: everything gets embedded
    return {e["image"]: embeddings[i] for i, e in enumerate(entries)}


def build_index(
    catalog_db: Path,
    image_dir: Path,
    index_dir: Path,
    make_embedder: Callable[[], ImageEmbedder] = Embedder,
) -> int:
    """Build or update the index. Returns how many images were newly embedded.

    make_embedder is only called if there is something new to embed, so an
    up-to-date run doesn't spend ~10 s loading the model. Tests pass a fake.
    """
    entries = catalog_entries(catalog_db)
    if not entries:
        raise PipelineError("The card catalog is empty, so there is nothing to index.", UPDATE_FIX)
    missing = [entry.image for entry in entries if not (image_dir / entry.image).is_file()]
    if missing:
        raise PipelineError(
            f"{len(missing)} card image(s) are missing from {image_dir}, e.g. {missing[0]}.",
            "Run `uv run riftbound-card-db update` to download them.",
        )

    known = previous_vectors(index_dir)
    new = [entry for entry in entries if entry.image not in known]
    if new:
        embedder = make_embedder()
        images = []
        for entry in new:
            with Image.open(image_dir / entry.image) as image:
                images.append(image.convert("RGB"))
        for entry, vector in zip(new, embedder.embed(images)):
            known[entry.image] = vector
    embeddings = np.stack([known[entry.image] for entry in entries]).astype(np.float32)

    index_dir.mkdir(parents=True, exist_ok=True)
    np.save(index_dir / "embeddings.npy", embeddings)
    entries_json = []
    for entry in entries:
        entries_json.append({"image": entry.image, "card_ids": entry.card_ids, "landscape": entry.landscape})
    (index_dir / "entries.json").write_text(json.dumps(entries_json, indent=1), encoding="utf-8")
    manifest = {
        "model": MODEL_NAME,
        "pretrained": PRETRAINED,
        "catalog_sha256": catalog_sha256(catalog_db),
        "count": len(entries),
        "embeddings_sha256": sha256_of(index_dir / "embeddings.npy"),
    }
    # The manifest is written last: if anything above failed, the old manifest's
    # checksum no longer matches and load_index() rejects the half-written index.
    (index_dir / "manifest.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    return len(new)


def load_index(catalog_db: Path, index_dir: Path, head_path: Path = HEAD_PATH) -> Index:
    """Load the index, refusing one that is missing, damaged, or built for another catalog.
    `head_path` picks the identification layer, so a candidate can be scored without installing it."""
    if not (index_dir / "manifest.json").is_file():
        raise PipelineError(f"No search index found in {index_dir}.", UPDATE_FIX)
    manifest = read_json_object(
        index_dir / "manifest.json", ("model", "pretrained", "catalog_sha256", "count", "embeddings_sha256"), UPDATE_FIX
    )

    if manifest["catalog_sha256"] != catalog_sha256(catalog_db):
        raise PipelineError("The search index is out of date: it was built for a different card catalog.", UPDATE_FIX)
    if (manifest["model"], manifest["pretrained"]) != (MODEL_NAME, PRETRAINED):
        raise PipelineError(f"The search index was built with a different model ({manifest['model']}).", UPDATE_FIX)
    if not (index_dir / "embeddings.npy").is_file():
        raise PipelineError(f"The search index in {index_dir} has no embeddings.npy.", UPDATE_FIX)
    if sha256_of(index_dir / "embeddings.npy") != manifest["embeddings_sha256"]:
        raise PipelineError("The search index file is damaged (checksum mismatch).", UPDATE_FIX)

    embeddings = np.load(index_dir / "embeddings.npy")
    try:
        # Each JSON object's keys are Entry's field names, so ** passes them as arguments.
        entries = [Entry(**e) for e in json.loads((index_dir / "entries.json").read_text(encoding="utf-8"))]
    except (OSError, ValueError, TypeError) as e:  # missing file, bad JSON, or entries of the wrong shape
        raise PipelineError(f"The search index's entries.json is unreadable ({e}).", UPDATE_FIX) from e
    if embeddings.shape != (manifest["count"], 512) or len(entries) != manifest["count"]:
        raise PipelineError("The search index files don't agree on the number of cards.", UPDATE_FIX)
    head = load_head(head_path)
    if head is None:
        return Index(embeddings=embeddings, entries=entries)
    return Index(embeddings=project(embeddings, head), entries=entries, raw_embeddings=embeddings, head=head)


def load_head(path: Path) -> np.ndarray | None:
    """The trained identification layer, or None if there isn't one (then plain CLIP is used)."""
    if not path.is_file():
        return None
    head: np.ndarray = np.load(path)
    if head.shape != (512, 512):
        raise PipelineError(
            f"{path} is not a 512 x 512 identification layer.",
            "Get it again with `git pull`, or retrain it with `uv run riftbound-card-db train-identifier --install`.",
        )
    return head
