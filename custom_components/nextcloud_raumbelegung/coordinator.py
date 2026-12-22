"""Regelmaessiger Abruf der Termine aus Nextcloud."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PASSWORD, CONF_URL, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .caldav import NextcloudAuthError, NextcloudClient, NextcloudError, RoomEvent
from .const import (
    CALENDAR_VALID,
    CONF_CALENDARS,
    DAYS_AHEAD,
    DAYS_BACK,
    DOMAIN,
    ROOM_MODEL,
    UPDATE_INTERVAL,
)

_LOGGER = logging.getLogger(__name__)
CACHE_VERSION = 1
CACHE_EVERY = timedelta(hours=1)  # unveraenderte Termine hoechstens so oft speichern (Zeitstempel)


@dataclass
class RoomData:
    """Ergebnis eines Abrufs."""

    events: list[RoomEvent] = field(default_factory=list)
    rooms: list[str] = field(default_factory=list)
    fetched: datetime | None = None  # Stand der Termine; None = noch nie gelesen


def events_to_json(events: list[RoomEvent]) -> list[dict[str, Any]]:
    return [{**asdict(e), "start": e.start.isoformat(), "end": e.end.isoformat()} for e in events]


def events_from_json(items: list[dict[str, Any]]) -> list[RoomEvent]:
    return [
        RoomEvent(**{**item, "start": datetime.fromisoformat(item["start"]), "end": datetime.fromisoformat(item["end"])})
        for item in items
    ]


@dataclass
class RuntimeData:
    """Laufzeitdaten eines Eintrags."""

    coordinator: RoomCoordinator
    # Einstellungen aus den Zahlen- und Schalter-Entitaeten:
    # (Raum oder None fuer global, Schluessel) -> Wert
    settings: dict[tuple[str | None, str], float] = field(default_factory=dict)
    # Zuletzt eingestellte Werte aus eigener Datei. Home Assistant vergisst den letzten
    # Zustand einer Entitaet nach 7 Tagen ohne sie (z. B. Integration nicht geladen);
    # die Automatik waere danach stillschweigend aus.
    saved: dict[str, float] = field(default_factory=dict)
    store: Any = None

    def publish(self, room: str | None, key: str, value: float) -> None:
        """Einstellung uebernehmen und sichern."""
        self.settings[(room, key)] = value
        name = f"{room or ''}|{key}"
        if self.saved.get(name) != value:
            self.saved[name] = value
            if self.store is not None:
                self.store.async_delay_save(lambda: dict(self.saved), 5)

    def saved_value(self, room: str | None, key: str) -> float | None:
        return self.saved.get(f"{room or ''}|{key}")
    controller: Any = None  # HeatingController, gesetzt in __init__.py


class RoomCoordinator(DataUpdateCoordinator[RoomData]):
    """Holt alle fuenf Minuten die Termine der gewaehlten Kalender."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        super().__init__(
            hass, _LOGGER, config_entry=entry, name=DOMAIN, update_interval=UPDATE_INTERVAL
        )
        self._client = NextcloudClient(
            async_get_clientsession(hass),
            entry.data[CONF_URL],
            entry.data[CONF_USERNAME],
            entry.data[CONF_PASSWORD],
        )
        self._calendars: list[dict[str, str]] = entry.data[CONF_CALENDARS]
        self._known_rooms: list[str] = []
        # Letzter erfolgreicher Abruf je Kalender: faellt einer kurz aus,
        # gelten fuer ihn die zuletzt gelesenen Termine weiter.
        self._last: dict[str, list[RoomEvent]] = {}
        self._last_at: dict[str, datetime] = {}
        self._failing: set[str] = set()
        # Letzter Stand auf der Platte: damit startet die Integration auch, wenn
        # Nextcloud nicht erreichbar ist (messen, lernen und anzeigen geht ohne Kalender)
        self._cache: Store = Store(hass, CACHE_VERSION, f"{DOMAIN}.{entry.entry_id}.termine")
        self._cached: tuple[list[RoomEvent], list[str]] | None = None
        self._cached_at: datetime | None = None

    @property
    def calendar_usable(self) -> bool:
        """Sind die Termine frisch genug, um danach zu heizen?"""
        fetched = self.data.fetched if self.data is not None else None
        return fetched is not None and dt_util.utcnow() - fetched <= CALENDAR_VALID

    @property
    def failing_calendars(self) -> list[str]:
        """Kalender, fuer die gerade ein aelterer Stand gilt."""
        return [c.get("name") or c["url"] for c in self._calendars if c["url"] in self._failing]

    async def async_start(self) -> bool:
        """Erster Abruf. Ohne Nextcloud: letzter Stand, sonst nur die bekannten Raeume.

        False, wenn beides fehlt (Neueinrichtung ohne Verbindung).
        """
        await self.async_refresh()
        if self.data is not None:
            return True
        cached = await self._async_read_cache()
        rooms = list(cached.rooms) if cached else []
        rooms += [room for room in self._registered_rooms() if room not in rooms]
        if not rooms:
            return False
        self._known_rooms = list(rooms)  # sonst fielen sie beim naechsten Abruf weg
        self.data = RoomData(cached.events if cached else [], rooms, cached.fetched if cached else None)
        _LOGGER.warning(
            "Nextcloud nicht erreichbar, starte ohne Kalender (%s Raeume, Termine vom %s)",
            len(rooms),
            self.data.fetched or "nie",
        )
        return True

    async def _async_read_cache(self) -> RoomData | None:
        try:
            stored = await self._cache.async_load()
            if not stored:
                return None
            return RoomData(
                events_from_json(stored["events"]), list(stored["rooms"]), datetime.fromisoformat(stored["fetched"])
            )
        except Exception as err:  # noqa: BLE001 - ein kaputter Stand darf den Start nicht verhindern
            _LOGGER.warning("Gespeicherte Termine nicht lesbar: %s", err)
            return None

    def _registered_rooms(self) -> list[str]:
        """Raeume, fuer die es schon Geraete gibt (Stand vor dem Update auf 0.8)."""
        registry = dr.async_get(self.hass)
        rooms = [
            device.name
            for device in dr.async_entries_for_config_entry(registry, self.config_entry.entry_id)
            if device.model == ROOM_MODEL and device.name
        ]
        return list(dict.fromkeys(rooms))

    async def _async_write_cache(self, data: RoomData) -> None:
        current = (data.events, data.rooms)
        if self._cached == current and self._cached_at and data.fetched - self._cached_at < CACHE_EVERY:
            return
        self._cached, self._cached_at = current, data.fetched
        try:
            await self._cache.async_save(
                {"events": events_to_json(data.events), "rooms": data.rooms, "fetched": data.fetched.isoformat()}
            )
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Termine nicht gespeichert: %s", err)

    def _oldest(self, now: datetime) -> datetime:
        """Stand des aeltesten Kalenders: faellt nur einer aus, darf das nicht unbemerkt bleiben."""
        return min((self._last_at.get(c["url"], now) for c in self._calendars), default=now)

    async def _async_update_data(self) -> RoomData:
        now = dt_util.utcnow()
        start = now - timedelta(days=DAYS_BACK)
        end = now + timedelta(days=DAYS_AHEAD)
        events: list[RoomEvent] = []
        for calendar in self._calendars:
            url, name = calendar["url"], calendar.get("name", "")
            try:
                fetched = await self._client.async_get_events(url, start, end, name)
            except NextcloudAuthError as err:
                raise UpdateFailed(str(err)) from err
            except NextcloudError as err:
                if url not in self._last:
                    # Noch nie gelesen: lieber gar nichts als eine Belegung ohne diesen Kalender
                    raise UpdateFailed(f"{name or url}: {err}") from err
                if url not in self._failing:
                    self._failing.add(url)
                    _LOGGER.warning("Kalender %s nicht lesbar, nutze den letzten Stand: %s", name or url, err)
                fetched = self._last[url]
            else:
                self._last[url] = fetched
                self._last_at[url] = now
                if url in self._failing:
                    self._failing.discard(url)
                    _LOGGER.info("Kalender %s wieder lesbar", name or url)
            events += fetched
        if self._failing and len(self._failing) == len(self._calendars):
            raise UpdateFailed("Kein Kalender lesbar")

        # Raumliste nur ergaenzen, nie kuerzen: einmal angelegte Sensoren bleiben.
        for room in await self._client.async_get_room_names():
            if room not in self._known_rooms:
                self._known_rooms.append(room)
        for event in events:
            for room in event.rooms:
                if room not in self._known_rooms:
                    self._known_rooms.append(room)

        events.sort(key=lambda event: event.start)
        data = RoomData(events=events, rooms=list(self._known_rooms), fetched=self._oldest(now))
        await self._async_write_cache(data)
        return data
