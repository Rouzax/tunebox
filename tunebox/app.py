"""Wires the stored configuration, the running channels, the workers and the
HTTP server together."""

from __future__ import annotations

import logging
import os
import signal
import sys
import threading
import time
from collections.abc import Callable
from datetime import UTC, tzinfo
from pathlib import Path
from types import FrameType
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from tunebox import http
from tunebox.accounts import Accounts
from tunebox.admin import Admin
from tunebox.blobs import Blobs
from tunebox.bursts import Bursts
from tunebox.catalogs import CALL_DEADLINE_S, Catalogs
from tunebox.channel import Channel
from tunebox.config import ChannelConfig, ConfigError, ConfigState, load
from tunebox.coverfiles import MAX_COVER, CoverFiles
from tunebox.coverfix import CoverFixes
from tunebox.coverpanel import CoverPanel
from tunebox.covers import MATCH_RULES_SINCE, PHOTOS_SINCE, UNFOUND_SINCE, CoverService
from tunebox.coversearch import CoverSearch
from tunebox.disk import free_bytes
from tunebox.health import ITEM_PAUSE_S, RETRY_DELAY_S, START_DELAY_S, HealthChecks
from tunebox.logos import Logos, group_key
from tunebox.logs import add_file, configure, event
from tunebox.netguard import Guard
from tunebox.pin import Pin
from tunebox.playlog import PlayLog
from tunebox.rulecheck import stored_refusals
from tunebox.runtime import Runtime
from tunebox.server import TuneboxServer
from tunebox.settings import Settings, SettingsUnavailable, SettingsWriteError, StaleVersion
from tunebox.sources import build_source
from tunebox.store import HEARD_KEEP_MS, HeardUnreadable, Store
from tunebox.streamcheck import (
    HEALTH_PROBE_BYTES,
    PROBE_BYTES,
    PROBE_DEADLINE_S,
    StreamChecks,
    guarded_feed,
)
from tunebox.tracks import Rules, Track
from tunebox.usage import Usage
from tunebox.usagecore import FLUSH_S

log = logging.getLogger("tunebox")

DEFAULT_CONFIG = "/data/tunebox.toml"
WEB_DIR = Path(__file__).resolve().parent.parent / "web"
# Outside web/, so the player's static files can never serve the admin pages.
WEB_ADMIN_DIR = Path(__file__).resolve().parent.parent / "web_admin"


def main() -> int:
    try:
        configure(os.environ.get("LOG_LEVEL", "info"))
    except ValueError as error:
        print(f"tunebox: {error}", file=sys.stderr)
        return 2
    try:
        config = load(Path(os.environ.get("TUNEBOX_CONFIG", DEFAULT_CONFIG)))
    except ConfigError as error:
        print(f"tunebox: {error}", file=sys.stderr)
        return 2

    if config.server.log_file is not None:
        try:
            add_file(config.server.log_file)
        except OSError as error:
            # Logging is best-effort: the player matters more than its copy.
            event(
                log,
                logging.WARNING,
                "log_file_unavailable",
                path=str(config.server.log_file),
                error=str(error),
            )

    try:
        settings = open_settings(
            config.server.data_dir / "tunebox.db", config.state, config.admin.enabled
        )
    except (SettingsUnavailable, SettingsWriteError, StaleVersion, ConfigError) as error:
        event(log, logging.ERROR, "settings_unavailable", error=str(error))
        print(f"tunebox: {error}", file=sys.stderr)
        return 2

    def free_space() -> int | None:
        return free_bytes(config.server.data_dir)

    # Beside the logo cache, not in it: data/logos/ can be deleted, while an
    # upload has no other copy.
    blobs = Blobs(config.server.data_dir / "blobs", free_space=free_space)
    try:
        stored = settings.load()[0]
        for field, reason in stored_refusals(stored):
            event(log, logging.WARNING, "rule_refused", field=field, reason=reason)
        for row in stored.channels:
            logo = row.doc.get("logo")
            if isinstance(logo, str) and logo.startswith("blob:") and blobs.path(logo) is None:
                event(log, logging.WARNING, "logo_blob_missing", channel=row.id)
        # The group's key, never its name: a name is free text an admin typed.
        for name, image in stored.group_images.items():
            if image.startswith("blob:") and blobs.path(image) is None:
                event(
                    log, logging.WARNING, "logo_blob_missing", kind="group", group=group_key(name)
                )
        removed = blobs.tidy(settings.oldest_change(), settings.referenced_blobs)
        if removed is None:
            event(log, logging.DEBUG, "logo_blobs_kept", reason="database_young")
    except (SettingsUnavailable, SettingsWriteError) as error:
        event(log, logging.ERROR, "settings_unavailable", error=str(error))
        print(f"tunebox: {error}", file=sys.stderr)
        settings.close()
        return 2
    if removed:
        event(log, logging.INFO, "logo_blobs_collected", removed=removed)
    # Fixes apply with the panel off too; only the page and its routes need it.
    fixes = CoverFixes(settings)
    store = Store(config.server.data_dir / "tunebox.db")
    guard = Guard()
    cover_files = CoverFiles(config.server.data_dir / "covers", free=free_space)
    # One instance for the worker and the panel: a panel search takes its
    # turn in the same throttles.
    catalogs = _catalogs(guard, store.songs_by)
    covers = CoverService(
        store,
        catalogs.find,
        cover_files,
        lambda url: guard.get(url, max_bytes=MAX_COVER),
        find_photo=catalogs.artist_photo,
        fixes=fixes,
        blob_path=blobs.path,
        rules_since=MATCH_RULES_SINCE,
        unfound_since=UNFOUND_SINCE,
        photos_since=PHOTOS_SINCE,
    )
    logos = Logos(config.server.data_dir / "logos", guard.get, blobs)
    bursts = Bursts(guard.stream)

    def make_channel(channel: ChannelConfig, carry: Channel | None) -> Channel:
        return Channel(channel, build_source(channel.source, http.get), covers, store, carry=carry)

    runtime = Runtime(settings, make_channel, logos)
    # Both exist with the panel off too: a PIN switched on stays on.
    accounts = Accounts(settings)
    try:
        # Read (or made) now, so checking a PIN grant never touches the
        # database on the player's path, and a failure stops start-up here.
        accounts.server_key()
    except (SettingsUnavailable, SettingsWriteError) as error:
        event(log, logging.ERROR, "settings_unavailable", error=str(error))
        print(f"tunebox: {error}", file=sys.stderr)
        store.close()
        settings.close()
        return 2
    pin = Pin(settings, accounts.server_key)
    admin = None
    usage = None
    health = None
    if config.admin.enabled:
        zone = local_zone()
        usage = open_usage(config.server.data_dir / "usage.db", free_space, zone)
        admin_dir = Path(os.environ.get("TUNEBOX_WEB_ADMIN", str(WEB_ADMIN_DIR)))
        checks = StreamChecks(
            lambda url: guard.probe(url, PROBE_DEADLINE_S, PROBE_BYTES),
            guarded_feed(guard),
        )
        health = HealthChecks(
            lambda url: guard.probe(url, PROBE_DEADLINE_S, HEALTH_PROBE_BYTES),
            guarded_feed(guard),
            store,
            lambda: runtime.snapshot.channels,
            zone[0],
            pause_s=_knob("TUNEBOX_HEALTH_PAUSE_S", ITEM_PAUSE_S),
            start_delay_s=_knob("TUNEBOX_HEALTH_START_S", START_DELAY_S),
            retry_delay_s=_knob("TUNEBOX_HEALTH_RETRY_S", RETRY_DELAY_S),
        )

        def live_rules() -> dict[str, Rules]:
            return {i: c.config.rules for i, c in runtime.snapshot.channels.items()}

        cover_panel = CoverPanel(
            fixes,
            covers,
            store,
            cover_files,
            blobs,
            CoverSearch(catalogs, accounts.server_key),
            rules=live_rules,
        )
        admin = Admin(
            accounts,
            config.admin,
            admin_dir,
            checks=checks,
            settings=settings,
            pin=pin,
            blobs=blobs,
            logos=logos,
            free_space=free_space,
            usage=usage,
            covers=cover_panel,
            plays=PlayLog(store, live_rules),
            health=health,
            apply=runtime.apply,
            samples=lambda: [
                title
                for channel in runtime.snapshot.channels.values()
                for title in channel.recent_titles()
            ],
        )
    web_dir = Path(os.environ.get("TUNEBOX_WEB", str(WEB_DIR)))
    address = (config.server.host, config.server.port)
    try:
        server = TuneboxServer(
            address,
            lambda: runtime.snapshot,
            web_dir,
            pin,
            logos=logos,
            covers=cover_files,
            bursts=bursts,
            admin=admin,
            trusted=config.server.trusted_proxies,
            usage=usage,
        )
    except OSError as error:
        print(f"tunebox: cannot listen on {address[0]}:{address[1]}: {error}", file=sys.stderr)
        store.close()
        settings.close()
        return 2

    stop = threading.Event()
    received = StopSignal()
    signal.signal(signal.SIGTERM, received)
    signal.signal(signal.SIGINT, received)

    workers = [
        threading.Thread(target=covers.run_forever, args=(stop,), name="covers", daemon=True),
        threading.Thread(target=bursts.run_forever, args=(stop,), name="bursts", daemon=True),
        threading.Thread(target=logos.run_forever, args=(stop,), name="logos", daemon=True),
    ]
    runtime.apply()
    recheck_covers(covers, store)
    http_thread = threading.Thread(target=server.serve_forever, name="http", daemon=True)
    for thread in [*workers, http_thread]:
        thread.start()
    if usage is not None:
        # Not among the workers: shut_down joins it first, with its own share
        # of the deadline.
        usage.start(stop)
    if health is not None:
        health.start(stop)
    event(
        log,
        logging.INFO,
        "started",
        port=server.server_address[1],
        channels=list(runtime.snapshot.channels),
    )

    # serve_forever runs in its own thread because shutdown() must be called
    # from another one; the main thread only waits for a signal.
    received.wait()
    stop.set()
    shut_down(server, workers, store, runtime, settings, usage=usage, health=health)
    event(log, logging.INFO, "stopped")
    return 0


def recheck_covers(covers: CoverService, store: Store) -> None:
    """Looks once more for the songs the panel lists without a cover, after
    the matching rules changed. Best effort: without the list they are
    searched when they next play."""
    try:
        songs = store.heard_songs(round(time.time() * 1000) - HEARD_KEEP_MS)
    except HeardUnreadable:  # logged by the store
        return
    queued = covers.recheck(songs or [])
    if queued:
        event(log, logging.INFO, "cover_recheck_queued", songs=queued)


class StopSignal:
    """Records SIGTERM and SIGINT for the main thread. The handler only sets an
    attribute: Python runs it on the main thread at whatever point that thread
    is, possibly holding a lock (inside Event.wait, for instance), so a handler
    that takes a lock, as Event.set() does, can wait for its own thread forever."""

    def __init__(self) -> None:
        self.received = False

    def __call__(self, _signum: int, _frame: FrameType | None) -> None:
        self.received = True

    def wait(self, poll_s: float = 0.5) -> None:
        while not self.received:
            time.sleep(poll_s)


def _catalogs(guard: Guard, songs_by: Callable[[str], list[Track]]) -> Catalogs:
    """Catalogue calls go through the guard, which ends each one within
    CALL_DEADLINE_S. TUNEBOX_CATALOGS points Deezer and iTunes at one local
    server instead: a knob for the admin browser check, which has no
    network. The guard refuses a loopback server, so that path uses the
    plain client."""
    base = os.environ.get("TUNEBOX_CATALOGS")
    if not base:
        return Catalogs(lambda url: guard.get(url, deadline_s=CALL_DEADLINE_S), songs_by=songs_by)
    event(log, logging.WARNING, "catalogs_overridden", base=base)
    return Catalogs(
        http.get, deezer=f"{base}/deezer", itunes=f"{base}/itunes/search", songs_by=songs_by
    )


def local_zone() -> tuple[tzinfo, str]:
    """The container's TZ, for usage days and the daily health check; an
    unset or unknown zone is UTC. The event keeps its usage name, which
    existing log searches look for."""
    zone_name = os.environ.get("TZ") or "UTC"
    try:
        return ZoneInfo(zone_name), zone_name
    except ZoneInfoNotFoundError, ValueError:
        event(log, logging.WARNING, "usage_zone_unknown", zone=zone_name)
        return UTC, "UTC"


def _knob(name: str, default: float) -> float:
    """A timing knob for the admin browser check, which cannot wait out a
    whole health run, the start-up delay or the retry delay."""
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    event(log, logging.WARNING, "health_timing_overridden", knob=name, value=value)
    return value


def open_usage(path: Path, free_space: Callable[[], int | None], zone: tuple[tzinfo, str]) -> Usage:
    """Usage statistics count local days in zone, from local_zone."""
    try:
        # A knob for the admin browser check, which cannot wait a whole interval.
        flush_s = float(os.environ.get("TUNEBOX_USAGE_FLUSH_S", FLUSH_S))
    except ValueError:
        flush_s = FLUSH_S
    return Usage(path, zone=zone[0], zone_name=zone[1], free=free_space, flush_s=flush_s)


def open_settings(path: Path, state: ConfigState, panel: bool) -> Settings:
    """Opens the stored configuration. With the admin panel on, the panel is
    where stations change: tunebox.toml fills an empty database once and is
    ignored afterwards. With it off, the file stays the stations' source."""
    settings = Settings(path)
    try:
        if panel:
            version = settings.import_once(state)
            name = "config_imported"
        else:
            version = settings.adopt_file(state)
            name = "config_from_file"
    except BaseException:
        settings.close()
        raise
    if version is not None:
        event(log, logging.INFO, name, version=version, channels=len(state.channels))
    elif panel:
        ignored = _ignored_parts(state, settings.load()[0])
        if ignored:
            event(log, logging.WARNING, "config_file_ignored", parts=ignored)
    return settings


def _ignored_parts(file: ConfigState, stored: ConfigState) -> list[str]:
    """The parts of tunebox.toml that say something other than the
    database, which the panel's tunebox does not read."""
    parts = {
        "channels": (
            file.channels,
            (file.groups, file.channels, file.group_images),
            (stored.groups, stored.channels, stored.group_images),
        ),
        "defaults": (file.defaults, file.defaults, stored.defaults),
        "player": (file.player, file.player, stored.player),
    }
    return [name for name, (given, mine, theirs) in parts.items() if given and mine != theirs]


def shut_down(
    server: TuneboxServer,
    workers: list[threading.Thread],
    store: Store,
    runtime: Runtime,
    settings: Settings,
    usage: Usage | None = None,
    health: HealthChecks | None = None,
    timeout_s: float = 8.0,
) -> None:
    """Stops serving, lets the pollers and workers finish what they are
    doing, then closes the stores; closing them first would turn their last
    writes into errors."""
    server.shutdown()
    server.server_close()
    # One shared deadline, inside Docker's default 10 s stop grace. A thread
    # stuck in a slow fetch past it is a daemon thread and ends with the process.
    deadline = time.monotonic() + timeout_s
    if usage is not None:
        # Its final flush ends the open listening sessions; capped so a slow
        # disk still leaves the pollers their time.
        usage.stop_and_join(min(deadline, time.monotonic() + 3.0))
    runtime.stop_and_join(deadline)
    if health is not None:
        # Joined before the store closes, so the worker is never inside a
        # store call when its connection goes.
        health.stop_and_join(deadline)
    for worker in workers:
        worker.join(max(0.0, deadline - time.monotonic()))
    store.close()
    settings.close()
