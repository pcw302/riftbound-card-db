"""Match text to catalog cards: a printed collector code, a card name, or a TCGplayer id.

OCR (vision/read_text.py) reads text off a photo and asks this module which cards it
means; bulk add (docs/bulk-add-plan.md) will ask the same questions about typed lists.
Nothing here needs the OCR models, so matching works (and is tested) on its own.

Every lookup returns a *list* of card ids, because none of these is unique in the
catalog: a code can be both a normal and a promo printing, two printings share a name,
and one TCGplayer product can be two catalog cards.
"""

import difflib
import re
import sqlite3
from pathlib import Path

MIN_NAME_SIMILARITY = 0.8  # how close OCR text must be to a catalog name (1.0 = identical)
MIN_NAME_LENGTH = 4  # shorter text (e.g. "A") matches too many things to be useful
# Short OCR fragments match names by accident ("hunr" is 0.8 similar to "Hunter"), so
# text with fewer letters than this must match a name exactly.
EXACT_MATCH_BELOW_LENGTH = 6
# Code prefixes of promotional printings (organized play, prizes, judges). When a typed
# name could be several printings, the ordinary set's printing is the better guess.
PROMO_PREFIXES = ("opp", "pr", "jdg")

# "UNL·125/219", "SFD D-130/221", "OGN • 007a/298": a set code, a number (maybe with a
# letter or * for special printings), a slash, and the set's total.
CODE_PATTERN = re.compile(r"([A-Z]{2,4})[^A-Z0-9]*(?:[A-Z][^A-Z0-9]*)?(\d{1,3}[A-Z*]?)\s*/\s*(\d{1,3})")


def normalise(text: str) -> str:
    """Lowercase letters only: "Ava Achjever!" -> "avaachjever". OCR often drops or adds spaces."""
    return "".join(character for character in text.lower() if character.isalpha())


def name_keys(name: str) -> list[str]:
    """The ways a catalog name can appear printed on the card.

    "Anivia - Primal" prints "Anivia" big (and "Primal" small), "Ahri, Inquisitive"
    prints "Ahri", "Treasure Hunter (Metal)" prints "Treasure Hunter".
    """
    without_printing = name.split(" (")[0]
    keys = [without_printing]
    for separator in (" - ", ", "):
        if separator in without_printing:
            keys.append(without_printing.split(separator)[0])  # the champion's name
            keys.append(without_printing.split(separator)[1])  # the subtitle
    return [normalise(key) for key in keys if len(normalise(key)) >= MIN_NAME_LENGTH]


def printed_name(name: str) -> str:
    """A catalog name without its printing tag: "Jinx - Loose Cannon (Metal)" -> "Jinx - Loose Cannon"."""
    return name.split(" (")[0]


def catalog_number(number: str) -> str:
    """A collector number as the catalog writes it: "7a" -> "007a", "T03" -> "t03"."""
    number = number.lower()
    digits = number.rstrip("abcdefghijklmnopqrstuvwxyz*")
    if not digits.isdigit():
        return number  # not a plain number ("t03", "sp3"): the catalog has it as printed
    return digits.zfill(3) + number[len(digits):]


class CardMatcher:
    """The catalog's codes, names and TCGplayer ids, loaded once into dictionaries."""

    def __init__(self, catalog_db: Path) -> None:
        con = sqlite3.connect(catalog_db)
        try:
            rows = con.execute(
                "SELECT c.id, c.riftbound_id, c.name, c.tcgplayer_id, s.published_on"
                " FROM cards c JOIN sets s USING (set_id)"
            ).fetchall()
        finally:
            con.close()
        self.ids_by_code: dict[str, list[str]] = {}
        self.ids_by_set_number: dict[tuple[str, str], list[str]] = {}
        self.ids_by_name_key: dict[str, list[str]] = {}
        self.ids_by_full_name: dict[str, list[str]] = {}
        self.ids_by_tcgplayer_id: dict[str, list[str]] = {}
        self.ids_by_printed_name: dict[str, list[str]] = {}
        for card_id, riftbound_id, name, tcgplayer_id, _ in self.best_guess_first(rows):
            self.ids_by_code.setdefault(riftbound_id, []).append(card_id)
            # riftbound_id is "set-number-total" ("ogn-202-298"); a typed code has no total.
            set_code, number = riftbound_id.split("-")[:2]
            self.ids_by_set_number.setdefault((set_code, number), []).append(card_id)
            for key in name_keys(name):
                self.ids_by_name_key.setdefault(key, []).append(card_id)
            self.ids_by_full_name.setdefault(normalise(name), []).append(card_id)
            self.ids_by_printed_name.setdefault(normalise(printed_name(name)), []).append(card_id)
            if tcgplayer_id:
                self.ids_by_tcgplayer_id.setdefault(str(tcgplayer_id), []).append(card_id)

    @staticmethod
    def best_guess_first(rows: list[tuple[str, str, str, str | None, str]]) -> list[tuple[str, str, str, str | None, str]]:
        """Catalog rows in the order to guess between printings that share a name.

        Someone typing "Jinx - Loose Cannon" most likely owns the plain printing (no
        "(Metal)" or "(Signature)" tag), from an ordinary set rather than a promo, and
        the newest one (runes are reprinted in every set). Every dictionary is filled in
        this order, so each list of ids comes out best guess first.
        """
        newest_first = sorted(rows, key=lambda row: row[4], reverse=True)
        # sorted() is stable, so within each (tagged, promo) group the newest stays first.
        return sorted(newest_first, key=lambda row: (" (" in row[2], row[1].split("-")[0] in PROMO_PREFIXES))

    def cards_for_code(self, text: str) -> list[str]:
        """Card ids for a printed code found in `text`; promo printings first if a "P" marker follows."""
        upper = text.upper()
        for match in CODE_PATTERN.finditer(upper):
            set_code, number, total = match.groups()
            number = catalog_number(number)
            normal = self.ids_by_code.get(f"{set_code.lower()}-{number}-{total}", [])
            promo = self.ids_by_code.get(f"opp-{number}-{total}", []) + self.ids_by_code.get(f"pr-{number}-{total}", [])
            if not normal and not promo:
                continue  # not a real code (probably a misread): try the next match
            after_code = upper[match.end():]
            is_promo = re.match(r"[^A-Z0-9]*P\b", after_code) is not None  # "... 101/166 · P · EN"
            return promo + normal if is_promo else normal + promo
        return []

    def cards_for_set_number(self, set_code: str, number: str) -> list[str]:
        """Card ids for a typed code without the set's total: ("OGN", "202") or ("ogn", "7a")."""
        return self.ids_by_set_number.get((set_code.lower(), catalog_number(number)), [])

    def cards_for_name_fragment(self, lines: list[str]) -> tuple[list[str], str, float]:
        """The best name match among OCR'd lines: (card ids, the line, similarity 0..1).

        Forgiving on purpose: OCR misreads letters and often only reads the champion's
        name ("Anivia") or the subtitle, so every key from name_keys() is compared.
        """
        best_ids: list[str] = []
        best_line = ""
        best_similarity = 0.0
        for line in lines:
            text = normalise(line)
            if len(text) < MIN_NAME_LENGTH:
                continue
            for key, card_ids in self.ids_by_name_key.items():
                if len(text) < EXACT_MATCH_BELOW_LENGTH and text != key:
                    continue  # a short fragment only counts if it is exactly a name
                similarity = difflib.SequenceMatcher(None, text, key).ratio()
                if similarity > best_similarity:
                    best_ids, best_line, best_similarity = card_ids, line, similarity
        if best_similarity < MIN_NAME_SIMILARITY:
            return [], "", best_similarity
        return best_ids, best_line, best_similarity

    def cards_for_full_name(self, text: str) -> list[str]:
        """Card ids whose whole name is `text`, ignoring case, spaces and punctuation.

        A dictionary lookup, so it's instant: try it before close_full_names()."""
        return self.ids_by_full_name.get(normalise(text), [])

    def close_full_names(self, text: str, count: int = 3) -> list[str]:
        """Card ids for the `count` whole names closest to `text` (a typo), closest first.

        Only for names cards_for_full_name() didn't find: comparing against every name
        takes milliseconds. get_close_matches skips clearly different names quickly."""
        close = difflib.get_close_matches(normalise(text), self.ids_by_full_name, n=count, cutoff=MIN_NAME_SIMILARITY)
        return [card_id for key in close for card_id in self.ids_by_full_name[key]]

    def cards_for_printed_name(self, text: str) -> list[str]:
        """Card ids of every printing whose name, without its "(Metal)"-style tag, is `text`.

        Best guess first (see best_guess_first). Like cards_for_full_name, case, spaces
        and punctuation are ignored."""
        return self.ids_by_printed_name.get(normalise(text), [])

    def close_printed_names(self, text: str, cutoff: float = MIN_NAME_SIMILARITY) -> list[str]:
        """Card ids of every printing of the name closest to `text` (a typo), best guess first."""
        close = difflib.get_close_matches(normalise(text), self.ids_by_printed_name, n=1, cutoff=cutoff)
        return self.ids_by_printed_name[close[0]] if close else []

    def cards_for_tcgplayer_id(self, tcgplayer_id: str | int) -> list[str]:
        """Card ids sold as this TCGplayer product (sometimes two, e.g. 678054)."""
        return self.ids_by_tcgplayer_id.get(str(tcgplayer_id), [])
