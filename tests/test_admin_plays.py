from collections.abc import Generator
from pathlib import Path

import pytest

from tests.fakes import make_track
from tests.test_admin import World, json_of
from tunebox.admin import Response
from tunebox.playlog import PlayFilter, PlayLog


@pytest.fixture
def world(tmp_path: Path) -> Generator[World]:
    made = World(tmp_path, covers=True)
    assert made.cover_store is not None
    made.cover_store.record_plays("owr", [make_track("A", "One (Played by X)", 1_000)])
    made.cover_store.record_plays("qmusic", [make_track("B", "Two", 2_000)])
    yield made
    made.close()


def listed(world: World, query: str) -> list[str]:
    answer = world.call("GET", f"/admin/api/plays?{query}")
    assert answer.status == 200
    return [play["artist"] for play in json_of(answer)["plays"]]


@pytest.mark.parametrize("path", ["plays", "plays/csv"])
def test_the_play_log_needs_a_session(world: World, path: str) -> None:
    assert world.call("GET", f"/admin/api/{path}").status == 401


def test_the_list_and_its_filters(world: World) -> None:
    world.login()
    assert listed(world, "") == ["B", "A"]
    assert listed(world, "channel=owr&from=1&to=5000&q=one&credited=1&after=1001:1") == ["A"]
    assert listed(world, "credited=0") == ["B", "A"]


@pytest.mark.parametrize(
    "query",
    ["from=x", "to=-1", "credited=yes", "after=1", "after=x:1", "q=" + "x" * 301, "q=a&q=b", "z=1"],
)
def test_a_query_that_does_not_parse(world: World, query: str) -> None:
    world.login()
    for path in ("plays", "plays/csv"):
        assert world.call("GET", f"/admin/api/{path}?{query}").status == 400


def test_the_file(world: World) -> None:
    world.login()
    answer: Response = world.call("GET", "/admin/api/plays/csv?channel=owr")
    assert answer.status == 200 and answer.content_type == "text/csv; charset=utf-8"
    (disposition,) = [v for k, v in answer.headers if k == "Content-Disposition"]
    assert disposition.startswith('attachment; filename="tunebox-plays-')
    # The mark tells Excel the file is UTF-8; without it accents break.
    assert answer.body.startswith(b"\xef\xbb\xbfplayed_at_utc,")
    assert answer.body.decode().splitlines()[1] == "1970-01-01T00:00:01Z,owr,A,One (Played by X),X"


def test_without_the_store_there_is_no_play_log(tmp_path: Path) -> None:
    plain = World(tmp_path)
    try:
        plain.login()
        assert plain.call("GET", "/admin/api/plays").status == 404
    finally:
        plain.close()


def test_an_unreadable_log_gives_no_file(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    world.login()

    def unreadable(_log: PlayLog, _wanted: PlayFilter) -> None:
        return None

    monkeypatch.setattr(PlayLog, "csv", unreadable)
    answer = world.call("GET", "/admin/api/plays/csv")
    assert answer.status == 503 and json_of(answer) == {"error": "plays_unavailable"}
