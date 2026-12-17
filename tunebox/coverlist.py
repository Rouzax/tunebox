"""The Covers page's list: every heard song with two places, its own cover
and its artists' photo, each saying what is there or why nothing is. Pure:
the cover store and the fetch failures come in as functions."""

from __future__ import annotations

import functools
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Literal

from tunebox.coverfix import FETCH_LOST, Fix, is_artist_photo, is_photo_key
from tunebox.loosematch import mashup
from tunebox.matching import searchable
from tunebox.store import CoverDecision, HeardSong
from tunebox.tracks import Rules, is_no_cover, norm

View = Literal["cover", "photo", "all", "fixed"]
VIEWS: tuple[View, ...] = ("cover", "photo", "all", "fixed")
PAGE = 100
# A place still empty after this long is missing; a younger one is most
# likely waiting its turn in the cover queue.
LOOKING_GRACE_MS = 86_400_000

# shown: the automatic image. none: searched, nothing found. looking: no
# answer or no file yet. unasked: a photo is looked up only while its song
# plays. mashup, not_song and no_artist: nothing to find. The others are a
# fix's: in place, being fetched, not fetched (reason), upload gone.
State = Literal[
    "shown",
    "none",
    "looking",
    "unasked",
    "mashup",
    "not_song",
    "no_artist",
    "fix",
    "fetching",
    "failed",
    "lost",
]
ImageName = Callable[[str], str | None]
Failure = Callable[[str, str], str | None]


@dataclass(frozen=True)
class Place:
    """link is the image the place shows and image its cover-store file
    name, both set only once that file is there. While a fix is fetched or
    has failed they are the automatic image, as in the player. match says
    what that image was found as and at when (seconds), from its decision
    or its fix."""

    state: State
    image: str | None = None
    link: str | None = None
    fix: Fix | None = None
    reason: str | None = None
    match: str | None = None
    at: float | None = None


@dataclass(frozen=True)
class Row:
    """cover is None on the row of a photo fix, which belongs to every song
    of its artists; photo and photo_key are None on the row of a cover fix
    whose song was not heard. first_at and last_at are None when nothing
    heard in the window has the row's key."""

    key: str
    artist: str
    title: str
    photo_key: str | None
    channels: tuple[str, ...]
    first_at: int | None
    last_at: int | None
    sort_at: int
    cover: Place | None
    photo: Place | None


@dataclass(frozen=True)
class Totals:
    """Over the heard songs. The missing ones are those of the two views."""

    songs: int
    cover: int
    photo: int
    cover_missing: int
    photo_missing: int
    fixed: int


@dataclass(frozen=True)
class Listing:
    rows: list[Row]
    next: tuple[int, str] | None
    totals: Totals


def no_song_test(rules: Mapping[str, Rules]) -> Callable[[HeardSong], bool]:
    """Says whether the rules of a station that played it call an entry no
    song of its own. The list goes back 30 days, so it also holds markers
    from before their station's rule knew them."""

    def test(song: HeardSong) -> bool:
        return any(
            _is_no_song(rules[channel], song) for channel in song.channels if channel in rules
        )

    return test


def _is_no_song(rules: Rules, song: HeardSong) -> bool:
    if not song.artist and rules.station_id is not None and rules.station_id.match(song.title):
        return True
    return is_no_cover(rules, song.artist, song.title)


def song_list(
    songs: Sequence[HeardSong],
    fixes: Mapping[str, Fix],
    image: ImageName,
    failure: Failure,
    no_song: Callable[[HeardSong], bool],
    now_ms: int,
    view: View,
    query: str,
    after: tuple[int, str] | None,
    limit: int = PAGE,
) -> Listing:
    """The panel's page: filter, search, newest first, keyset paging on
    (sort_at, key). image names the cover-store file of a link (a stat, no
    access-time touch); failure the reason the fetch of a fix value (key,
    value) failed."""
    # Many songs share one artists' photo.
    stored = functools.cache(image)
    heard = [_song_row(song, fixes, stored, failure, no_song) for song in songs]
    no_cover = [r for r in heard if _missing(r.cover, r, now_ms)]
    no_photo = [r for r in heard if _missing(r.photo, r, now_ms)]
    totals = Totals(
        songs=len(heard),
        cover=sum(1 for r in heard if _has_image(r.cover)),
        photo=sum(1 for r in heard if _has_image(r.photo)),
        cover_missing=len(no_cover),
        photo_missing=len(no_photo),
        fixed=sum(1 for r in heard if _fixed(r.cover) or _fixed(r.photo)),
    )
    if view == "fixed":
        rows = _fixed_rows(heard, songs, fixes, stored, failure)
    else:
        rows = {"cover": no_cover, "photo": no_photo, "all": heard}[view]
    wanted, raw = norm(query), query.strip().casefold()
    rows = sorted(
        (r for r in rows if _matches(r, wanted, raw)),
        key=lambda r: (r.sort_at, r.key),
        reverse=True,
    )
    if after is not None:
        rows = [r for r in rows if (r.sort_at, r.key) < after]
    page = rows[:limit]
    more = len(rows) > limit
    return Listing(page, (page[-1].sort_at, page[-1].key) if more else None, totals)


def nothing_by_channel(
    songs: Sequence[HeardSong],
    fixes: Mapping[str, Fix],
    image: ImageName,
    failure: Failure,
    no_song: Callable[[HeardSong], bool],
) -> dict[str, int]:
    """The songs with neither image, per station that played them; a song
    still looked up or fetched is not counted."""
    stored = functools.cache(image)
    counts: dict[str, int] = {}
    for song in songs:
        row = _song_row(song, fixes, stored, failure, no_song)
        if _settled_empty(row.cover) and _settled_empty(row.photo):
            for channel in row.channels:
                counts[channel] = counts.get(channel, 0) + 1
    return counts


def _has_image(place: Place | None) -> bool:
    return place is not None and place.image is not None


def _fixed(place: Place | None) -> bool:
    return place is not None and place.fix is not None


def _settled_empty(place: Place | None) -> bool:
    return (
        place is not None
        and place.image is None
        and place.state in ("none", "mashup", "no_artist", "fix")
    )


def _missing(place: Place | None, row: Row, now_ms: int) -> bool:
    if place is None or place.image is not None:
        return False
    if place.state in ("none", "failed", "lost"):
        return True
    return (
        place.state in ("looking", "unasked")
        and row.first_at is not None
        and row.first_at < now_ms - LOOKING_GRACE_MS
    )


def _song_row(
    song: HeardSong,
    fixes: Mapping[str, Fix],
    image: ImageName,
    failure: Failure,
    no_song: Callable[[HeardSong], bool],
) -> Row:
    return Row(
        song.key,
        song.artist,
        song.title,
        song.photo_key,
        song.channels,
        song.first_at,
        song.last_at,
        song.last_at,
        _cover_place(song, fixes.get(song.key), image, failure, no_song),
        _photo_place(song, fixes.get(song.photo_key), image, failure),
    )


def _cover_place(
    song: HeardSong,
    fix: Fix | None,
    image: ImageName,
    failure: Failure,
    no_song: Callable[[HeardSong], bool],
) -> Place:
    found = song.cover
    own = found if found is not None and not is_artist_photo(found) else None
    kept = _automatic(own, image)
    if fix is not None:
        return _fix_place(fix, kept, image, failure)
    if kept is not None:
        return kept
    if no_song(song):
        return Place("not_song")
    if mashup(song.title):
        return Place("mashup")
    if not searchable(song.track()):
        return Place("none")
    waiting = found is None or found.outcome == "error" or (own is not None and own.url is not None)
    return Place("looking" if waiting else "none")


def _photo_place(song: HeardSong, fix: Fix | None, image: ImageName, failure: Failure) -> Place:
    """The photo of the song's own answer (a song search without a cover
    ends at the photo), else the one looked up for its artists."""
    own = song.cover if song.cover is not None and is_artist_photo(song.cover) else None
    found = [d for d in (own, song.photo) if d is not None and d.url is not None]
    kept = next((place for d in found if (place := _automatic(d, image))), None)
    if fix is not None:
        return _fix_place(fix, kept, image, failure)
    if kept is not None:
        return kept
    if not song.artists:
        return Place("no_artist")
    if not searchable(song.track()):
        return Place("none")
    return Place("looking" if found else _photo_state(song.cover, song.photo))


def _photo_state(cover: CoverDecision | None, photo: CoverDecision | None) -> State:
    """The state of a photo no decision names."""
    if photo is not None:
        return "looking" if photo.outcome == "error" else "none"
    if cover is None:
        return "looking"
    if cover.url is not None:
        return "unasked"
    return "looking" if cover.outcome == "error" else "none"


def _automatic(found: CoverDecision | None, image: ImageName) -> Place | None:
    if found is None or found.url is None or (file := image(found.url)) is None:
        return None
    return Place("shown", file, found.url, match=found.match, at=found.decided_at)


def _fix_place(fix: Fix, kept: Place | None, image: ImageName, failure: Failure) -> Place:
    """A "no photo" fix has nothing to fetch."""
    if fix.value is None:
        return Place("fix", fix=fix)
    file = image(fix.value)
    if file is not None:
        return Place("fix", file, fix.value, fix, None, fix.label, fix.set_at)
    reason = failure(fix.key, fix.value)
    state: State = "lost" if reason == FETCH_LOST else "failed" if reason else "fetching"
    return replace(kept or Place(state), state=state, fix=fix, reason=reason)


def _fixed_rows(
    heard: list[Row],
    songs: Sequence[HeardSong],
    fixes: Mapping[str, Fix],
    image: ImageName,
    failure: Failure,
) -> list[Row]:
    """Every fix, ordered by the later of its last play and when it was
    set. A cover fix no heard song has (not heard in the window, or a song
    key a title-rule change replaced) still has a row, from its stored text."""
    by_key = {row.key: row for row in heard}
    last_by_photo: dict[str, int] = {}
    channels_by_photo: dict[str, set[str]] = {}
    for song in songs:
        last_by_photo[song.photo_key] = max(last_by_photo.get(song.photo_key, 0), song.last_at)
        channels_by_photo.setdefault(song.photo_key, set()).update(song.channels)
    rows: list[Row] = []
    for fix in fixes.values():
        set_ms = round(fix.set_at * 1000)
        photo = is_photo_key(fix.key)
        row = None if photo else by_key.get(fix.key)
        if row is not None:
            rows.append(replace(row, sort_at=max(row.last_at or 0, set_ms)))
            continue
        last = last_by_photo.get(fix.key) if photo else None
        place = _fix_place(fix, None, image, failure)
        rows.append(
            Row(
                fix.key,
                fix.artist,
                fix.title,
                fix.key if photo else None,
                tuple(sorted(channels_by_photo.get(fix.key, ()))) if photo else (),
                None,
                last,
                max(last or 0, set_ms),
                None if photo else place,
                place if photo else None,
            )
        )
    return rows


def _matches(row: Row, wanted: str, raw: str) -> bool:
    """Case-insensitive substring on the normalized text (wanted is the
    query after norm()); a query with nothing left after norm() (another
    script) compares the text as typed (raw, casefolded)."""
    if wanted:
        return wanted in norm(row.artist) or wanted in norm(row.title)
    return not raw or raw in row.artist.casefold() or raw in row.title.casefold()
