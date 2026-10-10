"""Turn card images into embedding vectors with a pretrained CLIP model.

CLIP was trained on hundreds of millions of image/caption pairs and maps an
image to a 512-number vector. Images that look alike get vectors that point in
a similar direction, so we can identify a photographed card by finding the
official image whose vector is closest. No training is needed.

The model is downloaded once (~580 MB) into ~/.cache/huggingface on first use.
After that it is loaded straight from that saved copy (see weights_source), so
no request goes to the Hugging Face website and no account or token is needed.
"""

from typing import Protocol

import numpy as np
from PIL import Image

MODEL_NAME = "ViT-B-32"
PRETRAINED = "laion2b_s34b_b79k"  # open_clip's best-scoring weights for this model size
BATCH_SIZE = 32

# Where open_clip downloads PRETRAINED from on the Hugging Face website (its "hub").
WEIGHTS_REPO = "laion/CLIP-ViT-B-32-laion2B-s34B-b79K"
WEIGHTS_FILE = "open_clip_model.safetensors"


def weights_source() -> str:
    """What to give open_clip as `pretrained`: the saved file if it's already downloaded.

    Given the name PRETRAINED, open_clip asks the Hugging Face website every time
    whether there is a newer copy, which prints an "unauthenticated requests"
    warning and needs the internet. Given the path of the saved file, it just
    loads it. (Both give exactly the same model: checked when this was added.)
    """
    from huggingface_hub import try_to_load_from_cache

    saved = try_to_load_from_cache(WEIGHTS_REPO, WEIGHTS_FILE)
    if isinstance(saved, str):  # a path: it's downloaded already
        return saved
    return PRETRAINED  # first time on this computer: let open_clip download it


def pad_to_square(image: Image.Image) -> Image.Image:
    """Center the card on a black square.

    CLIP's standard preprocessing crops the middle square out of an image, which
    would cut the name and rules text off a portrait card. Padding first keeps
    the whole card in view.
    """
    image = image.convert("RGB")
    side = max(image.size)
    square = Image.new("RGB", (side, side), (0, 0, 0))
    square.paste(image, ((side - image.width) // 2, (side - image.height) // 2))
    return square


class ImageEmbedder(Protocol):
    """Anything with this embed() method can be used to build the index.

    The real one is Embedder below; tests use a small fake so they don't need
    to download or run the CLIP model.
    """

    def embed(self, images: list[Image.Image]) -> np.ndarray: ...


class Embedder:
    """Loads the model once; call embed() as many times as needed."""

    def __init__(self) -> None:
        # PyTorch and open_clip take seconds to import, so they are imported here, when a
        # model is actually needed, instead of at the top: commands that never embed an
        # image (e.g. `collection`) then start instantly.
        import open_clip

        self.model, _, self.preprocess = open_clip.create_model_and_transforms(MODEL_NAME, pretrained=weights_source())
        self.model.eval()  # inference mode: turns off training-only behaviour like dropout

    def embed(self, images: list[Image.Image]) -> np.ndarray:
        """Return an (n, 512) float32 array of unit-length vectors, one row per image."""
        import torch  # already loaded by __init__ (open_clip uses it), so this is instant

        vectors = []
        for start in range(0, len(images), BATCH_SIZE):
            batch_images = images[start:start + BATCH_SIZE]
            # CLIP's own preprocessing: resize to 224x224 and turn into a normalised tensor.
            tensors = [self.preprocess(pad_to_square(image)) for image in batch_images]
            batch = torch.stack(tensors)  # one (batch size, 3, 224, 224) tensor
            with torch.no_grad():  # no gradients needed when we aren't training: faster, less memory
                features = self.model.encode_image(batch)
            # Unit length means a dot product between two vectors is their cosine similarity.
            # keepdim keeps the shape (n, 1), so each row is divided by its own length.
            features = features / features.norm(dim=-1, keepdim=True)
            vectors.append(features.numpy().astype(np.float32))
        if not vectors:
            return np.zeros((0, 512), dtype=np.float32)  # no images: an empty (0, 512) array
        return np.concatenate(vectors)
