import os
import re
from dataclasses import replace
from pathlib import Path
from typing import cast

import pytest

from tests.fakes import COVER_JPG, cover_fix, make_track
from tunebox.coverfiles import CoverFiles, name_for
from tunebox.coverfix import Fix
from tunebox.coverlist import (
    PAGE,
    Listing,
    Place,
    Totals,
    View,
    no_song_test,
    nothing_by_channel,
    song_list,
)
from tunebox.store import CoverDecision, HeardSong, Outcome
from tunebox.tracks import Rules


def link(n: int) -> str:
    return f"https://cdn-images.dzcdn.net/images/cover/{n:032x}/1000x1000-000000-80-0-0.jpg"


URL_A, URL_B, URL_C = link(1), link(2), link(3)
DAY_MS = 86_400_000
NOW_MS = 40 * DAY_MS
# What a song's cover decision can be, by name: (outcome, link, match).
COVER = ("cover", URL_A, "deezer: A - B")
PHOTO = ("artist", URL_B, "deezer artist: A")
MISS = ("miss", None, None)
ERROR = ("error", None, None)
Answer = tuple[str, str | None, str | None]


def decision(key: str, answer: Answer) -> CoverDecision:
    outcome, url, match = answer
    return CoverDecision(key, cast("Outcome", outcome), url, match, 1.0)


def heard(
    artist: str = "A",
    title: str = "Song",
    ago: int = 1,
    cover: Answer | None = None,
    photo: Answer | None = None,
    first_ago: int | None = None,
) -> HeardSong:
    track = make_track(artist, title, NOW_MS - ago)
    return HeardSong(
        track.key,
        track.photo_key,
        artist,
        track.artists,
        title,
        ("owr",),
        NOW_MS - (first_ago if first_ago is not None else ago),
        NOW_MS - ago,
        decision(track.key, cover) if cover else None,
        decision(track.photo_key, photo) if photo else None,
    )


def file_of(url: str) -> str:
    return f"{name_for(url)}.jpg"


def shown(url: str, answer: Answer) -> Place:
    return Place("shown", file_of(url), url, match=answer[2], at=1.0)


def no_song(song: HeardSong) -> bool:
    return song.title.startswith("Live from")


def listed(
    songs: list[HeardSong],
    fixes: list[Fix] | None = None,
    view: View = "all",
    query: str = "",
    after: tuple[int, str] | None = None,
    limit: int = PAGE,
    files: tuple[str, ...] = (URL_A, URL_B),
    failure: str | None = None,
) -> Listing:
    return song_list(
        songs,
        {fix.key: fix for fix in fixes or []},
        lambda found: file_of(found) if found in files else None,
        lambda _key, _value: failure,
        no_song,
        NOW_MS,
        view,
        query,
        after,
        limit,
    )


def states(song: HeardSong, *fixes: Fix, files: tuple[str, ...] = (URL_A, URL_B)) -> list[str]:
    (row,) = listed([song], list(fixes), files=files).rows
    assert row.cover is not None and row.photo is not None
    return [row.cover.state, row.photo.state]


@pytest.mark.parametrize(
    ("song", "expected"),
    [
        (heard(cover=COVER, photo=PHOTO), ["shown", "shown"]),
        (heard(cover=COVER, photo=MISS), ["shown", "none"]),
        # A photo is looked up only while its song plays.
        (heard(cover=COVER), ["shown", "unasked"]),
        (heard(cover=COVER, photo=ERROR), ["shown", "looking"]),
        # The song search ends at the photo, so its answer holds one.
        (heard(cover=PHOTO), ["none", "shown"]),
        (heard(cover=MISS), ["none", "none"]),
        (heard(cover=MISS, photo=PHOTO), ["none", "shown"]),
        (heard(cover=ERROR), ["looking", "looking"]),
        (heard(), ["looking", "looking"]),
        # The catalogues cannot be searched for another script.
        (heard("東京", "歌"), ["none", "none"]),
        (heard(title="One Vs Two", cover=PHOTO), ["mashup", "shown"]),
        (heard(title="One Vs Two", cover=COVER), ["shown", "unasked"]),
        (heard(title="Live from Here", cover=PHOTO), ["not_song", "shown"]),
        (heard("", "Song", cover=MISS), ["none", "no_artist"]),
    ],
)
def test_each_place_says_what_is_there(song: HeardSong, expected: list[str]) -> None:
    assert states(song) == expected


def test_a_place_shows_its_own_image_only() -> None:
    (row,) = listed([heard(cover=COVER, photo=PHOTO)]).rows
    assert row.cover == shown(URL_A, COVER)
    assert row.photo == shown(URL_B, PHOTO)
    (row,) = listed([heard(cover=PHOTO)]).rows
    assert row.cover == Place("none")
    assert row.photo == shown(URL_B, PHOTO)


def test_an_image_counts_once_its_file_is_there() -> None:
    assert states(heard(cover=COVER, photo=PHOTO), files=()) == ["looking", "looking"]
    assert states(heard(cover=PHOTO), files=()) == ["none", "looking"]
    assert listed([heard(cover=COVER)], files=()).totals.cover == 0


def test_a_failed_search_keeps_the_earlier_image() -> None:
    kept = ("error", URL_A, "deezer: A - B")
    photo = ("error", URL_B, "deezer artist: A")
    assert states(heard(cover=kept)) == ["shown", "unasked"]
    assert states(heard(cover=photo)) == ["looking", "shown"]
    assert states(heard(cover=kept), files=()) == ["looking", "unasked"]


def test_a_fix_shows_in_its_own_place() -> None:
    song = heard(cover=COVER, photo=PHOTO)
    cover, photo = cover_fix(song.key, URL_C), cover_fix(song.photo_key, URL_C)
    files = (URL_A, URL_B, URL_C)
    (row,) = listed([song], [cover], files=files).rows
    assert row.cover == Place("fix", file_of(URL_C), URL_C, cover, None, cover.label, cover.set_at)
    assert row.photo is not None and row.photo.state == "shown"
    (row,) = listed([song], [photo], files=files).rows
    assert row.cover is not None and row.cover.state == "shown"
    assert row.photo == Place("fix", file_of(URL_C), URL_C, photo, None, photo.label, photo.set_at)


@pytest.mark.parametrize(
    ("failure", "state"), [(None, "fetching"), ("gone", "failed"), ("lost", "lost")]
)
def test_a_fix_not_yet_stored_keeps_the_automatic_image(failure: str | None, state: str) -> None:
    song = heard(cover=COVER, photo=PHOTO)
    fixes = [cover_fix(song.key, URL_C), cover_fix(song.photo_key, URL_C)]
    (row,) = listed([song], fixes, failure=failure).rows
    assert row.cover == replace(shown(URL_A, COVER), state=state, fix=fixes[0], reason=failure)
    assert row.photo == replace(shown(URL_B, PHOTO), state=state, fix=fixes[1], reason=failure)
    # With no automatic image of its own the cover place stays empty; the
    # photo is not a cover.
    song = heard(cover=PHOTO)
    (row,) = listed([song], [cover_fix(song.key, URL_C)], failure=failure).rows
    assert row.cover is not None and (row.cover.state, row.cover.image) == (state, None)


def test_a_failure_is_asked_for_the_value_the_fix_has_now() -> None:
    song = heard()
    fix = cover_fix(song.key, URL_C)
    failures = {(song.key, URL_A): "gone"}
    listing = song_list(
        [song],
        {fix.key: fix},
        lambda _link: None,
        lambda key, value: failures.get((key, value)),
        no_song,
        NOW_MS,
        "all",
        "",
        None,
    )
    assert listing.rows[0].cover == Place("fetching", fix=fix)


def test_no_photo_is_a_fix_without_an_image() -> None:
    song = heard(cover=COVER, photo=PHOTO)
    none = cover_fix(song.photo_key, None, "none")
    (row,) = listed([song], [none]).rows
    assert row.photo == Place("fix", fix=none)
    assert listed([song], [none], view="photo").rows == []


def test_the_totals_count_covers_and_photos_apart() -> None:
    songs = [
        heard("A", "Both", 1, COVER, PHOTO),
        heard("B", "No photo", 2, COVER, MISS),
        heard("C", "No cover", 3, PHOTO),
        heard("D", "Nothing", 4, MISS),
        heard("E", "One Vs Two", 5, PHOTO),
        heard("F", "Live from Here", 6, PHOTO),
        heard("G", "New", 7),
    ]
    fixes = [cover_fix(songs[0].key, URL_A)]
    assert listed(songs, fixes).totals == Totals(
        songs=7, cover=2, photo=4, cover_missing=2, photo_missing=2, fixed=1
    )


def test_the_missing_views_hold_what_could_still_be_found() -> None:
    old = 2 * DAY_MS
    songs = [
        heard("A", "Both", 1, COVER, PHOTO),
        heard("B", "No cover", 2, PHOTO),
        heard("C", "No photo", 3, COVER, MISS),
        heard("D", "Nothing", 4, MISS),
        heard("E", "One Vs Two", 5, PHOTO),
        heard("F", "Live from Here", 6, PHOTO),
        heard("G", "New", 7),
        heard("H", "Waiting", 8, first_ago=old),
        heard("I", "Unasked", 9, COVER, first_ago=old),
        heard("", "Nameless", 10, COVER, first_ago=old),
    ]
    titles = {
        view: [row.title for row in listed(songs, view=view).rows] for view in ("cover", "photo")
    }
    assert titles["cover"] == ["No cover", "Nothing", "Waiting"]
    assert titles["photo"] == ["No photo", "Nothing", "Waiting", "Unasked"]


def test_a_fix_that_shows_nothing_is_missing_too() -> None:
    song = heard(cover=PHOTO)
    fix = cover_fix(song.key, URL_C)
    assert listed([song], [fix], view="cover").rows == []
    for failure in ("gone", "lost"):
        rows = listed([song], [fix], view="cover", failure=failure).rows
        assert [row.key for row in rows] == [song.key]


def test_a_missing_view_stays_full_after_many_fixed_rows() -> None:
    fixed = [heard("F", f"Fixed {n}", n) for n in range(150)]
    bare = [heard("P", f"Bare {n}", 1000 + n, PHOTO) for n in range(120)]
    fixes = [cover_fix(s.key, URL_A) for s in fixed]
    page = listed(fixed + bare, fixes, view="cover")
    assert len(page.rows) == PAGE and page.next is not None
    rest = listed(fixed + bare, fixes, view="cover", after=page.next)
    assert len(rest.rows) == 20 and rest.next is None


def test_songs_without_any_image_are_counted_per_station() -> None:
    songs = [
        replace(heard("C", "Miss", 1, MISS), channels=("owr", "daybreak")),
        replace(heard("A", "Cover", 2, COVER), channels=("owr",)),
        replace(heard("B", "Photo", 3, PHOTO), channels=("owr",)),
        replace(heard("D", "New", 4), channels=("owr",)),
        replace(heard("E", "Live from Here", 5, MISS), channels=("owr",)),
        replace(heard("F", "One Vs Two", 6, MISS), channels=("daybreak",)),
    ]
    counts = nothing_by_channel(
        songs,
        {},
        lambda found: file_of(found) if found in (URL_A, URL_B) else None,
        lambda _key, _value: None,
        no_song,
    )
    assert counts == {"owr": 1, "daybreak": 2}


def test_what_is_no_song_follows_the_rules_of_its_stations() -> None:
    rules = {
        "owr": Rules(station_id=re.compile("^E1700"), no_cover=re.compile("^AFROJACK - Live")),
        "plain": Rules(),
    }
    test = no_song_test(rules)
    live = heard("AFROJACK", "Live from Here")
    assert test(live) and not test(replace(live, channels=("plain", "gone")))
    assert test(replace(live, channels=("plain", "owr")))
    # Heard before the station-ID rule knew it.
    assert test(heard("", "E1700 16 Oct 2026"))
    assert not test(heard("A", "E1700 16 Oct 2026"))


def test_a_fix_whose_song_is_not_heard_is_listed_under_fixed() -> None:
    orphan = Fix("x|y", URL_A, "Deezer: X", "deezer", "X", "Y", 5.0)
    song = heard("JESSICA", "Song")
    photo = Fix(song.photo_key, None, "No photo", "none", "JESSICA", "", 6.0)
    rows = listed([song], [orphan, photo], view="fixed").rows
    assert [(r.key, r.last_at, r.artist, r.title) for r in rows] == [
        (song.photo_key, NOW_MS - 1, "JESSICA", ""),
        ("x|y", None, "X", "Y"),
    ]
    # Fixed is ordered by the later of last heard and set.
    assert [r.sort_at for r in rows] == [NOW_MS - 1, 5_000]
    # A photo fix has no one song's cover, a song not heard no known photo.
    assert (rows[0].cover, rows[0].photo_key) == (None, song.photo_key)
    assert (rows[1].photo, rows[1].photo_key) == (None, None)


def test_a_heard_fixed_song_under_fixed_sorts_by_when_it_was_set() -> None:
    song, later = heard("A", ago=DAY_MS), heard("B")
    fixes = [
        cover_fix(song.key, URL_A, set_at=NOW_MS / 1000),
        cover_fix(later.key, URL_B),
    ]
    rows = listed([song, later], fixes, view="fixed").rows
    assert [(r.key, r.sort_at, r.last_at) for r in rows] == [
        (song.key, NOW_MS, NOW_MS - DAY_MS),
        (later.key, NOW_MS - 1, NOW_MS - 1),
    ]


def test_a_photo_fix_under_fixed_lists_the_stations_of_its_songs() -> None:
    one = heard("JESSICA", "One")
    two = replace(heard("JESSICA", "Two", 2), channels=("anthems", "owr"))
    photo = Fix(one.photo_key, None, "No photo", "none", "JESSICA", "", 6.0)
    rows = listed([one, two], [photo], view="fixed").rows
    assert [(r.key, r.channels) for r in rows] == [(photo.key, ("anthems", "owr"))]


def test_search_matches_artist_or_title_in_normalized_or_raw_text() -> None:
    songs = [heard("Beyoncé", "Halo", 1), heard("FISHER", "Stay", 2), heard("東京", "歌", 3)]
    assert [r.title for r in listed(songs, query="beyonce").rows] == ["Halo"]
    assert [r.title for r in listed(songs, query="STA").rows] == ["Stay"]
    assert [r.title for r in listed(songs, query="東").rows] == ["歌"]
    assert len(listed(songs, query="  ").rows) == 3


def test_the_cursor_survives_a_key_with_colons_and_bars() -> None:
    # Text without ASCII letters keeps its punctuation in the key
    # ("東:一|歌|一"); ties on last_at page by the key.
    songs = [heard(f"東:{c}", f"歌|{c}", n // 2) for n, c in enumerate("一二三四五")]
    assert all(":" in s.key and s.key.count("|") == 2 for s in songs)
    first = listed(songs, limit=2)
    second = listed(songs, limit=2, after=first.next)
    third = listed(songs, limit=2, after=second.next)
    keys = [r.key for r in first.rows + second.rows + third.rows]
    assert sorted(keys) == sorted(s.key for s in songs) and len(set(keys)) == 5
    assert third.next is None


def test_one_photo_shared_by_many_songs_is_looked_up_once(tmp_path: Path) -> None:
    files = CoverFiles(tmp_path, free=lambda: None)
    files.save(URL_B, COVER_JPG)
    path = tmp_path / file_of(URL_B)
    os.utime(path, ns=(1_000_000_000, path.stat().st_mtime_ns))
    asked: list[str] = []

    def image(found: str) -> str | None:
        asked.append(found)
        stored = files.found(found)
        return stored[0].name if stored else None

    songs = [heard("A", f"Song {n}", n, MISS, PHOTO) for n in range(5)]
    listing = song_list(songs, {}, image, lambda _k, _v: None, no_song, NOW_MS, "all", "", None)
    assert listing.totals.photo == 5 and asked == [URL_B]
    # The list is no sign of use: the cleaning goes by the access time.
    assert path.stat().st_atime_ns == 1_000_000_000
