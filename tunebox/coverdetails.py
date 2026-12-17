"""What a catalogue says about an image the player shows, for the Covers
page's large view: the album behind a cover, the artist behind a photo. The
image itself decides: an entry counts only when it carries that image. Pure."""

from __future__ import annotations

import datetime
import json
import urllib.parse
from dataclasses import asdict, dataclass
from typing import Literal, cast

_SHOPS = ("music.apple.com", "itunes.apple.com")


@dataclass(frozen=True)
class Details:
    """name is the album's title, or the artist's name for a photo (then
    artist is None). None is what the catalogue does not say."""

    source: Literal["deezer", "itunes"]
    name: str
    artist: str | None
    label: str | None
    released: str | None
    kind: str | None
    genre: str | None
    fans: int | None
    link: str | None


@dataclass(frozen=True)
class Sought:
    """Where to look and the searches to try, most exact first."""

    where: Literal["deezer", "itunes", "artist"]
    queries: tuple[str, ...]


def sought(match: str | None) -> Sought | None:
    """Reads a decision's match or a fix's label ("deezer: A - B", "iTunes:
    A - Album", "deezer artist: A"), which name the entry in the
    catalogue's own words. A fix names the album, a decision the song."""
    source, _, text = (match or "").replace('"', "").partition(": ")
    text = text.strip()
    if not text:
        return None
    artist, _, title = text.partition(" - ")
    loose = f"{artist} {title}".strip()
    match source.lower():
        case "deezer artist":
            return Sought("artist", (text,))
        case "deezer":
            exact = (f'artist:"{artist}" track:"{title}"', f'artist:"{artist}" album:"{title}"')
            return Sought("deezer", (*exact, loose))
        case "itunes":
            return Sought("itunes", (loose,))
        case _:
            return None


def shop_link(link: str) -> str | None:
    """A link from iTunes' answer, for the owner to click: Apple's own
    pages over https only."""
    if not link.isascii() or not link.isprintable() or " " in link or "\\" in link:
        return None
    try:
        parts = urllib.parse.urlsplit(link)
    except ValueError:
        return None
    return link if parts.scheme == "https" and parts.netloc in _SHOPS else None


def day(text: str) -> str | None:
    """The date of a release, None for Deezer's 0000-00-00."""
    try:
        return datetime.date.fromisoformat(text[:10]).isoformat()
    except ValueError:
        return None


def to_json(details: Details) -> str:
    return json.dumps(asdict(details))


def from_json(text: str) -> Details | None:
    """None for text another version of tunebox wrote with other fields."""
    try:
        data: object = json.loads(text)
        if not isinstance(data, dict):
            return None
        return Details(**cast("dict[str, object]", data))  # type: ignore[arg-type]
    except ValueError, TypeError:
        return None
