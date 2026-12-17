import json
import urllib.parse

import pytest

from tests.fakes import FakeHttp
from tunebox.catalogs import Catalogs
from tunebox.coverdetails import Details, Sought, day, from_json, shop_link, sought, to_json
from tunebox.coversearch import PER_MINUTE, CoverSearch
from tunebox.pacer import Busy

ART = "https://is1-ssl.mzstatic.com/image/thumb/x/cover.jpg/"


def image(n: int, kind: str = "cover") -> str:
    return f"https://cdn-images.dzcdn.net/images/{kind}/{n:032x}/1000x1000-000000-80-0-0.jpg"


ALBUM = {
    "title": "Collide",
    "artist": {"name": "Agents Of Time"},
    "label": "Tomorrowland Music",
    "release_date": "2024-10-18",
    "record_type": "single",
    "genres": {"data": [{"name": "Dance"}]},
}
COLLIDE = Details(
    "deezer",
    "Collide",
    "Agents Of Time",
    "Tomorrowland Music",
    "2024-10-18",
    "single",
    "Dance",
    None,
    "https://www.deezer.com/album/655089251",
)


class World:
    """Deezer knows cover 1 (found by track text) and photo 2; iTunes has ART."""

    def __init__(self, album: object = ALBUM) -> None:
        self.album = album
        self.http = FakeHttp(lambda url: json.dumps(self.respond(url)).encode())
        self.search = CoverSearch(Catalogs(self.http, 0, 0), lambda: b"k" * 32)

    def respond(self, url: str) -> object:
        parts = urllib.parse.urlsplit(url)
        if "itunes" in url:
            song = {
                "artistName": "FISHER",
                "collectionName": "Losing It - Single",
                "releaseDate": "2018-07-13T12:00:00Z",
                "primaryGenreName": "Dance",
                "collectionViewUrl": "https://music.apple.com/us/album/losing-it/1408454984?uo=4",
                "artworkUrl100": ART + "100x100bb.jpg",
            }
            return {"results": [{"artworkUrl100": "https://x/100x100bb.jpg"}, song]}
        if parts.path.startswith("/album/"):
            return self.album
        if parts.path == "/search/artist":
            return {
                "data": [
                    {"id": 1, "name": "Jessica", "nb_fan": 5, "picture_xl": image(9, "artist")},
                    {"id": 2, "name": "Jessica", "nb_fan": 7, "picture_xl": image(2, "artist")},
                ]
            }
        if "track:" not in urllib.parse.unquote(parts.query):
            return {"data": []}
        return {
            "data": [
                {"album": {"id": 5, "cover_xl": image(8)}},
                {"album": {"id": 655089251, "title": "Collide", "cover_xl": image(1)}},
            ]
        }


@pytest.mark.parametrize(
    ("match", "expected"),
    [
        (
            "deezer: A - B",
            Sought("deezer", ('artist:"A" track:"B"', 'artist:"A" album:"B"', "A B")),
        ),
        (
            'Deezer: A - The "B"',
            Sought("deezer", ('artist:"A" track:"The B"', 'artist:"A" album:"The B"', "A The B")),
        ),
        ("iTunes: A - B", Sought("itunes", ("A B",))),
        ("deezer artist: Jessica", Sought("artist", ("Jessica",))),
        ("Uploaded image", None),
        ("deezer: ", None),
        (None, None),
    ],
)
def test_what_a_match_text_says_to_ask(match: str | None, expected: Sought | None) -> None:
    assert sought(match) == expected


def test_a_cover_is_found_by_its_image() -> None:
    world = World()
    assert world.search.details(image(1), "deezer: Agents Of Time - Hearts Collide") == (
        COLLIDE,
        True,
    )


def test_another_image_is_no_answer() -> None:
    # The catalogue answers, but not with the image tunebox shows.
    assert World().search.details(image(3), "deezer: A - B") == (None, True)
    assert World().search.details(ART + "999x999bb.jpg", "itunes: A - B") == (None, True)
    assert World().search.details(image(3, "artist"), "deezer artist: Jessica") == (None, True)


def test_an_itunes_cover() -> None:
    assert World().search.details(ART + "1000x1000bb.jpg", "itunes: FISHER - Losing It") == (
        Details(
            "itunes",
            "Losing It - Single",
            "FISHER",
            None,
            "2018-07-13",
            None,
            "Dance",
            None,
            "https://music.apple.com/us/album/losing-it/1408454984?uo=4",
        ),
        True,
    )


def test_an_artist_photo() -> None:
    assert World().search.details(image(2, "artist"), "deezer artist: Jessica") == (
        Details(
            "deezer",
            "Jessica",
            None,
            None,
            None,
            None,
            None,
            7,
            "https://www.deezer.com/artist/2",
        ),
        True,
    )


def test_an_album_that_does_not_answer_gives_what_the_search_said() -> None:
    world = World(album={"error": {"code": 4, "message": "Quota"}})
    found, answered = world.search.details(image(1), "deezer: A - B")
    assert found is not None and (found.name, found.label) == ("Collide", None)
    assert not answered


def test_a_match_that_names_nothing_spends_no_turn() -> None:
    world = World()
    for _ in range(PER_MINUTE + 1):
        assert world.search.details(image(1), None) == (None, True)
    assert world.http.urls == []


def test_lookups_share_the_pace_of_the_searches() -> None:
    world = World()
    for _ in range(PER_MINUTE):
        world.search.details(image(1), "deezer: A - B")
    with pytest.raises(Busy):
        world.search.search("cover", "a|b", "A", "B", "a b")


@pytest.mark.parametrize(
    ("link", "ok"),
    [
        ("https://music.apple.com/us/album/x/1?uo=4", True),
        ("https://itunes.apple.com/us/album/x/1", True),
        ("http://music.apple.com/us/album/x/1", False),
        ("https://music.apple.com.evil.invalid/x", False),
        ("https://music.apple.com:444/x", False),
        ("https://a@music.apple.com/x", False),
        ("javascript:alert(1)//music.apple.com", False),
        ("https://music.apple.com/a b", False),
        ("https://[", False),
        ("", False),
    ],
)
def test_only_a_shop_link_is_passed_on(link: str, ok: bool) -> None:
    assert shop_link(link) == (link if ok else None)


def test_days() -> None:
    assert day("2018-07-13T12:00:00Z") == "2018-07-13"
    assert day("0000-00-00") is None and day("soon") is None and day("") is None


def test_stored_details_read_back_or_not_at_all() -> None:
    assert from_json(to_json(COLLIDE)) == COLLIDE
    for text in ("[]", "{", '{"name": "x"}', '{"old": 1}'):
        assert from_json(text) is None
