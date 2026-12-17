"""The panel's Played page: every logged play, filtered and paged, and the
same list as a CSV file. Reads on its own read-only connection, so a long
search never holds up the pollers that write the log."""

from __future__ import annotations

import contextlib
import csv
import io
import logging
import re
import sqlite3
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import cast

from tunebox.logs import event
from tunebox.store import Store
from tunebox.tracks import Rules

log = logging.getLogger(__name__)

PAGE = 100
# The newest plays a file holds: the whole answer is built in memory.
CSV_MAX = 100_000

# Where a cell can start, before a sign that makes it a formula. Quotes may
# stand between: a spreadsheet that splits inside a quoted text reads the
# quotes after the split as the cell's own and drops them.
_FORMULA = re.compile(r"""(^|[;\t\r\n])(?=[\s"]*[=+\-@])|^(?=[\t\r])""")

_Row = tuple[int, str, int, str, str, str | None]


@dataclass(frozen=True)
class PlayFilter:
    """start_ms is included, end_ms not. credited: only plays whose title
    named who played it."""

    channel: str | None = None
    start_ms: int | None = None
    end_ms: int | None = None
    text: str = ""
    credited: bool = False


class PlayLog:
    def __init__(self, store: Store, rules: Callable[[], Mapping[str, Rules]]) -> None:
        """rules gives the title rules of the live stations by id."""
        self._store = store
        self._rules = rules

    def page(self, wanted: PlayFilter, after: tuple[int, int] | None) -> dict[str, object]:
        """Newest first; after is the (started_at, rowid) the last page
        ended at. available is False on the in-memory store, readable when
        the file could not be read just now."""
        rows = self._read(wanted, after, PAGE + 1)
        shown = (rows or [])[:PAGE]
        more = rows is not None and len(rows) > PAGE
        return {
            "plays": [
                {
                    "channel": channel,
                    "at": at,
                    "artist": artist,
                    "title": title,
                    "played_by": played_by,
                }
                for _, channel, at, artist, title, played_by in shown
            ],
            "next": f"{shown[-1][2]}:{shown[-1][0]}" if more else None,
            "available": self._store.on_disk,
            "readable": rows is not None or not self._store.on_disk,
        }

    def csv(self, wanted: PlayFilter, limit: int = CSV_MAX) -> str | None:
        """None when the log cannot be read."""
        rows = self._read(wanted, None, limit)
        if rows is None:
            return None
        out = io.StringIO()
        writer = csv.writer(out, lineterminator="\n")
        writer.writerow(("played_at_utc", "station", "artist", "title", "played_by"))
        for _, channel, at, artist, title, played_by in rows:
            moment = datetime.fromtimestamp(at // 1000, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
            texts = (csv_safe(text) for text in (channel, artist, title, played_by or ""))
            writer.writerow((moment, *texts))
        return out.getvalue()

    def _read(
        self, wanted: PlayFilter, after: tuple[int, int] | None, limit: int
    ) -> list[_Row] | None:
        if not self._store.on_disk:
            return None
        rules = self._rules()
        words = _folded(wanted.text).split()

        def marker(channel: str, title: str) -> bool:
            pattern = rules[channel].station_id if channel in rules else None
            return pattern is not None and pattern.match(title) is not None

        def found(artist: str, title: str) -> bool:
            text = _folded(f"{artist} {title}")
            return all(word in text for word in words)

        # A show marker has no artist; AND asks the function about no others.
        where = ["NOT (artist = '' AND marker(channel, title))"]
        values: list[object] = []
        for condition, value in (
            ("channel = ?", wanted.channel),
            ("started_at >= ?", wanted.start_ms),
            ("started_at < ?", wanted.end_ms),
        ):
            if value is not None:
                where.append(condition)
                values.append(value)
        if wanted.credited:
            where.append("played_by IS NOT NULL")
        if after is not None:
            where.append("(started_at, rowid) < (?, ?)")
            values.extend(after)
        if words:
            where.append("found(artist, title)")
        try:
            with contextlib.closing(self._store.reader()) as db:
                db.create_function("marker", 2, marker)
                db.create_function("found", 2, found)
                rows = db.execute(
                    "SELECT rowid, channel, started_at, artist, title, played_by FROM plays"
                    f" WHERE {' AND '.join(where)}"
                    " ORDER BY started_at DESC, rowid DESC LIMIT ?",
                    (*values, limit),
                ).fetchall()
        except sqlite3.Error as error:
            event(log, logging.WARNING, "play_log_unreadable", error=str(error))
            return None
        return cast("list[_Row]", rows)


def csv_safe(text: str) -> str:
    """The text of a feed as one spreadsheet cell: a spreadsheet runs a cell
    that starts with one of these signs as a formula, also from a CSV file.
    One that splits on semicolons or tabs, as Excel does in much of Europe,
    starts a cell after each of those too."""
    return _FORMULA.sub(lambda start: (start[1] or "") + "'", text)


def _folded(text: str) -> str:
    """Without case and accents, but with every sign kept."""
    plain = unicodedata.normalize("NFKD", text)
    return "".join(c for c in plain if not unicodedata.combining(c)).casefold()
