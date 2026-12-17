import json
import logging
import re
from pathlib import Path
from typing import cast

import pytest

from tests.fakes import COVER_JPG, FakeHttp, blob_store, fetch_cover, make_track
from tests.test_imagemeta import GPS, phone_jpeg
from tunebox.catalogs import Catalogs
from tunebox.coverfiles import MAX_COVER, CoverFiles, name_for
from tunebox.coverfix import CoverFixes
from tunebox.coverlist import View
from tunebox.coverpanel import IMAGE_PATH, CoverPanel, NotACover, StaleCandidate
from tunebox.covers import CoverService
from tunebox.coversearch import CoverSearch
from tunebox.settings import Settings
from tunebox.store import CoverDecision, HeardSong, HeardUnreadable, Store
from tunebox.tracks import Rules

LINK = "https://cdn-images.dzcdn.net/images/cover/" + "c" * 32 + "/1000x1000-000000-80-0-0.jpg"


class Panel:
    """A CoverPanel on real pieces in tmp_path, with a catalogue that
    answers one Deezer cover and a fetch that answers a small JPEG."""

    def __init__(self, tmp_path: Path) -> None:
        self.clock = [1_000.0]
        self.settings = Settings(tmp_path / "t.db")
        self.store = Store(tmp_path / "t.db")
        self.files = CoverFiles(tmp_path / "covers", free=lambda: None)
        self.blobs = blob_store(tmp_path / "blobs")
        self.fixes = CoverFixes(self.settings)
        self.service = CoverService(
            self.store,
            lambda _t: None,
            self.files,
            fetch_cover,
            clock=lambda: self.clock[0],
            fixes=self.fixes,
            blob_path=self.blobs.path,
        )
        answer = {
            "data": [{"artist": {"name": "A"}, "album": {"id": 5, "title": "X", "cover_xl": LINK}}],
            "results": [],
        }
        self.http = FakeHttp(lambda _url: json.dumps(answer).encode())
        catalogs = Catalogs(self.http, 0, 0)
        self.search = CoverSearch(catalogs, lambda: b"k" * 32, clock=lambda: self.clock[0])
        self.panel = CoverPanel(
            self.fixes,
            self.service,
            self.store,
            self.files,
            self.blobs,
            self.search,
            clock=lambda: self.clock[0],
        )

    def token(self, key: str = "a|b") -> str:
        choices = self.panel.search("cover", key, "A", "B", "a b")["choices"]
        return cast("list[dict[str, str]]", choices)[0]["token"]

    def rows(self, view: View = "fixed") -> list[dict[str, object]]:
        listing = self.panel.listing(view, "", None)
        return cast("list[dict[str, object]]", listing["rows"])

    def drain(self) -> None:
        while self.service.run_once():
            pass

    def close(self) -> None:
        self.settings.close()


def place(row: dict[str, object], which: str) -> dict[str, object]:
    return cast("dict[str, object]", row[which])


def test_pick_sets_the_fix_and_fetches_it(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    made = Panel(tmp_path)
    made.store.record_heard("owr", [make_track("A", "B", 900_000)])
    token = made.token()
    with caplog.at_level(logging.INFO):
        fix = made.panel.pick(token)
    assert (fix.key, fix.value, fix.source) == ("a|b", LINK, "deezer")
    assert made.fixes.get("a|b") == fix
    assert place(made.rows()[0], "cover")["state"] == "fetching"
    made.drain()
    row = made.rows()[0]
    assert row["cover"] == {
        "state": "fix",
        "reason": None,
        "match": fix.label,
        "at": 1_000.0,
        "image": f"{IMAGE_PATH}{name_for(LINK)}.jpg",
        "fix": {"label": fix.label, "source": "deezer"},
    }
    assert row["channels"] == ["owr"] and row["last_at"] == 900_000
    fields = [getattr(r, "fields", {}) for r in caplog.records if r.getMessage() == "cover_fix_set"]
    assert fields == [{"key": "a|b", "source": "deezer"}]
    made.close()


def test_a_stale_or_forged_pick_is_refused(tmp_path: Path) -> None:
    made = Panel(tmp_path)
    token = made.token()
    with pytest.raises(StaleCandidate):
        made.panel.pick(token + "x")
    made.clock[0] += 3601
    with pytest.raises(StaleCandidate):
        made.panel.pick(token)
    assert made.fixes.all() == []
    made.close()


def test_clear_goes_back_to_automatic(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    made = Panel(tmp_path)
    made.store.record_heard("owr", [make_track("A", "B", 900_000)])
    made.panel.pick(made.token())
    with caplog.at_level(logging.INFO):
        assert made.panel.clear("a|b") is True
    assert made.fixes.get("a|b") is None
    assert made.panel.clear("a|b") is False
    fields = [
        getattr(r, "fields", {}) for r in caplog.records if r.getMessage() == "cover_fix_cleared"
    ]
    assert fields == [{"key": "a|b"}]
    # The heard song is looked up again: a search, not a fetch of the old fix.
    assert place(made.rows("all")[0], "cover")["state"] == "looking"
    made.close()


def test_an_upload_is_stored_as_a_blob_and_copied_into_the_cover_store(tmp_path: Path) -> None:
    made = Panel(tmp_path)
    fix = made.panel.upload("a|b", "A", "B", COVER_JPG)
    assert (fix.key, fix.source, fix.artist, fix.title) == ("a|b", "upload", "A", "B")
    assert fix.value is not None and made.blobs.path(fix.value) is not None
    assert made.files.path_for(fix.value) is None
    made.drain()
    assert made.files.path_for(fix.value) is not None
    made.close()


def test_an_upload_keeps_no_camera_metadata(tmp_path: Path) -> None:
    made = Panel(tmp_path)
    fix = made.panel.upload("a|b", "A", "B", phone_jpeg())
    assert fix.value is not None
    blob = made.blobs.path(fix.value)
    assert blob is not None and GPS not in blob.read_bytes()
    made.drain()
    cover = made.files.path_for(fix.value)
    assert cover is not None and cover.read_bytes() == blob.read_bytes()
    made.close()


def test_an_upload_must_be_a_raster_cover_for_a_song(tmp_path: Path) -> None:
    made = Panel(tmp_path)
    with pytest.raises(NotACover):
        made.panel.upload("a|b", "A", "B", b"<svg xmlns='http://www.w3.org/2000/svg'/>")
    with pytest.raises(NotACover):
        made.panel.upload("a|b", "A", "B", b"\xff\xd8\xff" + b"\x00" * MAX_COVER)
    with pytest.raises(NotACover):
        made.panel.upload("a|b", "A", "B", b"\xff\xd8\xff\xe1\x00\x40Exif")
    with pytest.raises(ValueError):
        made.panel.upload("photo:a", "A", "", COVER_JPG)
    assert made.fixes.all() == []
    made.close()


def test_row_images_are_cover_store_files_only(tmp_path: Path) -> None:
    made = Panel(tmp_path)
    made.files.save(LINK, COVER_JPG)
    name = f"{name_for(LINK)}.jpg"
    assert made.panel.image(name) == (tmp_path / "covers" / name).resolve()
    assert made.panel.image("../t.db") is None
    made.close()


def test_the_list_says_when_it_cannot_be_read(tmp_path: Path) -> None:
    made = Panel(tmp_path)
    memory = CoverPanel(made.fixes, made.service, Store(None), made.files, made.blobs, made.search)
    listing = memory.listing("all", "", None)
    assert listing["available"] is False and listing["rows"] == []
    assert made.panel.listing("all", "", None)["available"] is True
    made.close()


class UnreadableStore(Store):
    def heard_songs(self, since_ms: int) -> list[HeardSong] | None:
        raise HeardUnreadable


def test_an_unreadable_list_shows_the_fixes_only(tmp_path: Path) -> None:
    made = Panel(tmp_path)
    made.panel.upload("a|b", "A", "B", COVER_JPG)
    store = UnreadableStore(tmp_path / "t.db")
    panel = CoverPanel(made.fixes, made.service, store, made.files, made.blobs, made.search)
    listing = panel.listing("all", "", None)
    assert (listing["available"], listing["readable"], listing["rows"]) == (True, False, [])
    fixed = panel.listing("fixed", "", None)
    assert [row["key"] for row in cast("list[dict[str, object]]", fixed["rows"])] == ["a|b"]
    assert made.panel.listing("all", "", None)["readable"] is True
    made.close()


def test_no_image_counts_per_station(tmp_path: Path) -> None:
    made = Panel(tmp_path)
    track = make_track("A", "B", 900_000)
    made.store.record_heard("owr", [track])
    made.store.put_cover(CoverDecision(track.key, "miss", None, "m", 1.0))
    assert made.panel.nothing_by_channel() == {"owr": 1}
    memory = CoverPanel(made.fixes, made.service, Store(None), made.files, made.blobs, made.search)
    assert memory.nothing_by_channel() is None
    store = UnreadableStore(tmp_path / "t.db")
    unreadable = CoverPanel(made.fixes, made.service, store, made.files, made.blobs, made.search)
    assert unreadable.nothing_by_channel() is None
    made.close()


def test_the_page_cursor_is_ms_and_key(tmp_path: Path) -> None:
    made = Panel(tmp_path)
    made.store.record_heard("owr", [make_track("A", f"Song {n}", 900_000 + n) for n in range(101)])
    listing = made.panel.listing("all", "", None)
    assert listing["next"] == f"900001:{make_track('A', 'Song 1').key}"
    assert listing["totals"] == {
        "songs": 101,
        "cover": 0,
        "photo": 0,
        "cover_missing": 0,
        "photo_missing": 0,
        "fixed": 0,
    }
    made.close()


def test_a_row_with_a_cover_names_the_photo_the_player_shows_behind_it(tmp_path: Path) -> None:
    made = Panel(tmp_path)
    photo = LINK.replace("c" * 32, "d" * 32)
    cover, artist = make_track("A", "B", 900_000), make_track("C", "D", 800_000)
    made.store.record_heard("owr", [cover, artist])
    made.store.put_cover(CoverDecision(cover.key, "cover", LINK, "deezer: A - B", 1.0))
    made.store.put_cover(CoverDecision(cover.photo_key, "artist", photo, "deezer artist: A", 1.0))
    made.store.put_cover(CoverDecision(artist.key, "artist", photo, "deezer artist: C", 1.0))
    made.files.save(LINK, COVER_JPG)
    made.files.save(photo, COVER_JPG)
    rows = {str(row["key"]): row for row in made.rows("all")}
    name = f"{name_for(photo)}.jpg"
    assert place(rows[cover.key], "photo")["image"] == IMAGE_PATH + name
    assert place(rows[artist.key], "photo")["image"] == IMAGE_PATH + name
    assert place(rows[artist.key], "cover")["image"] is None
    # The same image /now sends as artist_photo.
    assert (made.service.photo(cover) or "").split("?")[0].endswith(name)
    made.close()


def test_the_list_knows_what_the_stations_rules_call_no_song(tmp_path: Path) -> None:
    made = Panel(tmp_path)
    made.store.record_heard("owr", [make_track("AFROJACK", "Live from Tomorrowland", 900_000)])
    rules = {"owr": Rules(no_cover=re.compile("Live from"))}
    panel = CoverPanel(
        made.fixes,
        made.service,
        made.store,
        made.files,
        made.blobs,
        made.search,
        clock=lambda: made.clock[0],
        rules=lambda: rules,
    )
    (row,) = cast("list[dict[str, object]]", panel.listing("all", "", None)["rows"])
    assert place(row, "cover")["state"] == "not_song"
    made.close()


def test_details_are_looked_up_once_and_kept(tmp_path: Path) -> None:
    made = Panel(tmp_path)
    made.store.put_cover(CoverDecision("a|b", "cover", LINK, "deezer: A - B", 1.0))
    name = f"{name_for(LINK)}.jpg"
    first = made.panel.details(name)
    assert first is not None and first["answered"] is True
    assert cast("dict[str, object]", first["details"])["name"] == "X"
    asked = len(made.http.urls)
    assert made.panel.details(name) == first and len(made.http.urls) == asked


def test_details_of_a_fix_go_by_its_label(tmp_path: Path) -> None:
    made = Panel(tmp_path)
    made.panel.pick(made.token())
    answer = made.panel.details(f"{name_for(LINK)}.jpg")
    assert answer is not None and answer["details"] is not None


def test_an_upload_or_an_unknown_image_has_no_details(tmp_path: Path) -> None:
    made = Panel(tmp_path)
    fix = made.panel.upload("a|b", "A", "B", COVER_JPG)
    assert fix.value is not None
    assert made.panel.details(f"{name_for(fix.value)}.jpg") == {"details": None, "answered": True}
    assert made.panel.details("0" * 32 + ".jpg") is None
    assert made.http.urls == []


def test_a_row_says_what_each_image_was_matched_to(tmp_path: Path) -> None:
    made = Panel(tmp_path)
    track = make_track("A", "B", 900_000)
    made.store.record_heard("owr", [track])
    made.store.put_cover(CoverDecision(track.key, "cover", LINK, "deezer: A - B", 7.0))
    made.files.save(LINK, COVER_JPG)
    cover = place(made.rows("all")[0], "cover")
    assert (cover["match"], cover["at"]) == ("deezer: A - B", 7.0)
