"""Pydantic models for one card and one set, as returned by the Riftcodex API.

Only the fields we use are declared; extra fields are ignored. Values that
come from a fixed list (rarity, type, ...) are checked against the lists below,
which match the API's /index endpoints as of 2026-10. A new set can add new
values; validation then fails and says which list to extend.
"""

from pydantic import BaseModel, ConfigDict, field_validator

ALLOWED_RARITIES = {"Common", "Uncommon", "Rare", "Epic", "Showcase", "Promo"}
ALLOWED_TYPES = {"Unit", "Spell", "Gear", "Legend", "Battlefield", "Rune"}
ALLOWED_SUPERTYPES = {"Basic", "Champion", "Signature", "Token"}
ALLOWED_DOMAINS = {"Body", "Calm", "Chaos", "Colorless", "Fury", "Mind", "Order"}
ALLOWED_ORIENTATIONS = {"portrait", "landscape"}


def check_allowed(value: str, allowed: set[str], list_name: str) -> str:
    if value not in allowed:
        raise ValueError(
            f"unknown value {value!r}. If a new set added it, add it to {list_name} in catalog/models.py"
        )
    return value


class _Model(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)


class Attributes(_Model):
    energy: int | None
    might: int | None
    power: int | None

    @field_validator("energy", "might", "power")
    @classmethod
    def not_negative(cls, v: int | None) -> int | None:
        if v is not None and v < 0:
            raise ValueError("stats can't be negative")
        return v


class Classification(_Model):
    type: str
    supertype: str | None
    rarity: str
    domain: list[str]

    @field_validator("type")
    @classmethod
    def known_type(cls, v: str) -> str:
        return check_allowed(v, ALLOWED_TYPES, "ALLOWED_TYPES")

    @field_validator("supertype")
    @classmethod
    def known_supertype(cls, v: str | None) -> str | None:
        return None if v is None else check_allowed(v, ALLOWED_SUPERTYPES, "ALLOWED_SUPERTYPES")

    @field_validator("rarity")
    @classmethod
    def known_rarity(cls, v: str) -> str:
        return check_allowed(v, ALLOWED_RARITIES, "ALLOWED_RARITIES")

    @field_validator("domain")
    @classmethod
    def known_domains(cls, v: list[str]) -> list[str]:
        if not v:
            raise ValueError("every card has at least one domain")
        for d in v:
            check_allowed(d, ALLOWED_DOMAINS, "ALLOWED_DOMAINS")
        return v


class Text(_Model):
    plain: str
    flavour: str | None


class CardSet(_Model):
    set_id: str
    label: str


class Media(_Model):
    image_url: str
    artist: str

    @field_validator("image_url")
    @classmethod
    def https_url(cls, v: str) -> str:
        if not v.startswith("https://"):
            raise ValueError("image_url must be an https:// URL")
        return v


class Metadata(_Model):
    alternate_art: bool
    overnumbered: bool
    signature: bool
    updated_on: str | None


class Card(_Model):
    id: str
    name: str
    riftbound_id: str
    tcgplayer_id: str | None
    collector_number: int
    attributes: Attributes
    classification: Classification
    text: Text
    set: CardSet
    media: Media
    tags: list[str]
    orientation: str
    metadata: Metadata

    @field_validator("id", "name", "riftbound_id")
    @classmethod
    def not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("must not be blank")
        return v

    @field_validator("orientation")
    @classmethod
    def known_orientation(cls, v: str) -> str:
        return check_allowed(v, ALLOWED_ORIENTATIONS, "ALLOWED_ORIENTATIONS")


class Set(_Model):
    set_id: str
    name: str
    card_count: int
    published_on: str
