"""Rules for user names people choose themselves (Settings → Your name).

A name is shown to other players (sharing, trades) and typed on the command line
(`--user NAME`) and in addresses (`/u/NAME`), so it must be:
- 3 to 20 characters: letters, digits, `.`, `_` and `-`, starting with a letter or digit;
- not reserved (names that could pass for the site or an admin, and the `demo-` prefix,
  because `demo-users --remove` deletes every user whose name starts with it);
- not offensive: a basic word filter, below. It can't catch everything; admins can still
  rename a user by hand. A word inside a longer one can still be refused (the classic
  "Scunthorpe" problem); the person then picks another name.

Taken names are checked by db.rename_user, which needs the database.
"""

import re

from riftbound_card_db.errors import PipelineError

MIN_LENGTH, MAX_LENGTH = 3, 20
NAME_PATTERN = re.compile(rf"[A-Za-z0-9][A-Za-z0-9._-]{{{MIN_LENGTH - 1},{MAX_LENGTH - 1}}}")
RULES = f"Use {MIN_LENGTH}–{MAX_LENGTH} letters, digits, dots, dashes or underscores, starting with a letter or digit."
# Must match collection/demo.py's PREFIX (a test checks); written out to avoid a circular import.
DEMO_PREFIX = "demo-"
RESERVED = frozenset({
    "admin", "administrator", "mod", "moderator", "staff", "support", "help", "system", "root",
    "owner", "official", "riftdex", "riftbound", "me", "you", "null", "none", "undefined", "anonymous",
})

# The word filter. Two lists, because a short word can hide inside an innocent name
# ("ass" in "cassandra", "tit" in "titan"): those only count as a whole part of the name
# (between dots, dashes or underscores, or the whole name). The longer, unambiguous
# words count anywhere, so "xxfuckxx" is caught too.
BLOCKED_ANYWHERE = frozenset({
    "fuck", "shit", "cunt", "bitch", "nigger", "nigga", "faggot", "whore", "slut", "pussy",
    "penis", "vagina", "porn", "bastard", "retard", "wank", "twat", "jizz", "dildo", "nazi",
    "hitler", "kike", "tranny", "asshole", "blowjob", "cumshot", "rapist",
})
BLOCKED_WORDS = frozenset({
    "ass", "arse", "dick", "cock", "cum", "tit", "tits", "fag", "rape", "spic", "chink",
    "sex", "anal", "hoe", "homo", "piss", "boob", "boobs",
})
# Letters people swap in to dodge filters ("sh1t", "$hit").
LOOKALIKES = str.maketrans({"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "8": "b", "@": "a", "$": "s", "!": "i"})


def stretchable(word: str) -> re.Pattern[str]:
    """A pattern for `word` with any letter repeated more ("fuuuck"), so stretching a word
    doesn't hide it. A doubled letter must stay at least double, so the pattern for a word
    spelt with "gg" doesn't match a different word with one "g"."""
    runs = re.findall(r"((.)\2*)", word)  # "fuuck" -> [("f", "f"), ("uu", "u"), ...]
    return re.compile("".join(f"{re.escape(letter)}{{{len(run)},}}" for run, letter in runs))


ANYWHERE_PATTERNS = [stretchable(word) for word in sorted(BLOCKED_ANYWHERE)]
WORD_PATTERNS = [stretchable(word) for word in sorted(BLOCKED_WORDS)]


def is_offensive(name: str) -> bool:
    plain = name.lower().translate(LOOKALIKES)
    parts = [part for part in re.split(r"[._-]+", plain) if part]
    joined = "".join(parts)  # "f.u.c.k" -> "fuck"
    if any(pattern.search(joined) for pattern in ANYWHERE_PATTERNS):
        return True
    # Each part on its own ("big_ass"), and the whole name with separators dropped ("a.s.s").
    return any(pattern.fullmatch(part) for part in [*parts, joined] for pattern in WORD_PATTERNS)


def check_user_name(wanted: str) -> str:
    """The name with spaces around it removed, or a PipelineError saying what to change."""
    name = wanted.strip()
    if not NAME_PATTERN.fullmatch(name):
        raise PipelineError(f"{name!r} can't be a user name.", RULES)
    if name.lower() in RESERVED or name.lower().startswith(DEMO_PREFIX):
        raise PipelineError(f"The name {name!r} is reserved.", "Choose a different name.")
    if is_offensive(name):
        raise PipelineError("That name isn't allowed.", "Choose a different name.")
    return name
