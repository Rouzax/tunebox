"""Cover fixes: a cover or an artist's photo the owner chose in the panel,
which wins over the automatic decision and is never searched again. The
table lives in the settings database; CoverFixes holds it whole in memory,
so the /now path and the cover worker never read the database."""

from __future__ import annotations

import logging
import re
import sqlite3
import threading
import urllib.parse
from collections.abc import Callable, Mapping, Sequence
from dataclasses import astuple, dataclass
from types import MappingProxyType
from typing import Literal, Protocol, cast

from tunebox.logs import event
from tunebox.settings import Settings, SettingsUnavailable
from tunebox.store import CoverDecision

log = logging.getLogger(__name__)

FixSource = Literal["deezer", "itunes", "link", "upload", "none"]

_CATALOGUE_HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)*(?:dzcdn\.net|mzstatic\.com)")
# The failure reason of an uploaded cover whose blob is gone.
FETCH_LOST = "lost"

_Row = tuple[str, str | None, str, FixSource, str, str, float]


@dataclass(frozen=True)
class Fix:
    """key: a song key, or a photo key (photo:<artists>). value: an https
    catalogue image link, blob:<64 hex> for an upload, or None for "no
    photo" (photo keys only). artist and title are the song's text when the
    fix was set, for the panel only: nothing builds a Track from them."""

    key: str
    value: str | None
    label: str
    source: FixSource
    artist: str
    title: str
    set_at: float


class FixReader(Protocol):
    def get(self, key: str) -> Fix | None: ...

    def values(self) -> set[str] | None: ...


class NoFixes:
    """The reader of a cover service built without fixes."""

    def get(self, key: str) -> Fix | None:
        return None

    def values(self) -> set[str] | None:
        return set()


def _read(db: sqlite3.Connection) -> Mapping[str, Fix]:
    rows = cast(
        "list[_Row]",
        db.execute(
            "SELECT key, value, label, source, artist, title, set_at FROM cover_fixes"
        ).fetchall(),
    )
    return MappingProxyType({row[0]: Fix(*row) for row in rows})


class CoverFixes:
    """Readers take the current map without a lock: it is replaced whole,
    never changed in place. Writers are serialised, so the map left last is
    the one the last commit read."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._write = threading.Lock()
        self._map: Mapping[str, Fix] = MappingProxyType({})
        self._known = False
        try:
            with settings.read() as db:
                self._map = _read(db)
            self._known = True
        except SettingsUnavailable as error:
            # Covers fall back to automatic; values() stays unknown so the
            # daily sweep cannot remove the images of fixes it cannot see.
            event(log, logging.ERROR, "cover_fixes_unreadable", error=str(error))

    def get(self, key: str) -> Fix | None:
        return self._map.get(key)

    def all(self) -> list[Fix]:
        return list(self._map.values())

    def values(self) -> set[str] | None:
        """The images the fixes name, or None while the table is unread."""
        if not self._known:
            return None
        return {fix.value for fix in self._map.values() if fix.value is not None}

    def set(self, fix: Fix) -> None:
        with self._write:
            with self._settings.transaction() as db:
                db.execute(
                    "INSERT OR REPLACE INTO cover_fixes VALUES (?, ?, ?, ?, ?, ?, ?)",
                    astuple(fix),
                )
                committed = _read(db)
            self._map = committed
            self._known = True

    def clear(self, key: str) -> Fix | None:
        """Removes the fix; returns the row deleted (read from the database,
        so it is exact even when the start-up read failed), or None when
        there was none."""
        with self._write:
            with self._settings.transaction() as db:
                row = db.execute(
                    "DELETE FROM cover_fixes WHERE key = ?"
                    " RETURNING key, value, label, source, artist, title, set_at",
                    (key,),
                ).fetchone()
                committed = _read(db)
            self._map = committed
            self._known = True
        if row is None:
            return None
        return Fix(*cast("_Row", row))


@dataclass(frozen=True)
class Shown:
    """What a song or photo key shows: its image link (None for no image),
    the image's kind, and the fix it comes from, if any."""

    url: str | None
    kind: Literal["album", "artist"]
    fix: Fix | None = None


def is_photo_key(key: str) -> bool:
    return key.startswith("photo:")


def is_artist_photo(decision: CoverDecision) -> bool:
    # An error decision keeps the previous URL and match, so the match text,
    # not the outcome, says what kind of image it is.
    return decision.outcome == "artist" or (decision.match or "").startswith("deezer artist:")


def effective(
    fix: Fix | None, automatic: CoverDecision | None, photo_fix: Fix | None
) -> Shown | None:
    """The one rule for what a key shows. fix is the key's own fix,
    automatic its decision from the covers table (ignored when fix is
    set), photo_fix the fix of the song's photo key. A song with an album
    cover of its own keeps that cover; any other song (its automatic image
    the artists' photo, no decision yet, a miss, a failed search without an
    earlier cover) shows the photo fix instead."""
    if fix is not None:
        return Shown(fix.value, "artist" if is_photo_key(fix.key) else "album", fix)
    own_cover = (
        automatic is not None and automatic.url is not None and not is_artist_photo(automatic)
    )
    if photo_fix is not None and not own_cover:
        return Shown(photo_fix.value, "artist", photo_fix)
    if automatic is None:
        return None
    return Shown(automatic.url, "artist" if is_artist_photo(automatic) else "album")


def choices(
    fix: Fix | None, automatic: CoverDecision | None, photo_fix: Fix | None
) -> list[Shown | None]:
    """What a song shows, then what it shows while a fixed image is not in
    the cover store yet: without the song's own fix, then without the photo
    fix either."""
    return [
        effective(fix, automatic, photo_fix),
        effective(None, automatic, photo_fix),
        effective(None, automatic, None),
    ]


def photo_choices(photo_fix: Fix | None, automatic: CoverDecision | None) -> list[Shown | None]:
    """What a photo key shows behind a song's own album cover, then what
    it shows while a fixed photo is not in the cover store yet."""
    return [effective(photo_fix, automatic, None), effective(None, automatic, None)]


def first_stored[T](
    options: Sequence[Shown | None], find: Callable[[str], T | None]
) -> tuple[T, Shown] | None:
    """The first option whose image find() locates in the cover store, with
    what find() returned. A fixed image not stored yet passes to the next
    option; no image ("no photo") and an automatic image not downloaded end
    the search, as the player then shows the station's own images."""
    for shown in options:
        if shown is None or shown.url is None:
            break
        found = find(shown.url)
        if found is not None:
            return found, shown
        if shown.fix is None:
            break
    return None


def allowed_image(link: str) -> bool:
    """An image link a fix may name: https on a catalogue image host, no
    port and no user. Checked when a candidate is signed and again before
    the worker fetches it."""
    if not link.isascii() or not link.isprintable() or " " in link or "\\" in link:
        return False
    try:
        parts = urllib.parse.urlsplit(link)
        port = parts.port
    except ValueError:
        return False
    # Browsers and urllib read some odd hosts differently, so the host must
    # be plain labels; an empty port ("host:") is refused for the same reason.
    return (
        parts.scheme == "https"
        and port is None
        and not parts.netloc.endswith(":")
        and parts.username is None
        and _CATALOGUE_HOST.fullmatch(parts.hostname or "") is not None
    )
