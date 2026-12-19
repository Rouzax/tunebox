"""Decides whether a catalogue entry is the track that is playing."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace

from tunebox.tracks import Track, norm

_BRACKETS = re.compile(r"\s*[\(\[][^)\]]*[\)\]]")
# A title that is a prefix of the other must cover at least this share of it.
# This keeps "It's Not Right (But It's Ok)" against "It's Not Right But It's
# Okay" (exactly half) and rejects "Running" against "Running Up That Hill".
MIN_PREFIX_SHARE = 0.5
_AMPERSAND = re.compile(r"\s+&\s+")
_VERSION_LABELS = re.compile(r"[\(\[]([^)\]]*)[\)\]]")
# Signs that a catalogue entry is a DJ mix, a compilation or a radio show
# rather than the song's own release: its cover then shows the mix, not the
# song. Read from norm() text of the album and the version labels.
_COMPILED = re.compile(
    r"\bmixed\b|\bvol(?:ume)?\b\.?\s*\d|\bradio\s+\d+|\bepisode\b|\bpresents\b"
    r"|\bcompilation\b|\bclassics\b|\bhits\b|\bbest of\b"
    r"|\b(?:festival|miami|ibiza|summer|winter)\b.*\b(?:19|20)\d\d\b",
    re.IGNORECASE,
)
# Albums one search may look up to learn whose they are; each is a catalogue
# call, and the ranking rarely needs more than the first two.
OWNER_CHECKS = 3
# Releases of one recording differ by the silence around it.
SAME_LENGTH_S = 2


@dataclass(frozen=True)
class Candidate:
    artist: str
    title: str
    image: str
    album: str = ""
    # The artist's own picture, where the catalogue gives one with the song.
    artist_image: str = ""
    artist_id: str = ""
    # Whose album this is, where the catalogue says (iTunes names it only on
    # a compilation, Deezer only when the album is looked up).
    album_artist: str = ""
    album_id: str = ""
    song_id: str = ""
    # Playing time; 0 where the catalogue does not say.
    seconds: int = 0


def base_title(title: str) -> str:
    return _BRACKETS.sub("", title).strip()


def titles_match(wanted: str, found: str) -> bool:
    want, got = norm(base_title(wanted)), norm(base_title(found))
    if not want or not got:
        return False
    if want == got:
        return True
    shorter, longer = sorted((want, got), key=len)
    return longer.startswith(shorter + " ") and len(shorter) / len(longer) >= MIN_PREFIX_SHARE


def _contains_words(outer: str, inner: str) -> bool:
    return f" {inner} " in f" {outer} "


def artists_match(artists: Sequence[str], found: str) -> bool:
    got = norm(found)
    if not got:
        return False
    for artist in artists:
        want = norm(artist)
        if want and (_contains_words(got, want) or _contains_words(want, got)):
            return True
    return False


def search_names(artists: Sequence[str]) -> tuple[str, ...]:
    """The artists as given, then the parts of names joined by " & ". Some
    stations send a duet as one name ("AVICII & ALOE BLACC"), which the
    catalogues do not know as an artist; "&" also occurs inside single
    names ("Lilly Wood & The Prick"), so the parts are added, never put in
    place of the name."""
    names = list(artists)
    for artist in artists:
        names.extend(part for part in _AMPERSAND.split(artist) if part.strip())
    return tuple(dict.fromkeys(name.strip() for name in names if name.strip()))


def lead_artist(name: str) -> str:
    """The first-named artist of a name joined by " & ", else the name."""
    return _AMPERSAND.split(name, maxsplit=1)[0].strip() or name


def compiled(candidate: Candidate) -> bool:
    """Whether the album belongs to someone other than the song's artist
    (a DJ's mix, "Various Artists"), or its title or a version label
    ("(Mixed by ...)") looks like a mix, compilation or show. The song's own
    name is left out of the album: "Mixed Emotions" on its single "Mixed
    Emotions" is no mix."""
    if candidate.album_artist and not artists_match(
        search_names([candidate.artist]), candidate.album_artist
    ):
        return True
    song = norm(base_title(candidate.title))
    album = f" {norm(candidate.album)} "
    if song:
        album = album.replace(f" {song} ", " ", 1)
    labels = " ".join(norm(label) for label in _VERSION_LABELS.findall(candidate.title))
    return bool(_COMPILED.search(f"{album} {labels}"))


def named_after(candidate: Candidate) -> bool:
    """Whether the album's title starts with the song's: its single or EP
    ("La Noche 2017 Remixes"), whose owner needs no lookup."""
    song, album = norm(base_title(candidate.title)), norm(candidate.album)
    return bool(song) and f"{album} ".startswith(f"{song} ")


def best_match(
    artists: Sequence[str],
    title: str,
    candidates: Sequence[Candidate],
    owner: Callable[[Candidate], str] | None = None,
) -> Candidate | None:
    """The first acceptable candidate, preferring the song's own release over
    a DJ mix, compilation or radio show (whose cover shows that, not the
    song), and then the exact version: the remix that is playing rather than
    the original, or the original rather than a remix. A song released only
    on a compilation still gets that cover.

    A mix's title does not always say so ("In Search Of Sunrise 4 - Latin
    America"), so owner, where given, names the artist of a leading
    candidate's album ("" when unknown); an album of someone else's then
    ranks as a compilation and the next candidate is weighed."""
    exact = norm(title)
    acceptable = [
        c
        for c in candidates
        if c.image and titles_match(title, c.title) and artists_match(artists, c.artist)
    ]
    return pick(acceptable, lambda c: (compiled(c), norm(c.title) != exact), owner)


def pick(
    acceptable: list[Candidate],
    rank: Callable[[Candidate], tuple[int, ...]],
    owner: Callable[[Candidate], str] | None,
) -> Candidate | None:
    """The lowest-ranked of candidates that are all the song. An album owner
    names as someone else's ranks again, now as a compilation. Takes over
    the list."""
    checks = 0
    while acceptable:
        # min() keeps the first of equals: within a rank the catalogue's own
        # order decides.
        top = min(acceptable, key=rank)
        if (
            owner is None
            or checks == OWNER_CHECKS
            or top.album_artist
            or compiled(top)
            or named_after(top)
        ):
            return top
        checks += 1
        album_artist = owner(top)
        if not album_artist:
            return top
        acceptable[acceptable.index(top)] = replace(top, album_artist=album_artist)
    return None


def another_version(wanted: str, found: str) -> bool:
    """Whether found names a version ("(Sped Up)", "(2026 Remake)") where
    the station names none, so plays the song itself."""
    if _VERSION_LABELS.search(wanted):
        return False
    return any(not norm(label).startswith("feat") for label in _VERSION_LABELS.findall(found))


def same_recording(song: Candidate, other: Candidate) -> bool:
    """Whether two entries of one catalogue are the same recording, though
    released under another title: by the same artist, equally long, and with
    at least half of all the words in their titles in common ("Sexy Chick
    (feat. Akon)" is the radio title of "Sexy Bitch (feat. Akon)")."""
    if not song.artist_id or song.artist_id != other.artist_id:
        return False
    if not song.seconds or not other.seconds:
        return False
    if abs(song.seconds - other.seconds) > SAME_LENGTH_S:
        return False
    words, others = (set(norm(c.title).split()) - {"feat"} for c in (song, other))
    return 2 * len(words & others) >= len(words | others) > 0


def searchable(track: Track) -> bool:
    """Matching compares norm() forms; a name or title with nothing left after
    norm() (another script, punctuation only) can never be matched confidently."""
    return (
        track.kind == "track"
        and bool(norm(" ".join(track.artists)))
        and bool(norm(base_title(track.title)))
    )
