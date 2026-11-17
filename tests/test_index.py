"""Image download and search index tests. They use fake HTTP and a fake embedder,
so they run without the network and without loading the real CLIP model."""

import io
import sqlite3
from pathlib import Path

import httpx
import numpy as np
import pytest
from PIL import Image

from conftest import make_card, write_raw
from riftbound_card_db.catalog.build import build_db
from riftbound_card_db.catalog.checks import Catalog, validate_raw
from riftbound_card_db.catalog.images import download_images, image_file_name
from riftbound_card_db.errors import PipelineError
from riftbound_card_db.vision.embed import pad_to_square
from riftbound_card_db.vision.index import Entry, Index, build_index, catalog_sha256, load_index


def png_bytes(color: tuple[int, int, int]) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (744, 1039), color).save(buffer, "PNG")
    return buffer.getvalue()


class FakeEmbedder:
    """Maps an image to a unit vector based on its average colour."""

    def embed(self, images: list[Image.Image]) -> np.ndarray:
        vectors = np.zeros((len(images), 512), dtype=np.float32)
        for i, image in enumerate(images):
            vectors[i, :3] = np.asarray(image).reshape(-1, 3).mean(axis=0) + 1
        # Make every row unit length, like CLIP's output.
        return vectors / np.linalg.norm(vectors, axis=1, keepdims=True)


@pytest.fixture
def catalog_db(tmp_path: Path) -> Path:
    cards = [make_card(1), make_card(2), make_card(3)]
    # Card 3 reuses card 2's image with an extra query string, as happens in the real data.
    cards[2]["media"]["image_url"] = "https://example.com/c2.png?accountingTag=RB"
    raw = write_raw(tmp_path / "raw", cards)
    db = tmp_path / "catalog.db"
    build_db(validate_raw(raw), db)
    return db


def fake_cdn(request: httpx.Request) -> httpx.Response:
    colors = {"/c1.png": (200, 0, 0), "/c2.png": (0, 0, 200)}
    return httpx.Response(200, content=png_bytes(colors[request.url.path]))


def test_image_file_name_drops_query_string() -> None:
    assert image_file_name("https://x.io/a/abc-744x1039.png?accountingTag=RB") == "abc-744x1039.jpg"


def test_download_shrinks_images_and_skips_existing(catalog_db: Path, tmp_path: Path) -> None:
    image_dir = tmp_path / "images"
    assert download_images(catalog_db, image_dir, httpx.Client(transport=httpx.MockTransport(fake_cdn))) == 2
    with Image.open(image_dir / "c1.jpg") as image:
        assert image.size == (372, 520)
    # Second run: everything already exists, so nothing is requested.
    assert download_images(catalog_db, image_dir, httpx.Client(transport=httpx.MockTransport(fake_cdn))) == 0


def test_corrupt_image_is_reported(catalog_db: Path, tmp_path: Path) -> None:
    def broken(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"not an image")

    with pytest.raises(PipelineError) as exc:
        download_images(catalog_db, tmp_path / "images", httpx.Client(transport=httpx.MockTransport(broken)))
    assert "2 of 2 card images" in str(exc.value)
    assert "not a valid image" in str(exc.value)
    assert list((tmp_path / "images").iterdir()) == []  # nothing half-written


@pytest.fixture
def images(catalog_db: Path, tmp_path: Path) -> Path:
    image_dir = tmp_path / "images"
    download_images(catalog_db, image_dir, httpx.Client(transport=httpx.MockTransport(fake_cdn)))
    return image_dir


def test_index_groups_cards_sharing_an_image(catalog_db: Path, images: Path, tmp_path: Path) -> None:
    build_index(catalog_db, images, tmp_path / "index", FakeEmbedder)
    index = load_index(catalog_db, tmp_path / "index")
    assert [(e.image, e.card_ids) for e in index.entries] == [("c1.jpg", ["c1"]), ("c2.jpg", ["c2", "c3"])]


def test_nearest_finds_matching_image(catalog_db: Path, images: Path, tmp_path: Path) -> None:
    build_index(catalog_db, images, tmp_path / "index", FakeEmbedder)
    index = load_index(catalog_db, tmp_path / "index")
    query = FakeEmbedder().embed([Image.new("RGB", (10, 10), (190, 10, 10))])  # reddish, like c1
    results = index.nearest(query, k=2)
    best_entry, score = results[0][0]  # first (only) query, best match
    assert best_entry.image == "c1.jpg"
    assert score > 0.99


def test_rebuild_reuses_existing_vectors(catalog_db: Path, images: Path, tmp_path: Path) -> None:
    build_index(catalog_db, images, tmp_path / "index", FakeEmbedder)

    def must_not_load() -> FakeEmbedder:
        raise AssertionError("model loaded although nothing was new")

    assert build_index(catalog_db, images, tmp_path / "index", must_not_load) == 0


def test_missing_image_is_reported(catalog_db: Path, images: Path, tmp_path: Path) -> None:
    (images / "c2.jpg").unlink()
    with pytest.raises(PipelineError, match="1 card image"):
        build_index(catalog_db, images, tmp_path / "index", FakeEmbedder)


def test_index_for_another_catalog_is_refused(catalog_db: Path, images: Path, tmp_path: Path) -> None:
    build_index(catalog_db, images, tmp_path / "index", FakeEmbedder)
    other = write_raw(tmp_path / "raw2", [make_card(1), make_card(2), make_card(4)])
    build_db(validate_raw(other), catalog_db)  # catalog rebuilt from different data
    with pytest.raises(PipelineError, match="out of date"):
        load_index(catalog_db, tmp_path / "index")


def test_damaged_index_is_refused(catalog_db: Path, images: Path, tmp_path: Path) -> None:
    build_index(catalog_db, images, tmp_path / "index", FakeEmbedder)
    np.save(tmp_path / "index" / "embeddings.npy", np.zeros((2, 512), dtype=np.float32))
    with pytest.raises(PipelineError, match="damaged"):
        load_index(catalog_db, tmp_path / "index")


def test_missing_index_is_refused(catalog_db: Path, tmp_path: Path) -> None:
    with pytest.raises(PipelineError, match="No search index"):
        load_index(catalog_db, tmp_path / "index")


def test_incomplete_index_manifest_is_refused(catalog_db: Path, images: Path, tmp_path: Path) -> None:
    build_index(catalog_db, images, tmp_path / "index", FakeEmbedder)
    (tmp_path / "index" / "manifest.json").write_text('{"model": "ViT-B-32"}', encoding="utf-8")
    with pytest.raises(PipelineError, match="missing the key"):
        load_index(catalog_db, tmp_path / "index")


def test_missing_embeddings_file_is_refused(catalog_db: Path, images: Path, tmp_path: Path) -> None:
    build_index(catalog_db, images, tmp_path / "index", FakeEmbedder)
    (tmp_path / "index" / "embeddings.npy").unlink()
    with pytest.raises(PipelineError, match="no embeddings.npy"):
        load_index(catalog_db, tmp_path / "index")


def test_pad_to_square_keeps_whole_card() -> None:
    padded = pad_to_square(Image.new("RGB", (372, 520), (255, 255, 255)))
    assert padded.size == (520, 520)
    assert padded.getpixel((0, 0)) == (0, 0, 0)  # black padding at the side
    assert padded.getpixel((260, 0)) == (255, 255, 255)  # the card's top edge, not cut off


def test_empty_catalog_gives_clear_error(tmp_path: Path) -> None:
    db = tmp_path / "catalog.db"
    empty = Catalog(cards=[], sets=[], raw_dir=tmp_path, raw_sha256="none")  # can't pass validation, built directly
    build_db(empty, db)
    with pytest.raises(PipelineError, match="catalog is empty"):
        build_index(db, tmp_path / "images", tmp_path / "index", FakeEmbedder)



def test_catalog_without_build_record_is_refused(tmp_path: Path) -> None:
    not_a_catalog = tmp_path / "catalog.db"
    sqlite3.connect(not_a_catalog).close()  # an empty SQLite file
    with pytest.raises(PipelineError, match="no build record"):
        catalog_sha256(not_a_catalog)


def test_nearest_never_returns_impossible_matches() -> None:
    entries = [Entry("a.jpg", ["a"], landscape=False), Entry("b.jpg", ["b"], landscape=True)]
    index = Index(embeddings=np.eye(2, 512, dtype=np.float32), entries=entries)
    [results] = index.nearest(np.eye(1, 512, dtype=np.float32), k=3, landscape=True)
    assert [entry.image for entry, _ in results] == ["b.jpg"]  # only one landscape card exists



def test_clip_weights_come_from_the_saved_copy_when_present(monkeypatch: pytest.MonkeyPatch) -> None:
    import huggingface_hub

    from riftbound_card_db.vision import embed

    monkeypatch.setattr(huggingface_hub, "try_to_load_from_cache", lambda repo, filename: "/saved/weights.safetensors")
    assert embed.weights_source() == "/saved/weights.safetensors"  # no website check

    monkeypatch.setattr(huggingface_hub, "try_to_load_from_cache", lambda repo, filename: None)
    assert embed.weights_source() == embed.PRETRAINED  # not downloaded yet: open_clip downloads it


def test_load_index_uses_given_head(catalog_db: Path, images: Path, tmp_path: Path) -> None:
    build_index(catalog_db, images, tmp_path / "index", FakeEmbedder)
    identity = tmp_path / "identity.npy"
    swap = tmp_path / "swap.npy"
    np.save(identity, np.eye(512, dtype=np.float32))
    permuting = np.eye(512, dtype=np.float32)[np.roll(np.arange(512), 1)]  # moves coordinate 0 to 1
    np.save(swap, permuting)
    plain = load_index(catalog_db, tmp_path / "index", identity)
    moved = load_index(catalog_db, tmp_path / "index", swap)
    assert not np.allclose(plain.embeddings, moved.embeddings)
    assert plain.head is not None and moved.head is not None
