"""Searches Deezer and iTunes for a track's cover, then Deezer for an artist photo."""

from __future__ import annotations

import json
import logging
import re
import threading
import time
import urllib.parse
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, replace
from typing import Any, Literal, cast

from tunebox.coverdetails import Details, day, shop_link
from tunebox.http import HttpError, HttpGet
from tunebox.logs import event
from tunebox.loosematch import loose_match, mashup, queries, same_artist
from tunebox.matching import (
    Candidate,
    another_version,
    base_title,
    best_match,
    compiled,
    lead_artist,
    pick,
    same_recording,
    search_names,
    titles_match,
)
from tunebox.tracks import Track, norm

log = logging.getLogger(__name__)

DEEZER = "https://api.deezer.com"
ITUNES = "https://itunes.apple.com/search"
DEEZER_INTERVAL = 0.2
# Apple allows roughly 20 searches a minute per client.
ITUNES_INTERVAL = 3.1
# Releases compared with an artist picture; an artist with more keeps the
# older ones unchecked.
RELEASES_CHECKED = 100
# Asked when looking for the entry that carries a known image.
DETAILS_ASKED = 25
# Asked of a catalogue per panel search; coversearch.OFFERS caps the total.
OFFERS_ASKED = 12
# An artist's most played songs compared for another title of one recording.
TOP_ASKED = 100
# Asked of Deezer's artist search; duplicate profiles share a name.
ARTISTS_ASKED = 25
# Other songs of an artist looked up to tell profiles of one name apart.
NAMESAKE_SONGS = 3
# One whole catalogue call (connect, answer and body), not one socket
# operation: a host that trickles its answer is cut off here.
CALL_DEADLINE_S = 10.0
# Deezer's error code for an id it has no data for.
_NO_DATA = 800
# Deezer serves artist pictures and release covers from one image store, so
# a picture that is a release cover carries that cover's id.
_NO_IMAGE = "d41d8cd98f00b204e9800998ecf8427e"
_IMAGE_ID = re.compile(r"/images/(?:artist|cover)/([0-9a-f]{32})/")


@dataclass(frozen=True)
class Found:
    url: str
    kind: Literal["album", "artist"]
    match: str


@dataclass(frozen=True)
class Offer:
    """A cover the panel offers: the full-size link a fix stores, a small
    one to show, and what the catalogue calls it."""

    link: str
    thumb: str
    artist: str
    album: str
    source: Literal["deezer", "itunes"]


@dataclass(frozen=True)
class ArtistOffer:
    link: str
    thumb: str
    name: str
    fans: int
    artist_id: str


class SearchError(Exception):
    """A catalogue could not be asked, so finding nothing is not a real miss."""


class Throttle:
    def __init__(
        self,
        interval: float,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._interval = interval
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        self._next = 0.0

    def wait(self, left: Callable[[], float] | None = None) -> bool:
        """left: the seconds a caller with a budget has left. When the call
        would start at or past that, returns False at once and keeps the
        caller's turn free; otherwise waits its turn and returns True."""
        with self._lock:
            delay = max(0.0, self._next - self._clock())
            if left is not None and delay >= left():
                return False
            if delay > 0:
                self._sleep(delay)
            self._next = self._clock() + self._interval
            return True


def _items(data: dict[str, Any], key: str) -> list[dict[str, Any]]:
    value: object = data.get(key)
    if not isinstance(value, list):
        return []
    return [cast("dict[str, Any]", i) for i in cast("list[object]", value) if isinstance(i, dict)]


def _image_id(link: str) -> str | None:
    found = _IMAGE_ID.search(link)
    return found.group(1) if found else None


def same_image(one: str, other: str) -> bool:
    found = _image_id(one)
    return found is not None and found == _image_id(other)


def _id(item: dict[str, Any], *path: str) -> str:
    value: object = item
    for key in path:
        if not isinstance(value, dict):
            return ""
        value = cast("dict[str, object]", value).get(key)
    return str(value) if isinstance(value, int) and not isinstance(value, bool) else ""


def _text(item: dict[str, Any], *path: str) -> str:
    value: object = item
    for key in path:
        if not isinstance(value, dict):
            return ""
        value = cast("dict[str, object]", value).get(key)
    return value if isinstance(value, str) else ""


class Catalogs:
    """find() and artist_photo() run on the one cover worker thread, the
    panel's searches on a request thread; the throttles are thread-safe, so
    both keep to one rate limit per catalogue."""

    def __init__(
        self,
        http_get: HttpGet,
        deezer_interval: float = DEEZER_INTERVAL,
        itunes_interval: float = ITUNES_INTERVAL,
        deezer: str = DEEZER,
        itunes: str = ITUNES,
        songs_by: Callable[[str], list[Track]] = lambda _artist: [],
    ) -> None:
        """songs_by gives the songs heard by an artist, newest first."""
        self._get = http_get
        self._songs_by = songs_by
        self._deezer_api = deezer
        self._itunes_api = itunes
        self._deezer = Throttle(deezer_interval)
        self._itunes = Throttle(itunes_interval)

    def find(self, track: Track) -> Found | None:
        failures: list[str] = []
        search = _DeezerSearch(self, failures)
        song, source = self._deezer_match(track, search), "deezer"
        if song is None or compiled(song):
            # iTunes often has the song's own release where Deezer has it
            # only on a compilation. Else the artist may have released the
            # same recording under another title; with neither, the
            # compilation's cover stays.
            other = self._itunes_match(track, failures)
            if song is None or (
                other is not None
                and not compiled(other)
                and not another_version(track.title, other.title)
            ):
                song, source = other, "itunes"
            else:
                song = self._own_recording(song, search) or song
        found = (
            _album(song, source)
            # Last, so a looser comparison never replaces a cover the strict
            # one finds in either catalogue.
            or _album(self._deezer_loose_match(track, search))
            or self._artist_photo(track.artists, track, None, search, {})
        )
        if found is None and not failures:
            return search.stand_in("")
        if found is None and failures:
            raise SearchError("; ".join(failures))
        return found

    def artist_photo(self, track: Track) -> Found | None:
        """The artists' photo alone, shown beside a song's own cover. The
        song's own Deezer entry names its artist, which a name search cannot
        tell apart from others of the same name (Deezer has several Rafaels,
        and "Rafa'EL" reads as "rafael" too); the name search is for an
        artist that entry does not name."""
        failures: list[str] = []
        # Each artist's release covers, asked once per search: a refused song
        # picture leads to the name search, which often finds the same artist.
        releases: dict[str, frozenset[str] | None] = {}
        search = _DeezerSearch(self, failures)
        song = self._deezer_match(track, search) or self._deezer_loose_match(track, search)
        # The photo is of the first-named artist where there is one, though
        # Deezer may list the song under its second. The names of one
        # credit ("Deadmau5 & Kaskade") are told apart only by the song's own
        # artists: a name search on a part would find its namesakes.
        first, *others = track.artists
        rest = [name for name in search_names(track.artists) if name != lead_artist(first)]
        found = (
            self._billed_photo([lead_artist(first)], track, song, search, releases)
            or self._artist_photo([first], track, song, search, releases)
            or self._billed_photo(rest, track, song, search, releases)
            or self._artist_photo(others, track, song, search, releases)
        )
        if found is None and not failures:
            # A release cover is better than no picture, but every named
            # artist's portrait goes first.
            return search.stand_in(song.image if song is not None else "")
        if found is None and failures:
            raise SearchError("; ".join(failures))
        return found

    def _billed_photo(
        self,
        names: Sequence[str],
        track: Track,
        song: Candidate | None,
        search: _DeezerSearch,
        releases: dict[str, frozenset[str] | None],
    ) -> Found | None:
        """The photo of the first of these names among the artists Deezer
        gives for the song, on any of its releases."""
        if song is None:
            return None
        for name in names:
            for artist in search.billed(song, track.title):
                picture = artist.artist_image
                if not same_artist(name, artist.artist) or not _real_picture(picture):
                    continue
                photo = Found(picture, "artist", f"deezer artist: {artist.artist}")
                if not same_image(picture, song.image) and self._not_a_release(
                    artist.artist_id, picture, search.failures, releases
                ):
                    return photo
                search.refused.append(photo)
        return None

    def deezer_contributors(self, song: Candidate, failures: list[str]) -> list[Candidate]:
        """Every artist of a song, each as an entry of that song."""
        if not song.song_id:
            return []
        url = f"{self._deezer_api}/track/{song.song_id}"
        data = self._json(url, self._deezer, failures, no_data_ok=True)
        return [
            replace(
                song,
                artist=_text(i, "name"),
                artist_image=_text(i, "picture_xl"),
                artist_id=_id(i, "id"),
            )
            for i in _items(data, "contributors")
        ]

    def deezer_offers(
        self, query: str, failures: list[str], left: Callable[[], float] | None = None
    ) -> list[Offer]:
        """Deezer's loose search, the form that also finds a song released
        under another title. No match rule: the owner judges."""
        url = f"{self._deezer_api}/search?" + urllib.parse.urlencode(
            {"q": query, "limit": OFFERS_ASKED}
        )
        return [
            Offer(
                _text(i, "album", "cover_xl"),
                _text(i, "album", "cover_medium") or _text(i, "album", "cover_xl"),
                _text(i, "artist", "name"),
                _text(i, "album", "title"),
                "deezer",
            )
            for i in _items(self._json(url, self._deezer, failures, left), "data")
            if _text(i, "album", "cover_xl")
        ]

    def itunes_offers(
        self, query: str, failures: list[str], left: Callable[[], float] | None = None
    ) -> list[Offer]:
        params = {"term": query, "media": "music", "entity": "song", "limit": OFFERS_ASKED}
        url = f"{self._itunes_api}?" + urllib.parse.urlencode(params)
        return [
            Offer(
                _text(i, "artworkUrl100").replace("100x100bb", "1000x1000bb"),
                _text(i, "artworkUrl100").replace("100x100bb", "300x300bb"),
                _text(i, "artistName"),
                _text(i, "collectionName"),
                "itunes",
            )
            for i in _items(self._json(url, self._itunes, failures, left), "results")
            if _text(i, "artworkUrl100")
        ]

    def deezer_album(
        self, album_id: str, failures: list[str], left: Callable[[], float] | None = None
    ) -> Offer | None:
        """album_id is digits only (coversearch.album_id). An id Deezer has
        no album for is an answer (None), not a failure."""
        url = f"{self._deezer_api}/album/{album_id}"
        data = self._json(url, self._deezer, failures, left, no_data_ok=True)
        link = _text(data, "cover_xl")
        if not link:
            return None
        thumb = _text(data, "cover_medium") or link
        return Offer(link, thumb, _text(data, "artist", "name"), _text(data, "title"), "deezer")

    def deezer_artists(
        self, name: str, failures: list[str], left: Callable[[], float] | None = None
    ) -> list[ArtistOffer]:
        """Profiles with a real picture, most fans first."""
        url = f"{self._deezer_api}/search/artist?" + urllib.parse.urlencode(
            {"q": name, "limit": ARTISTS_ASKED}
        )
        found = [
            ArtistOffer(
                _text(i, "picture_xl"),
                _text(i, "picture_medium") or _text(i, "picture_xl"),
                _text(i, "name"),
                _fans(i),
                _id(i, "id"),
            )
            for i in _items(self._json(url, self._deezer, failures, left), "data")
            if _real_picture(_text(i, "picture_xl"))
        ]
        return sorted(found, key=lambda offer: offer.fans, reverse=True)

    def release_covers(
        self, artist_id: str, failures: list[str], left: Callable[[], float] | None = None
    ) -> frozenset[str] | None:
        """The image ids of an artist's release covers; None when they
        cannot be had."""
        query = urllib.parse.urlencode({"limit": RELEASES_CHECKED})
        url = f"{self._deezer_api}/artist/{artist_id}/albums?{query}"
        data = self._json(url, self._deezer, failures, left)
        if not data:
            return None
        return frozenset(
            found
            for i in _items(data, "data")
            if (found := _image_id(_text(i, "cover_xl"))) is not None
        )

    def deezer_album_details(
        self, image: str, query: str, failures: list[str], left: Callable[[], float] | None = None
    ) -> Details | None:
        """The album with this cover among a search's answers."""
        params = urllib.parse.urlencode({"q": query, "limit": DETAILS_ASKED})
        url = f"{self._deezer_api}/search?{params}"
        for item in _items(self._json(url, self._deezer, failures, left), "data"):
            number = _id(item, "album", "id")
            if not number or not same_image(_text(item, "album", "cover_xl"), image):
                continue
            album = self._json(
                f"{self._deezer_api}/album/{number}", self._deezer, failures, left, no_data_ok=True
            )
            genres = album.get("genres")
            named = _items(cast("dict[str, Any]", genres), "data") if genres else []
            return Details(
                source="deezer",
                name=_text(album, "title") or _text(item, "album", "title"),
                artist=_text(album, "artist", "name") or _text(item, "artist", "name") or None,
                label=_text(album, "label") or None,
                released=day(_text(album, "release_date")),
                kind=_text(album, "record_type") or None,
                genre=_text(named[0], "name") or None if named else None,
                fans=None,
                link=f"https://www.deezer.com/album/{number}",
            )
        return None

    def itunes_album_details(
        self, image: str, query: str, failures: list[str], left: Callable[[], float] | None = None
    ) -> Details | None:
        params = {"term": query, "media": "music", "entity": "song", "limit": DETAILS_ASKED}
        url = f"{self._itunes_api}?" + urllib.parse.urlencode(params)
        for item in _items(self._json(url, self._itunes, failures, left), "results"):
            if _text(item, "artworkUrl100").replace("100x100bb", "1000x1000bb") == image:
                return Details(
                    source="itunes",
                    name=_text(item, "collectionName"),
                    artist=_text(item, "artistName") or None,
                    label=None,
                    released=day(_text(item, "releaseDate")),
                    kind=None,
                    genre=_text(item, "primaryGenreName") or None,
                    fans=None,
                    link=shop_link(_text(item, "collectionViewUrl")),
                )
        return None

    def artist_details(
        self, image: str, name: str, failures: list[str], left: Callable[[], float] | None = None
    ) -> Details | None:
        for offer in self.deezer_artists(name, failures, left):
            if offer.artist_id and same_image(offer.link, image):
                link = f"https://www.deezer.com/artist/{offer.artist_id}"
                return Details("deezer", offer.name, None, None, None, None, None, offer.fans, link)
        return None

    def _json(
        self,
        url: str,
        throttle: Throttle,
        failures: list[str],
        left: Callable[[], float] | None = None,
        no_data_ok: bool = False,
    ) -> dict[str, Any]:
        """left: the caller's budget (Throttle.wait); a call it would not
        start is recorded as a failure, so the catalogue counts as not
        answering. no_data_ok: Deezer's "no data" error is an empty answer."""
        where = url.split("?")[0]
        if not throttle.wait(left):
            failures.append(f"{where}: out of time")
            return {}
        try:
            data: object = json.loads(self._get(url))
        # RecursionError: deeply nested JSON fits well within MAX_BYTES.
        except (HttpError, ValueError, RecursionError) as error:
            failures.append(str(error))
            event(log, logging.WARNING, "search_failed", url=where, error=str(error))
            return {}
        if not isinstance(data, dict):
            failures.append(f"{where}: not a JSON object")
            event(log, logging.WARNING, "search_failed", url=where, error="not a JSON object")
            return {}
        result = cast("dict[str, Any]", data)
        if "error" in result:
            if no_data_ok and _error_code(result["error"]) == _NO_DATA:
                return {}
            # Deezer reports quota and query errors with status 200 and an error object.
            failures.append(f"{where}: {result['error']}")
            event(log, logging.WARNING, "search_failed", url=where, error=str(result["error"]))
            return {}
        return result

    def _deezer_match(self, track: Track, search: _DeezerSearch) -> Candidate | None:
        names = search_names(track.artists)
        first, base = track.artists[0], base_title(track.title)
        asked = [f'artist:"{first}" track:"{track.title}"']
        if base != track.title:
            asked.append(f'artist:"{first}" track:"{base}"')
        # A duet sent as one name ("AVICII & ALOE BLACC") is searched loosely
        # by its first-named artist first: on the full name Deezer ranks
        # songs by the second-named one, covers and tributes highest.
        lead = lead_artist(first)
        asked.extend(dict.fromkeys((f"{lead} {base}", f"{first} {base}")))
        for q in asked:
            if found := best_match(names, track.title, search.songs(q), search.owner):
                return found
        return None

    def _deezer_loose_match(self, track: Track, search: _DeezerSearch) -> Candidate | None:
        if mashup(track.title):
            return None
        for q in queries(track.artists, track.title):
            if found := loose_match(track.artists, track.title, search.songs(q), search.owner):
                return found
        return None

    def deezer_songs(self, query: str, failures: list[str]) -> list[Candidate]:
        url = f"{self._deezer_api}/search?" + urllib.parse.urlencode({"q": query, "limit": 10})
        return self._deezer_entries(url, failures)

    def _own_recording(self, song: Candidate, search: _DeezerSearch) -> Candidate | None:
        """The recording on a release of its own, among the artist's most
        played songs."""
        if not song.artist_id:
            return None
        url = f"{self._deezer_api}/artist/{song.artist_id}/top?limit={TOP_ASKED}"
        same = [
            other
            for other in self._deezer_entries(url, search.failures)
            if other.image and same_recording(song, other)
        ]
        found = pick(same, lambda other: (compiled(other),), search.owner)
        return found if found is not None and not compiled(found) else None

    def _deezer_entries(self, url: str, failures: list[str]) -> list[Candidate]:
        return [
            Candidate(
                _text(i, "artist", "name"),
                _text(i, "title"),
                _text(i, "album", "cover_xl"),
                _text(i, "album", "title"),
                _text(i, "artist", "picture_xl"),
                _id(i, "artist", "id"),
                album_id=_id(i, "album", "id"),
                song_id=_id(i, "id"),
                seconds=_seconds(i),
            )
            for i in _items(self._json(url, self._deezer, failures), "data")
        ]

    def _itunes_match(self, track: Track, failures: list[str]) -> Candidate | None:
        """The song's own release from the first search that has one, else
        the first compilation with the song."""
        names = search_names(track.artists)
        first, base = track.artists[0], base_title(track.title)
        # The first-named artist first, as on Deezer; the full name stays as
        # the fallback for a band whose name holds "&" ("YEARS & YEARS").
        terms = [
            f"{name} {title}"
            for name in dict.fromkeys((lead_artist(first), first))
            for title in dict.fromkeys((track.title, base))
        ]
        compilation: Candidate | None = None
        for term in terms:
            params = {"term": term, "media": "music", "entity": "song", "limit": 10}
            url = f"{self._itunes_api}?" + urllib.parse.urlencode(params)
            data = self._json(url, self._itunes, failures)
            candidates = [
                Candidate(
                    _text(i, "artistName"),
                    _text(i, "trackName"),
                    _text(i, "artworkUrl100").replace("100x100bb", "1000x1000bb"),
                    _text(i, "collectionName"),
                    album_artist=_text(i, "collectionArtistName"),
                )
                for i in _items(data, "results")
            ]
            found = best_match(names, track.title, candidates)
            if found is not None and not compiled(found):
                return found
            compilation = compilation or found
        return compilation

    def _artist_photo(
        self,
        names: Sequence[str],
        track: Track,
        song: Candidate | None,
        search: _DeezerSearch,
        releases: dict[str, frozenset[str] | None],
    ) -> Found | None:
        """The photo of the first of these names with a profile of its own.
        song is the track's Deezer entry, where there is one."""
        failures = search.failures
        for name in names:
            if not norm(name):
                continue  # nothing to compare: any name in another script would "match"
            url = f"{self._deezer_api}/search/artist?" + urllib.parse.urlencode(
                {"q": name, "limit": ARTISTS_ASKED}
            )
            named = [
                item
                for item in _items(self._json(url, self._deezer, failures), "data")
                if _unspaced(_text(item, "name")) == _unspaced(name)
            ]
            # Profiles of one name are mostly different artists, so one that a
            # song of this artist names is the only right one, even when it
            # has no photo.
            own = self._profiles_of(name, track, song, search)
            if not own and len(named) > 1:
                own = self._profiles_by_other_songs(name, track, failures)
            # Where no song tells, the profile with the most fans: a small one
            # often has an album cover for its picture and may be listed
            # first. Those named as written come before those only spaced or
            # punctuated otherwise ("BLONDISH" for "Blond:ish").
            profiles = [
                item
                for item in named
                if _real_picture(_text(item, "picture_xl")) and (not own or _id(item, "id") in own)
            ]
            best = max(
                profiles,
                key=lambda item: (norm(_text(item, "name")) == norm(name), _fans(item)),
                default=None,
            )
            if best is None:
                continue
            picture = _text(best, "picture_xl")
            photo = Found(picture, "artist", f"deezer artist: {_text(best, 'name')}")
            if self._not_a_release(_id(best, "id"), picture, failures, releases):
                return photo
            search.refused.append(photo)
        return None

    @staticmethod
    def _profiles_of(
        name: str, track: Track, song: Candidate | None, search: _DeezerSearch
    ) -> set[str]:
        """The ids of the artists of this name that the song names."""
        if song is None:
            return set()
        billed = search.billed(song, track.title)
        return {a.artist_id for a in billed if a.artist_id and same_artist(name, a.artist)}

    def _profiles_by_other_songs(self, name: str, track: Track, failures: list[str]) -> set[str]:
        """The same from the first of the artist's other songs heard here
        that Deezer has."""
        others = [other for other in self._songs_by(name) if other.key != track.key]
        for other in others[:NAMESAKE_SONGS]:
            search = _DeezerSearch(self, failures)
            song = self._deezer_match(other, search)
            if own := self._profiles_of(name, other, song, search):
                return own
        return set()

    def _not_a_release(
        self,
        artist_id: str,
        picture: str,
        failures: list[str],
        releases: dict[str, frozenset[str] | None],
    ) -> bool:
        """False for an artist without a photo whose picture is one of their
        release covers (Kotiēr's is the cover of "Ēyēs"), and when the
        releases cannot be had: the failure is recorded, so the search is
        tried again rather than settled."""
        picture_id = _image_id(picture)
        if not artist_id or picture_id is None:
            return True
        if artist_id not in releases:
            releases[artist_id] = self.release_covers(artist_id, failures)
        covers = releases[artist_id]
        return covers is not None and picture_id not in covers


class _DeezerSearch:
    """One song's search: no query and no album is asked twice in it."""

    def __init__(self, catalogs: Catalogs, failures: list[str]) -> None:
        self._catalogs = catalogs
        self.failures = failures
        # Artist pictures that are release covers, first-named artist first.
        self.refused: list[Found] = []
        self._songs: dict[str, list[Candidate]] = {}
        self._owners: dict[str, str] = {}
        self._contributors: list[Candidate] | None = None

    def songs(self, query: str) -> list[Candidate]:
        if query not in self._songs:
            self._songs[query] = self._catalogs.deezer_songs(query, self.failures)
        return self._songs[query]

    def billed(self, song: Candidate, title: str) -> Iterator[Candidate]:
        """The song's entries by artist: its own, its contributors (a call
        of their own, so only when the first does not do), then the other
        releases among the answers so far."""
        yield song
        if self._contributors is None:
            self._contributors = self._catalogs.deezer_contributors(song, self.failures)
        yield from self._contributors
        for songs in self._songs.values():
            yield from (other for other in songs if titles_match(title, other.title))

    def stand_in(self, cover: str) -> Found | None:
        """The release cover to show for want of a photo, where possible one
        that is not the song's own cover: the player leaves that one out."""
        others = [photo for photo in self.refused if not same_image(photo.url, cover)]
        return next(iter(others or self.refused), None)

    def owner(self, candidate: Candidate) -> str:
        """Whose album it is ("" when unknown): Deezer's search does not say."""
        if not candidate.album_id:
            return ""
        if candidate.album_id not in self._owners:
            # An unanswered lookup leaves the owner unknown; the song's own
            # search did not fail.
            album = self._catalogs.deezer_album(candidate.album_id, [])
            self._owners[candidate.album_id] = album.artist if album is not None else ""
        return self._owners[candidate.album_id]


def _album(song: Candidate | None, source: str = "deezer") -> Found | None:
    if song is None:
        return None
    return Found(song.image, "album", f"{source}: {song.artist} - {song.title}")


def _error_code(error: object) -> int | None:
    if not isinstance(error, dict):
        return None
    code = cast("dict[str, object]", error).get("code")
    return code if isinstance(code, int) and not isinstance(code, bool) else None


def is_release_cover(picture: str, covers: frozenset[str]) -> bool:
    found = _image_id(picture)
    return found is not None and found in covers


def _unspaced(name: str) -> str:
    return norm(name).replace(" ", "")


def _real_picture(picture: str) -> bool:
    # Deezer's grey outline for an artist without a photo comes with an
    # empty image id, or with the md5 of an empty string as its id.
    return bool(picture) and "/artist//" not in picture and f"/{_NO_IMAGE}/" not in picture


def _seconds(item: dict[str, Any]) -> int:
    value = item.get("duration")
    return value if isinstance(value, int) else 0


def _fans(item: dict[str, Any]) -> int:
    fans = item.get("nb_fan")
    return fans if isinstance(fans, int) and not isinstance(fans, bool) else 0
