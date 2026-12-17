import csv
import io
import random
import re
from pathlib import Path
from typing import cast

from tests.fakes import make_track
from tunebox.playlog import PAGE, PlayFilter, PlayLog, csv_safe
from tunebox.store import Store
from tunebox.tracks import Rules

ALL = PlayFilter()


def log_of(tmp_path: Path, rules: dict[str, Rules] | None = None) -> tuple[Store, PlayLog]:
    store = Store(tmp_path / "t.db")
    return store, PlayLog(store, lambda: rules or {})


def titles(
    log: PlayLog, wanted: PlayFilter = ALL, after: tuple[int, int] | None = None
) -> list[str]:
    return [str(play["title"]) for play in rows(log.page(wanted, after))]


def rows(page: dict[str, object]) -> list[dict[str, object]]:
    return cast("list[dict[str, object]]", page["plays"])


def test_plays_are_listed_newest_first_as_sent(tmp_path: Path) -> None:
    store, log = log_of(tmp_path)
    store.record_plays("owr", [make_track("A", "One", 1_000)])
    store.record_plays("qmusic", [make_track("B", "Two (Played by Fisher TML 24)", 2_000)])
    page = log.page(ALL, None)
    assert rows(page) == [
        {
            "channel": "qmusic",
            "at": 2_000,
            "artist": "B",
            "title": "Two (Played by Fisher TML 24)",
            "played_by": "Fisher TML 24",
        },
        {"channel": "owr", "at": 1_000, "artist": "A", "title": "One", "played_by": None},
    ]
    assert (page["available"], page["readable"], page["next"]) == (True, True, None)


def test_each_filter_narrows_the_list(tmp_path: Path) -> None:
    store, log = log_of(tmp_path)
    store.record_plays("owr", [make_track("FISHER", "Stay", 1_000)])
    store.record_plays("owr", [make_track("AVICII", "100%_Levels (Played by FISHER)", 2_000)])
    store.record_plays("qmusic", [make_track("Beyoncé", "Halo", 3_000)])
    assert titles(log, PlayFilter(channel="qmusic")) == ["Halo"]
    assert titles(log, PlayFilter(start_ms=1_000, end_ms=2_000)) == ["Stay"]
    assert titles(log, PlayFilter(start_ms=3_000)) == ["Halo"]
    assert titles(log, PlayFilter(credited=True)) == ["100%_Levels (Played by FISHER)"]
    # Every word, in the artist or the title, whatever its case or accents.
    assert titles(log, PlayFilter(text="stay fisher")) == ["Stay"]
    assert titles(log, PlayFilter(text="beyonce")) == ["Halo"]
    assert len(titles(log, PlayFilter(text="fisher"))) == 2
    # No wildcards.
    assert titles(log, PlayFilter(text="1%")) == []
    assert titles(log, PlayFilter(text="100%_")) == ["100%_Levels (Played by FISHER)"]


def test_show_markers_are_left_out_by_the_rules_of_their_station(tmp_path: Path) -> None:
    store, log = log_of(tmp_path, {"owr": Rules(station_id=re.compile("^E1700"))})
    for channel in ("owr", "gone"):
        store.record_plays(channel, [make_track("", "E1700 16 Oct 2026", 1_000)])
    store.record_plays("owr", [make_track("A", "E1700 16 Oct 2026", 2_000)])
    assert [(p["channel"], p["artist"]) for p in rows(log.page(ALL, None))] == [
        ("owr", "A"),
        ("gone", ""),
    ]


def test_pages_neither_skip_nor_repeat_plays_at_one_moment(tmp_path: Path) -> None:
    store, log = log_of(tmp_path)
    for n in range(PAGE + 5):
        store.record_plays(f"s{n}", [make_track("A", f"Song {n}", 1_000)])
    first = log.page(ALL, None)
    assert len(rows(first)) == PAGE
    at, number = str(first["next"]).split(":")
    second = log.page(ALL, (int(at), int(number)))
    assert len(rows(second)) == 5 and second["next"] is None
    assert len({p["title"] for p in rows(first) + rows(second)}) == PAGE + 5


def test_without_a_readable_file_the_page_says_so(tmp_path: Path) -> None:
    memory = PlayLog(Store(None), dict)
    assert memory.page(ALL, None) == {
        "plays": [],
        "next": None,
        "available": False,
        "readable": True,
    }
    assert memory.csv(ALL) is None
    store, log = log_of(tmp_path)
    store.close()
    (tmp_path / "t.db").write_bytes(b"not a database" * 100)
    page = log.page(ALL, None)
    assert (page["plays"], page["available"], page["readable"]) == ([], True, False)
    assert log.csv(ALL) is None


def test_the_file_holds_the_filtered_plays(tmp_path: Path) -> None:
    store, log = log_of(tmp_path)
    store.record_plays("owr", [make_track("A", 'Say "Hi", you (Played by X)', 1_700_000_000_500)])
    store.record_plays("qmusic", [make_track("B", "Other", 1_000)])
    text = log.csv(PlayFilter(channel="owr"))
    assert text is not None
    assert list(csv.reader(io.StringIO(text))) == [
        ["played_at_utc", "station", "artist", "title", "played_by"],
        ["2023-11-14T22:13:20Z", "owr", "A", 'Say "Hi", you (Played by X)', "X"],
    ]


def test_the_file_is_capped_to_the_newest(tmp_path: Path) -> None:
    store, log = log_of(tmp_path)
    for n in range(3):
        store.record_plays("owr", [make_track("A", f"Song {n}", n * 1_000)])
    text = log.csv(ALL, limit=2)
    assert text is not None and [line.split(",")[3] for line in text.splitlines()[1:]] == [
        "Song 2",
        "Song 1",
    ]


def test_no_cell_reads_as_a_formula() -> None:
    # A feed's text opens in a spreadsheet, which runs what starts so.
    for text in ("=1+1", "+1", "-1", "@x", "\tx", "\rx"):
        assert csv_safe(text) == "'" + text
    assert csv_safe("A-ha") == "A-ha" and csv_safe("") == ""
    # Where a spreadsheet splits on semicolons or tabs, the part after one
    # starts a cell of its own.
    assert csv_safe("x;=1+1") == "x;'=1+1"
    assert csv_safe("x; @y\t-2") == "x;' @y\t'-2"
    assert csv_safe("Hi; you - me") == "Hi; you - me"


def test_odd_names_come_back_from_the_file_unchanged(tmp_path: Path) -> None:
    store, log = log_of(tmp_path)
    odd = [
        ("JUSTICE, TAME IMPALA", 'Say "Hi", you; now'),
        ("Beyoncé", "東京 | 歌"),
        ("AC/DC", "It's 100% 'real'"),
    ]
    for n, (artist, title) in enumerate(odd):
        store.record_plays("owr", [make_track(artist, title, (9 - n) * 1_000)])
    text = log.csv(ALL)
    assert text is not None
    assert [tuple(row[2:4]) for row in csv.reader(io.StringIO(text))][1:] == odd


def test_no_cell_is_a_formula_whatever_the_spreadsheet_splits_on(tmp_path: Path) -> None:
    store, log = log_of(tmp_path)
    draw = random.Random(1)
    titles = ['x;"=1+1;', *("".join(draw.choices('a;"=+-@, \t', k=8)) for _ in range(3_000))]
    store.record_plays(
        "owr", [make_track(title[::-1], title, n * 1_000) for n, title in enumerate(titles)]
    )
    text = log.csv(ALL)
    assert text is not None
    for delimiter in ",;\t":
        cells = [c for row in csv.reader(io.StringIO(text), delimiter=delimiter) for c in row]
        assert [c for c in cells if c.lstrip().startswith(("=", "+", "-", "@"))] == []
