"""A second, looser comparison for songs the rules in matching.py find
nothing for: stations misspell names, write "And" for "&" or leave the
brackets off a "feat.". Pure."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence

from tunebox.matching import Candidate, compiled, pick
from tunebox.tracks import norm

# norm() drops letters that have no accent to remove, so "Trentemøller"
# would read as "trentemller".
_LETTERS = str.maketrans(
    {"ø": "o", "Ø": "O", "æ": "ae", "Æ": "AE", "ß": "ss", "ł": "l", "Ł": "L", "đ": "d", "Đ": "D"}
)
_XMAS = re.compile(r"\bx-?mas\b", re.IGNORECASE)
# Words the catalogues and the stations add and leave out freely.
_FILLERS = frozenset({"and", "n", "the"})
# A cut-off title can end inside a bracket.
_BRACKETS = re.compile(r"[\(\[]([^)\]]*)(?:[\)\]]|$)")
_GUEST = re.compile(r"\s+(?:feat|ft|featuring)\b\.?.*$", re.IGNORECASE)
_JOINED = re.compile(r"\s+(?:&|\+|x|vs\.?|ft\.?|feat\.?|featuring|b2b)\s+", re.IGNORECASE)
_MASHED = re.compile(r"\s+(?:vs\.?|x)\s+", re.IGNORECASE)
_DIGITS = re.compile(r"\d+")
# The share of the longer title a title found inside it must cover.
MIN_INSIDE_SHARE = 0.75
# A bracketed name shorter than this is more often a label than the song's
# other name ("(Edit)").
MIN_BRACKETED = 6
# Each query is a catalogue call; songs with more names are mostly mashups.
MAX_QUERIES = 4


def mashup(title: str) -> bool:
    """Whether the title names several songs played as one ("Blame Vs
    Calling"); no single cover is theirs."""
    parts = _MASHED.split(_BRACKETS.sub(" ", title))
    return sum(1 for part in parts if norm(part)) > 1


def queries(artists: Sequence[str], title: str) -> list[str]:
    """Deezer's loose search, per artist; a name joined from several is
    asked by its parts, as the whole was asked by the strict search."""
    song = _core(title)
    names = [part.strip() for artist in artists for part in _JOINED.split(artist) if part.strip()]
    return [f"{name} {song}" for name in dict.fromkeys(names)][:MAX_QUERIES]


def loose_match(
    artists: Sequence[str],
    title: str,
    candidates: Sequence[Candidate],
    owner: Callable[[Candidate], str] | None = None,
) -> Candidate | None:
    """The best candidate that is the song but for spelling. Ranked as in
    best_match, with an equal title before a near one. A misspelt artist
    needs an equal title: two near misses together are often another song."""
    ranks: dict[tuple[str, str], int] = {}
    acceptable: list[Candidate] = []
    for candidate in candidates:
        rank = _title_rank(title, candidate.title)
        if not candidate.image or rank is None:
            continue
        if not _artist_named(artists, candidate.artist) and (
            rank > 0 or not _first_artist_misspelt(artists, candidate.artist)
        ):
            continue
        ranks[candidate.artist, candidate.title] = rank
        acceptable.append(candidate)
    exact = _joined(title)

    def whose(candidate: Candidate) -> str:
        album_artist = owner(candidate) if owner is not None else ""
        # The remix is on the remixer's own album as well; theirs is no
        # compilation.
        return candidate.artist if _artist_named(artists, album_artist) else album_artist

    return pick(
        acceptable,
        lambda c: (compiled(c), ranks[c.artist, c.title], _joined(c.title) != exact),
        whose,
    )


def same_artist(name: str, found: str) -> bool:
    """Whether a song found by loose_match is listed under this artist, not
    under another of its artists. Also by its fuller name: "Hall And Oates"
    is "Daryl Hall & John Oates"."""
    want, rest = _words(name), iter(_words(found))
    return (
        _artist_named([name], found)
        or _first_artist_misspelt([name], found)
        or (len(want) > 1 and all(word in rest for word in want))
    )


def _words(text: str) -> list[str]:
    text = _XMAS.sub("christmas", text.translate(_LETTERS)).replace("-", " ")
    words = norm(text).split()
    return [word for word in words if word not in _FILLERS] or words


def _joined(text: str) -> str:
    """Without spaces: "In To You" is "Into You", "REM" is "R.E.M."."""
    return "".join(_words(text))


def _core(title: str) -> str:
    """The title without its brackets and an unbracketed guest."""
    bare = _BRACKETS.sub(" ", title)
    return " ".join(_GUEST.sub("", bare if norm(bare) else title).split())


def _title_rank(wanted: str, found: str) -> int | None:
    """0 for the same title, 1 for one inside the other or given as its
    other name in brackets, 2 for a typo, None for another title."""
    want, got = _core(wanted), _core(found)
    want_joined, got_joined = _joined(want), _joined(got)
    if not want_joined or not got_joined:
        return None
    if want_joined == got_joined:
        return 0
    if len(want_joined) >= MIN_BRACKETED and any(
        _joined(name) == want_joined for name in _BRACKETS.findall(found)
    ):
        return 1
    if _inside(" ".join(_words(want)), " ".join(_words(got))):
        return 1
    return 2 if _typo(want_joined, got_joined) else None


def _inside(one: str, other: str) -> bool:
    shorter, longer = sorted((one, other), key=len)
    return f" {shorter} " in f" {longer} " and len(shorter) / len(longer) >= MIN_INSIDE_SHARE


def _artist_named(artists: Sequence[str], found: str) -> bool:
    got, got_joined = " ".join(_words(found)), _joined(found)
    if not got:
        return False
    for artist in artists:
        for name in (artist, *_JOINED.split(artist)):
            want = " ".join(_words(name))
            if want and (
                _joined(name) == got_joined
                or f" {want} " in f" {got} "
                or f" {got} " in f" {want} "
            ):
                return True
    return False


def _first_artist_misspelt(artists: Sequence[str], found: str) -> bool:
    """Only the first-named artist: the more names are tried, the likelier
    one of them is near a stranger's."""
    return bool(artists) and _typo(_joined(_JOINED.split(artists[0])[0]), _joined(found))


def _typo(one: str, other: str) -> bool:
    """One slip from 6 letters, two from 10. Digits must agree: "Part 2"
    is not a misspelt "Part 3"."""
    shortest = min(len(one), len(other))
    allowed = 2 if shortest >= 10 else 1 if shortest >= 6 else 0
    return (
        allowed > 0
        and abs(len(one) - len(other)) <= allowed
        and _DIGITS.findall(one) == _DIGITS.findall(other)
        and _slips(one, other) <= allowed
    )


def _slips(one: str, other: str) -> int:
    """Edit distance where two swapped neighbours count as one slip."""
    before: list[int] = []
    row = list(range(len(other) + 1))
    for i, a in enumerate(one, 1):
        current = [i]
        for j, b in enumerate(other, 1):
            cost = min(row[j] + 1, current[-1] + 1, row[j - 1] + (a != b))
            if i > 1 and j > 1 and a == other[j - 2] and one[i - 2] == b:
                cost = min(cost, before[j - 2] + 1)
            current.append(cost)
        before, row = row, current
    return row[-1]
