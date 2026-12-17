from pathlib import Path

import pytest

from tunebox.loosematch import MAX_QUERIES, loose_match, mashup, queries
from tunebox.matching import Candidate

FIXTURE = Path(__file__).parent / "fixtures" / "loose-matches-2026-12-17.psv"


def rows() -> list[tuple[bool, tuple[str, ...], str, str, str]]:
    found: list[tuple[bool, tuple[str, ...], str, str, str]] = []
    for line in FIXTURE.read_text(encoding="utf-8").splitlines():
        verdict, artists, title, artist, other = (part.strip() for part in line.split("|"))
        found.append((verdict == "yes", tuple(artists.split(", ")), title, artist, other))
    return found


@pytest.mark.parametrize(("wanted", "artists", "title", "artist", "found"), rows())
def test_live_songs_against_catalogue_entries(
    wanted: bool, artists: tuple[str, ...], title: str, artist: str, found: str
) -> None:
    match = loose_match(artists, title, [Candidate(artist, found, "image")])
    assert (match is not None) is wanted


def test_an_entry_without_an_image_is_no_match() -> None:
    assert loose_match(["AUDIEN"], "Hindsigh", [Candidate("Audien", "Hindsight", "")]) is None


def test_the_version_that_plays_wins() -> None:
    original = Candidate("Disclosure", "You & Me", "original")
    remix = Candidate("Disclosure", "You & Me (Flume Remix)", "remix")
    match = loose_match(["DISCLOSURE"], "You And Me (Flume Remix)", [original, remix])
    assert match == remix


def test_an_equal_title_wins_over_a_typo() -> None:
    typo = Candidate("Audien", "Hindsights", "typo")
    equal = Candidate("Audien", "Hind Sight", "equal")
    assert loose_match(["AUDIEN"], "Hindsight", [typo, equal]) == equal


def test_the_own_release_wins_over_a_compilation() -> None:
    mix = Candidate("Audien", "Hindsight", "mix", album="Group Therapy Vol. 2")
    own = Candidate("Audien", "Hindsight", "own", album="Hindsight")
    assert loose_match(["AUDIEN"], "Hindsigh", [mix, own]) == own


def test_an_album_of_someone_else_loses() -> None:
    party = Candidate("Daft Punk", "Get Lucky", "party", album="Until The Morning", album_id="1")
    own = Candidate("Daft Punk", "Get Lucky", "own", album="Random Access Memories", album_id="2")
    owners = {"1": "Various Artists", "2": "Daft Punk"}
    match = loose_match(
        ["DAFT PUNK"], "Get Lucky feat. Pharrell", [party, own], lambda c: owners[c.album_id]
    )
    assert match is not None and match.image == "own"


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Blame Vs turn It Around Vs Calling", True),
        ("Gotta Let You Go (3Beat Remix) vs. Stay With Me", True),
        ("Do It To It x Squid Game (Zedd Edit)", True),
        ("If I Lose Myself (Alesso vs OneRepublic)", False),
        ("Offshore (Played by Angello B2B Ingrosso vs", False),
        ("Xtal", False),
        ("Vs", False),
    ],
)
def test_mashups(title: str, expected: bool) -> None:
    assert mashup(title) is expected


def test_queries_take_joined_names_apart_and_drop_the_guest() -> None:
    assert queries(["BOTCASH FEAT. SGNLS"], "Never Be Cold") == [
        "BOTCASH Never Be Cold",
        "SGNLS Never Be Cold",
    ]
    assert queries(["DIRTY SOUTH", "RUDY"], "Phazing feat. Rudy") == [
        "DIRTY SOUTH Phazing",
        "RUDY Phazing",
    ]


def test_queries_are_capped() -> None:
    assert len(queries([f"ARTIST {n}" for n in range(9)], "Song")) == MAX_QUERIES


def test_the_remixers_own_album_is_no_compilation() -> None:
    remix = Candidate("Disclosure", "You & Me (Flume Remix)", "flume", album="Flume", album_id="1")
    other = Candidate("Disclosure", "You & Me (Rivo Remix)", "rivo", album="You & Me (Rivo Remix)")
    match = loose_match(
        ["DISCLOSURE", "FLUME"], "You And Me (Flume Remix)", [other, remix], lambda _c: "Flume"
    )
    assert match is not None and match.image == "flume"
