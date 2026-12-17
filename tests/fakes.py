"""Test doubles and fixtures shared by the test modules."""

from __future__ import annotations

import random
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from tunebox.blobs import Blobs
from tunebox.config import ChannelConfig, SourceConfig, StreamConfig
from tunebox.coverfix import Fix, FixSource
from tunebox.http import HttpError
from tunebox.netguard import Probe
from tunebox.png import Image, write
from tunebox.sources.base import SourceError
from tunebox.streamcheck import StreamChecks
from tunebox.tracks import RawEntry, Rules, Track, clean

STATION_ID = r"^[A-Z]\d{4} \d{2} [A-Za-z]{3} \d{4}\b"
PLAYED_BY = r"\s*\(Played by ([^)]*)\)\s*$"
RULES = Rules(station_id=re.compile(STATION_ID), played_by=re.compile(PLAYED_BY))
FIXTURE = Path(__file__).parent / "fixtures" / "tracks-2026-10-16.psv"
# SOI, a JFIF segment, a frame header, a scan header, scan data and EOI:
# walkable as a JPEG.
COVER_JPG = (
    b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    + b"\xff\xc0\x00\x0b\x08\x00\x01\x00\x01\x01\x01\x11\x00"
    + b"\xff\xda\x00\x08\x01\x01\x00\x00\x3f\x00"
    + b"\x01" * 48
    + b"\xff\xd9"
)


def tiny_png(rgba: tuple[int, int, int, int] = (200, 30, 30, 255)) -> bytes:
    """A 1x1 PNG with no chunk an upload would strip: stored as sent."""
    return write(Image(1, 1, bytes(rgba)))


def fetch_cover(_url: str) -> bytes:
    """Stands in for the cover download: every link answers a small JPEG."""
    return COVER_JPG


@dataclass(frozen=True)
class FixtureRow:
    mount: str
    artist: str
    title: str
    outcome: str
    match: str


def fixture_rows() -> list[FixtureRow]:
    rows: list[FixtureRow] = []
    for line in FIXTURE.read_text(encoding="utf-8").splitlines():
        mount, artist, title, outcome, match = (part.strip() for part in line.split("|"))
        rows.append(FixtureRow(mount, artist, title, outcome, match))
    return rows


def blob_store(directory: Path, clock: Callable[[], float] = time.time) -> Blobs:
    """Blobs on a disk that always has room, so a test does not depend on the
    free space of the machine running it."""
    return Blobs(directory, clock=clock, free_space=lambda: 1 << 40)


def make_track(artist: str = "FISHER", title: str = "Stay", started_at: int = 1_000_000) -> Track:
    return clean(RawEntry(artist, title, started_at), RULES, started_at)


class FakeFixes:
    """A fix map without a database. known=False stands for a table that
    could not be read at start-up."""

    def __init__(self, *fixes: Fix, known: bool = True) -> None:
        self.map = {fix.key: fix for fix in fixes}
        self.known = known

    def get(self, key: str) -> Fix | None:
        return self.map.get(key)

    def values(self) -> set[str] | None:
        if not self.known:
            return None
        return {fix.value for fix in self.map.values() if fix.value is not None}


def cover_fix(
    key: str, value: str | None, source: FixSource = "deezer", set_at: float = 0.0
) -> Fix:
    return Fix(key, value, f"test {source}", source, "FISHER", "Stay", set_at)


class FakeHttp:
    """Stands in for tunebox.http.get; records every URL asked for."""

    def __init__(self, respond: Callable[[str], bytes]) -> None:
        self.urls: list[str] = []
        self._respond = respond

    def __call__(self, url: str) -> bytes:
        self.urls.append(url)
        return self._respond(url)


class FakeSource:
    """Answers each fetch with the next queued response; an empty list when none are left."""

    def __init__(self) -> None:
        self.responses: list[list[RawEntry] | Exception] = []
        self.counts: list[int] = []

    def fetch(self, count: int) -> list[RawEntry]:
        self.counts.append(count)
        response = self.responses.pop(0) if self.responses else []
        if isinstance(response, Exception):
            raise response
        return response


class NoJitter(random.Random):
    """Always the lowest value uniform() could return, so delays are exact."""

    def uniform(self, a: float, b: float) -> float:
        return min(a, b)


def channel_config(
    delay_s: float = 7.0,
    history_size: int = 50,
    always: bool = False,
    group: str | None = None,
    logo: str | None = None,
    default_image: str | None = None,
) -> ChannelConfig:
    return ChannelConfig(
        id="owr",
        name="One World Radio",
        streams=(StreamConfig("Default", "https://example.invalid/stream.aac", None, None),),
        default_image=default_image,
        source=SourceConfig("triton", {"mount": "OWR_INTERNATIONAL"}),
        rules=RULES,
        delay_s=delay_s,
        poll_interval_s=12.0,
        history_size=history_size,
        group=group,
        logo=logo,
        always=always,
    )


OWR_STATION_ID = (
    r"^(?:[A-Z]\d{4} (?:.* )?\d{2} [A-Za-z]{3} \d{4}\b|(?i:RECAP) \d+ ?-\d+$|ID\d* -ID\d*$)"
)
OWR_PLAYED_BY = r"(?i)\s*\(Played by ([^)]*)(?:\).*)?$"
OWR_NO_COVER = r"(?i)^Recap \d+ - |(?:^| - )(?:Live from .*Tomorrowland.*|ID\d*)$"
OWR_BADGE = r"^(#\d+)\s+|\s*\[((?:Top 30|Last Week)[^\]]*)\]\s*$"
OWR_RULES = Rules(
    station_id=re.compile(OWR_STATION_ID),
    played_by=re.compile(OWR_PLAYED_BY),
    badge=re.compile(OWR_BADGE),
    no_cover=re.compile(OWR_NO_COVER),
)
OWR_TOP30 = Path(__file__).parent / "fixtures" / "owr-top30-2026-10-24.psv"


def owr_top30() -> list[RawEntry]:
    """The OWR feed during the Top 30 of 2026-10-24, newest first."""
    rows: list[RawEntry] = []
    for line in OWR_TOP30.read_text(encoding="utf-8").splitlines():
        artist, title = (part.strip() for part in line.split("|"))
        rows.append(RawEntry(artist, title, 1))
    return rows


def offline_checks() -> StreamChecks:
    """The panel's stream and feed checks with no network: every one fails."""

    def probe(url: str) -> Probe:
        raise HttpError(f"{url}: no network in tests")

    def feed(source: SourceConfig) -> list[RawEntry]:
        raise SourceError(f"{source.type}: no network in tests")

    return StreamChecks(probe, feed)
