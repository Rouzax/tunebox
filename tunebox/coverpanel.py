"""The Covers page's actions on the cover pieces: the list, candidate
searches, saving a picked or uploaded fix, going back to automatic, and the
row images. admin.py parses the request and calls this."""

from __future__ import annotations

import dataclasses
import logging
import time
from collections.abc import Callable, Mapping
from pathlib import Path

from tunebox.blobs import BlobError, Blobs
from tunebox.coverdetails import from_json, to_json
from tunebox.coverfiles import MAX_COVER, CoverFiles, name_for, sniff_cover
from tunebox.coverfix import CoverFixes, Fix, is_photo_key
from tunebox.coverlist import Place, Row, View, no_song_test, nothing_by_channel, song_list
from tunebox.covers import CoverService
from tunebox.coversearch import CoverSearch, SearchKind
from tunebox.logs import event
from tunebox.store import HEARD_KEEP_MS, HeardUnreadable, Store
from tunebox.tracks import Rules

log = logging.getLogger(__name__)

IMAGE_PATH = "/admin/api/covers/image/"


class NotACover(Exception):
    """An upload that is not a jpg, png or webp image within MAX_COVER."""


class StaleCandidate(Exception):
    """A token that is forged, older than an hour, or no longer allowed."""


class CoverPanel:
    def __init__(
        self,
        fixes: CoverFixes,
        service: CoverService,
        store: Store,
        files: CoverFiles,
        blobs: Blobs,
        search: CoverSearch,
        clock: Callable[[], float] = time.time,
        rules: Callable[[], Mapping[str, Rules]] = dict,
    ) -> None:
        """rules gives the title rules of the live stations by id."""
        self._fixes = fixes
        self._service = service
        self._store = store
        self._files = files
        self._blobs = blobs
        self._search = search
        self._clock = clock
        self._rules = rules

    def listing(self, view: View, query: str, after: tuple[int, str] | None) -> dict[str, object]:
        """Never calls lookup or photo: the list neither touches access
        times nor fills the decision memory, and never asks a catalogue.
        available is False on the in-memory store, which keeps no heard
        songs; readable is False when the file could not be read just now,
        and the page then lists the fixes only."""
        now_ms = round(self._clock() * 1000)
        readable = True
        try:
            songs = self._store.heard_songs(now_ms - HEARD_KEEP_MS)
        except HeardUnreadable:
            songs, readable = [], False
        listing = song_list(
            songs or [],
            {fix.key: fix for fix in self._fixes.all()},
            self._file_name,
            self._service.fetch_failure,
            no_song_test(self._rules()),
            now_ms,
            view,
            query,
            after,
        )
        return {
            "available": songs is not None,
            "readable": readable,
            "totals": dataclasses.asdict(listing.totals),
            "rows": [_row(row) for row in listing.rows],
            # The key may hold colons itself; the reader splits at the first.
            "next": f"{listing.next[0]}:{listing.next[1]}" if listing.next else None,
        }

    def nothing_by_channel(self) -> dict[str, int] | None:
        """The songs with neither image per station; None when the song
        list is unreadable or kept in memory only."""
        now_ms = round(self._clock() * 1000)
        try:
            songs = self._store.heard_songs(now_ms - HEARD_KEEP_MS)
        except HeardUnreadable:
            return None
        if songs is None:
            return None
        return nothing_by_channel(
            songs,
            {fix.key: fix for fix in self._fixes.all()},
            self._file_name,
            self._service.fetch_failure,
            no_song_test(self._rules()),
        )

    def search(
        self, kind: SearchKind, key: str, artist: str, title: str, text: str
    ) -> dict[str, object]:
        """Raises what CoverSearch.search raises."""
        return dataclasses.asdict(self._search.search(kind, key, artist, title, text))

    def pick(self, token: str) -> Fix:
        """Saves the candidate a token names, for the key the token was
        issued for; a replayed token sets the same fix again."""
        pick = self._search.redeem(token)
        if pick is None:
            raise StaleCandidate
        fix = Fix(
            pick.key, pick.link, pick.label, pick.source, pick.artist, pick.title, self._clock()
        )
        self._set(fix)
        return fix

    def upload(self, key: str, artist: str, title: str, body: bytes) -> Fix:
        """A song's cover from the owner's file, without the metadata a
        camera or phone stores in it. Raises ValueError for a photo key (a
        photo is picked from Deezer only), NotACover, or what Blobs.save
        raises when the upload store is full or cannot be written."""
        if is_photo_key(key):
            raise ValueError("an upload is for a song key")
        kind = sniff_cover(body) if len(body) <= MAX_COVER else None
        if kind is None:
            raise NotACover
        # Blobs.save strips the metadata; the cover file is copied from the
        # stored blob, so it holds the stripped image too.
        try:
            ref, _kind = self._blobs.save(body)
        except BlobError:
            raise NotACover from None
        fix = Fix(key, ref, "Uploaded image", "upload", artist, title, self._clock())
        self._set(fix)
        return fix

    def clear(self, key: str) -> bool:
        """False when the key had no fix."""
        removed = self._fixes.clear(key)
        if removed is None:
            return False
        # After the map change: with the fix still there, the request
        # fix_cleared makes would queue a fetch of it instead of a search.
        self._service.fix_cleared(key, self._store.heard_track(key))
        event(log, logging.INFO, "cover_fix_cleared", key=key)
        return True

    def image(self, name: str) -> Path | None:
        return self._files.file(name)

    def details(self, name: str) -> dict[str, object] | None:
        """What the catalogue says about the image of a cover-store file;
        None when no fix and no decision names it. A full answer is kept,
        so each image is asked about once. Raises Busy."""
        known = self._named(name)
        if known is None:
            return None
        link, match = known
        stored = self._store.get_details(link)
        found = from_json(stored) if stored is not None else None
        answered = True
        if found is None:
            found, answered = self._search.details(link, match)
            if found is not None and answered:
                self._store.put_details(link, to_json(found), self._clock())
        return {
            "details": dataclasses.asdict(found) if found is not None else None,
            "answered": answered,
        }

    def _named(self, name: str) -> tuple[str, str | None] | None:
        """The link and match text of a cover-store file. The file name is
        the link's hash, so only a link tunebox knows can be asked about."""
        stem = name.partition(".")[0]
        fixed = [(fix.value, fix.label) for fix in self._fixes.all() if fix.value is not None]
        for link, match in (*fixed, *self._store.found_covers()):
            if name_for(link) == stem:
                return link, match
        return None

    def _set(self, fix: Fix) -> None:
        # The map first: fix_set reads the fix it queues from it.
        self._fixes.set(fix)
        self._service.fix_set(fix.key)
        event(log, logging.INFO, "cover_fix_set", key=fix.key, source=fix.source)

    def _file_name(self, link: str) -> str | None:
        # found() stats the file; lookup's touch() would mark it handed out.
        found = self._files.found(link)
        return found[0].name if found else None


def _row(row: Row) -> dict[str, object]:
    return {
        "key": row.key,
        "photo_key": row.photo_key,
        "artist": row.artist,
        "title": row.title,
        "channels": list(row.channels),
        "last_at": row.last_at,
        "cover": _place(row.cover),
        "photo": _place(row.photo),
    }


def _place(place: Place | None) -> dict[str, object] | None:
    if place is None:
        return None
    fix = place.fix
    return {
        "state": place.state,
        "reason": place.reason,
        "match": place.match,
        "at": place.at,
        "image": IMAGE_PATH + place.image if place.image else None,
        "fix": None if fix is None else {"label": fix.label, "source": fix.source},
    }
