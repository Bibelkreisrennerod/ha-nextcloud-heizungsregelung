"""Heizungssteuerung: misst, lernt, plant und schaltet die Thermostate.

Ablauf je Takt (jede Minute):
 1. Zustand lesen: Termine, Raumtemperaturen, Sollwerte, Ventilstellungen,
    Aussen- und Vorlauftemperatur, Duty Cycle des Access Points.
 2. Alle 5 Minuten ein Messpunkt fuers Lernen (learning.py) und die
    geschaetzte Pufferreserve fortschreiben - auch bei ausgeschalteter
    Automatik, dann lernt die Steuerung aus dem Homematic-Profil.
 3. Planen (planning.py): nur wenn sich Termine oder Einstellungen aendern,
    alle 10 Minuten wird mit einem Simulationslauf geprueft, ob der Plan noch
    aufgeht. Die Rechnung laeuft ausserhalb der Ereignisschleife.
 4. Je Raum den Sollwert laut Plan bestimmen (Absenkung, Vorstufe, Komfort)
    und nur bei Abweichung senden.
 5. Aufheizvorgaenge protokollieren; Abweichung zur Vorhersage ergibt den
    Sicherheitsfaktor.

Solange die Automatik an ist, stehen die gesteuerten Heizgruppen im
Homematic-Modus "Manuell" (hvac_mode "heat"): das Homematic-Profil greift
dann nicht ein. Wird die Automatik ausgeschaltet, setzt die Steuerung die
Gruppen zurueck in den Automodus, und das bisherige Homematic-Profil gilt
sofort wieder. Faellt Home Assistant aus, bleibt der letzte Sollwert stehen.

Ohne Nextcloud laeuft alles ausser der Steuerung weiter (messen, lernen,
anzeigen, Kalibrierlauf). Gesteuert wird mit dem letzten Stand der Termine,
solange er frisch genug ist (CALENDAR_VALID); danach oder ohne Stand gehen die
Heizgruppen an ihr Homematic-Profil zurueck, bis der Kalender wieder da ist.

Stoerungen (problems): Haelt etwas die Steuerung davon ab zu arbeiten (Kalender,
Thermostate, nicht angenommene Befehle, Fehler oder Haenger im Takt), geht der
Binaersensor "Stoerung" an. Daran haengt die Benachrichtigung per E-Mail.
"""

from __future__ import annotations

import asyncio
from bisect import bisect_right
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import partial
import logging
import math
import os
from typing import Any, Callable

from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_call_later, async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import (
    BOILER_ALERT_AFTER,
    BOILER_INTERVAL,
    BOILER_NOMINAL_KW,
    CALIBRATION_FREE_HOURS,
    CALL_TIMEOUT,
    CALIBRATION_OTHERS_DROP,
    CALIBRATION_REST,
    CALIBRATION_WAIT,
    COMMAND_RETRY_WINDOW,
    CONF_DUTY_CYCLE_SENSOR,
    CONF_FLOW_SENSOR,
    CONF_OUTSIDE_SENSOR,
    CONF_STOKERCLOUD,
    CONF_ROOM_GROUPS,
    CONF_TARGET_RULES,
    DEFAULT_ROOM_GROUPS,
    PRIOR_PREHEAT_MIN,
    CONF_WEATHER,
    CONTROL_INTERVAL,
    DEFAULT_WEATHER,
    DOMAIN,
    DUTY_CYCLE_ALERT,
    DUTY_CYCLE_LIMIT,
    EARLY_MINUTES,
    FORECAST_INTERVAL,
    GLOBAL_DEFAULTS,
    HISTORY_LENGTH,
    MANUAL_HOLD_OUTSIDE_EVENT,
    MAX_COMMANDS_PER_HOUR,
    MIN_COMMAND_GAP,
    MISMATCH_ALERT_AFTER,
    PLAN_CHECK_INTERVAL,
    PLAN_MAX_AGE,
    REACHED_TOLERANCE,
    ROOM_DEFAULTS,
    SAMPLE_INTERVAL,
    SEND_ALERT_AFTER,
    SETPOINT_TOLERANCE,
    SOURCE_ALERT_AFTER,
    THERMOSTAT_ALERT_AFTER,
    TICK_ALERT_AFTER,
)
from .archive import RowArchive
from .history import ReplayResult, RoomSeries, Series, replay
from .ids import room_unique_id
from .homematic import HMIP_DOMAIN, SOURCE_WALL, climate_offsets, climate_sources
from .learning import COMPARE_MIN_DAYS, MODEL_VERSION, Learner, RoomSample, flow_share
from .physics import PlantParams, PlantState, RoomParams, plant_step, solo_minutes, tank_level, valve
from .planning import (
    PlanResult,
    RoomInput,
    RoomPlan,
    plan_heating,
    plan_signature,
    plan_still_valid,
    setpoint_at,
)
from .stokercloud import StokerCloudClient, StokerCloudError, StokerData
from .targets import EventTags, Rule, RuleError, Target, event_target, is_heating, parse_event_tags, parse_rules

_LOGGER = logging.getLogger(__name__)
STORE_VERSION = 1
SAMPLE_HOURS = SAMPLE_INTERVAL.total_seconds() / 3600
SAVE_EVERY = timedelta(minutes=30)  # nach normalen Messpunkten hoechstens so oft speichern
ARCHIVE_SAVE_EVERY = timedelta(hours=3)  # Messpunkt-Archiv (eigene Datei) so oft schreiben
# Speicherfuehler (Grad), ab dem der Puffer fuer die Pufferreserve als voll bzw. leer gilt. Das
# Lernen (physics.TANK_FULL) sieht schon bei 58 Grad etwas Mangel; in Ruhe steht er oft dort.
GAUGE_FULL = 55.0
GAUGE_EMPTY = 28.0
HISTORY_DAYS = 14  # so weit zurueck aus dem Recorder lernen (er haelt meist 10 Tage)
SOURCE_CONFIRM = 3  # Takte, bis ein anderer Fuehler als Wechsel gilt (Neuladen von Homematic IP)
BOOTSTRAP_DELAY = 120  # s nach dem Start, damit alle Entitaeten geladen sind


def signal_status(entry: ConfigEntry) -> str:
    """Signal: neuer Zustand der Steuerung liegt vor."""
    return f"{DOMAIN}_{entry.entry_id}_status"


def _float(hass: HomeAssistant, entity_id: str | None) -> float | None:
    if not entity_id:
        return None
    state = hass.states.get(entity_id)
    if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
        return None
    try:
        return float(state.state)
    except ValueError:
        return None


def _k(value: float | None) -> str:
    return "–" if value is None else f"{value:.2f} K".replace(".", ",")


def _room_key(name: str) -> str:
    """Vergleichsform fuer Raumnamen (Gross/klein, Umlaute, Klammern egal)."""
    text = name.casefold()
    for a, b in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss")):
        text = text.replace(a, b)
    return "".join(ch for ch in text if ch.isalnum())


def _local(moment: datetime | None) -> str | None:
    return dt_util.as_local(moment).isoformat(timespec="minutes") if moment else None


@dataclass
class Cycle:
    """Ein laufender Aufheizvorgang eines Raums."""

    event: str
    calendar: str
    event_start: datetime
    event_end: datetime
    deadline: datetime
    planned_start: datetime
    heat_start: datetime
    temp_start: float
    outside_start: float | None
    target: float
    predicted_minutes: float | None  # Dauer laut Modell ohne Sicherheitsfaktor
    lead_minutes: float
    counts: bool = True  # zaehlt fuer den Sicherheitsfaktor (nicht bei Handverstellung/Neustart)
    reached_at: datetime | None = None
    observed: bool = False  # Aufheizen durch das Homematic-Profil, nur beobachtet

    def record(self, reason: str) -> dict[str, Any]:
        heat_minutes = None
        late = None
        if self.reached_at is not None:
            heat_minutes = round((self.reached_at - self.heat_start).total_seconds() / 60)
            late = round((self.reached_at - self.deadline).total_seconds() / 60)
        if self.observed:
            late = None
        return {
            "termin": self.event,
            "kalender": self.calendar,
            "beginn": _local(self.event_start),
            "frist": None if self.observed else _local(self.deadline),
            "geplanter_start": _local(self.planned_start),
            "heizstart": _local(self.heat_start),
            "vorheizzeit_geplant": round(self.lead_minutes),
            "temp_start": round(self.temp_start, 1),
            "aussen_start": None if self.outside_start is None else round(self.outside_start, 1),
            "ziel": self.target,
            "erreicht_um": _local(self.reached_at),
            "aufheizdauer": heat_minutes,
            "vorhergesagt": None if self.predicted_minutes is None else round(self.predicted_minutes),
            "abweichung_frist": late,  # negativ = frueher warm als noetig
            "gewertet": self.counts,
            "abschluss": reason,
        }


@dataclass
class RoomState:
    """Laufzeitzustand eines Raums (nicht gespeichert)."""

    last_command: float | None = None
    last_command_at: datetime | None = None
    before_command: float | None = None  # Sollwert vor unserem letzten Befehl
    mode_command_at: datetime | None = None  # letztes Umschalten auf Manuell
    manual_until: datetime | None = None
    desired: float | None = None  # zuletzt gewuenschter Sollwert
    mode: str | None = None  # zuletzt bestimmte Betriebsart
    # Seit dem Start schon einen gueltigen Sollwert gelesen? Nach einem Neustart
    # kann Homematic IP noch einige Minuten "nicht verfuegbar" melden.
    seen: bool = False
    send_error: str | None = None  # letzter Befehl fehlgeschlagen
    release_at: datetime | None = None  # letzter Versuch der Rueckgabe ans Homematic-Profil
    cycle: Cycle | None = None
    status: dict[str, Any] = field(default_factory=dict)


def _clock(moment: datetime) -> str:
    return dt_util.as_local(moment).strftime("%d.%m. %H:%M")


@dataclass
class Calibration:
    """Ein angeforderter Kalibrierlauf."""

    rooms: list[str]
    target: float
    others: float
    hours: float | None  # None: ohne Zeitgrenze, bis alle Raeume warm sind
    requested: datetime
    started: datetime | None = None
    reached: dict[str, datetime] = field(default_factory=dict)
    until: datetime | None = None  # spaetestes Ende (Uhrzeit mit Datum), auch waehrend des Wartens

    @property
    def running(self) -> bool:
        return self.started is not None

    def to_dict(self) -> dict[str, Any]:
        return {
            "rooms": self.rooms,
            "target": self.target,
            "others": self.others,
            "hours": self.hours,
            "requested": self.requested.isoformat(),
            "started": self.started.isoformat() if self.started else None,
            "reached": {room: at.isoformat() for room, at in self.reached.items()},
            "until": self.until.isoformat() if self.until else None,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Calibration:
        def parse(value: str | None) -> datetime | None:
            return dt_util.parse_datetime(value) if value else None

        return cls(
            rooms=list(data["rooms"]),
            target=float(data["target"]),
            others=float(data["others"]),
            hours=None if data.get("hours") is None else float(data["hours"]),
            requested=parse(data["requested"]),
            started=parse(data.get("started")),
            reached={room: parse(at) for room, at in (data.get("reached") or {}).items()},
            until=parse(data.get("until")),
        )

    def describe(self) -> dict[str, Any]:
        return {
            "raeume": self.rooms,
            "ziel": self.target,
            "andere_raeume": self.others,
            "hoechstens_stunden": self.hours,
            "spaetestens": _local(self.until),
            "angefordert": _local(self.requested),
            "gestartet": _local(self.started),
            "erreicht": {room: _local(at) for room, at in self.reached.items()},
        }


class HeatingController:
    """Steuert alle Raeume eines Eintrags."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, runtime: Any) -> None:
        self.hass = hass
        self.entry = entry
        self.runtime = runtime
        self._store: Store = Store(hass, STORE_VERSION, f"{DOMAIN}.{entry.entry_id}")
        self.learner = Learner()
        self.history: dict[str, list[dict[str, Any]]] = {}
        self.rooms: dict[str, RoomState] = {}
        self.status: dict[str, Any] = {}
        self.plan: PlanResult | None = None
        self.gauge: PlantState | None = None  # geschaetzte Pufferreserve
        self.calibration: Calibration | None = None
        # abgeschlossene Kalibrierlaeufe [[Start ISO, Ende ISO], ...], damit das
        # Lernen aus der Historie sie wieder als Kalibrierlauf werten kann
        self.calibration_log: list[list[str]] = []
        self._inputs: dict[str, RoomInput] = {}
        self._plan_signature: tuple | None = None
        self._plan_at: datetime | None = None
        self._plan_checked_at: datetime | None = None
        self._force_plan = True
        self._sample_at: datetime | None = None
        self._forecast: list[tuple[datetime, float]] = []
        self._forecast_at: datetime | None = None
        self._source_failed_since: datetime | None = None
        self._first_tick = True
        self._rules: list[Rule] = []
        try:
            self._rules = parse_rules(entry.options.get(CONF_TARGET_RULES))
        except RuleError as err:  # im Optionsdialog geprueft, hier nur zur Sicherheit
            _LOGGER.warning("Regel fuer Zieltemperatur nicht lesbar (Zeile %s: %s, %s)", *err.args)
        self._hint_notified: set[tuple[str, str, str]] = set()  # (Terminbeginn, Titel, Hinweis)
        name = (entry.options.get(CONF_STOKERCLOUD) or "").strip()
        self._boiler_client = (
            StokerCloudClient(async_get_clientsession(hass), name) if name else None
        )
        self.boiler: StokerData | None = None
        self._boiler_at: datetime | None = None
        self._boiler_error: str | None = None
        self._unsub: Callable[[], None] | None = None
        self._unsub_stop: Callable[[], None] | None = None
        self._lock = asyncio.Lock()
        self._sent: list[datetime] = []  # eigene Befehle der letzten Stunde
        self._bootstrapped = False  # schon einmal aus der Historie gelernt
        # nachgetragener Offset-Verlauf je Raum: [[ISO-Zeit, Offset K], ...] fuer
        # Zeiten, die der Recorder nicht kennt (vor dem Offset-Sensor)
        self.offset_log: dict[str, list[list]] = {}
        self._learning_history = False  # Live-Messung pausiert (Historie wird gelesen)
        self._history_running = False
        self._relearn = False  # nach Modellaenderung einmal neu aus der Historie lernen
        self._saved_at: datetime | None = None
        self._archive_saved_at: datetime | None = None
        self._archive_lock = asyncio.Lock()
        self._compare_running = False
        self._compare_tried_at: datetime | None = None
        self._fit_running = False
        self._fit_tried_at: datetime | None = None  # letzter Versuch (nach Fehlschlag nicht jede 5 min)
        self._unsub_bootstrap: Callable[[], None] | None = None
        self._late_notified: dict[str, datetime] = {}  # Raum -> gemeldete Uhrzeit "warm um"
        self._area_map: dict[tuple[str, str], list[str]] = {}  # (Bereich, Domain) -> Entitaeten, je Takt
        # Fuehler je Raum (homematic.group_source); None = noch nie gelesen
        self.sensor_sources: dict[str, str] = {}
        self._source_pending: dict[str, tuple[str, datetime, int]] = {}  # (Fuehler, zuerst gesehen, Takte)
        self._calendar_ok: bool | None = None  # letzter Takt: Termine frisch genug?
        self._handover: set[str] = set()  # Raeume, die noch ans Homematic-Profil zurueckgehen
        self.problems: dict[str, str] = {}  # aktuelle Stoerungen (Schluessel -> Satz)
        self.problem_since: datetime | None = None
        self.checked = False  # schon einmal geprueft (vorher ist der Sensor unbekannt)
        self._watching: dict[str, datetime] = {}  # Zustand seit wann (noch keine Stoerung)
        self._duty_entity: str | None = None
        self._duty_lookup_at: datetime | None = None

    # ------------------------------------------------------------ Lebenszyklus

    async def async_start(self) -> None:
        data = await self._store.async_load() or {}
        self.history = data.get("history", {})
        try:
            self.learner = Learner(data.get("learner"))
        except (TypeError, ValueError, KeyError) as err:
            _LOGGER.warning("Gelernte Werte nicht lesbar, beginne neu: %s", err)
            self.learner = Learner()
        await self._async_load_archive()
        self._bootstrapped = bool(data.get("bootstrapped"))
        self.offset_log = data.get("offset_log") or {}
        self.calibration_log = data.get("calibration_log") or []
        self.sensor_sources = data.get("sensor_sources") or {}
        if data.get("calibration"):
            # Ein Kalibrierlauf ueberlebt einen Neustart; sonst blieben seine
            # Sollwerte im Modus Manuell stehen.
            try:
                self.calibration = Calibration.from_dict(data["calibration"])
            except (KeyError, TypeError, ValueError):
                self.calibration = None
        self._unsub = async_track_time_interval(self.hass, self._async_tick, CONTROL_INTERVAL)
        self._unsub_stop = self.hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, self._async_on_shutdown)
        self._relearn = self._bootstrapped and self.learner.model_version < MODEL_VERSION
        if not self._bootstrapped or self._relearn:
            # Beim ersten Start aus der Historie lernen; bis dahin nicht live messen,
            # damit die Messpunkte in zeitlicher Reihenfolge ankommen. Nach einer
            # Aenderung am Modell (MODEL_VERSION) einmal neu aus der Historie lernen:
            # die alten Werte stammen aus einer anderen Rechnung.
            self._learning_history = True
            self._unsub_bootstrap = async_call_later(self.hass, BOOTSTRAP_DELAY, self._async_bootstrap)

    async def _async_bootstrap(self, _now: datetime) -> None:
        self._unsub_bootstrap = None
        try:
            await self.async_learn_from_history(reset=self._relearn)
            self._relearn = False
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Lernen aus der Historie fehlgeschlagen")
            self._learning_history = False

    async def async_stop(self) -> None:
        if self._unsub:
            self._unsub()
            self._unsub = None
        if self._unsub_bootstrap:
            self._unsub_bootstrap()
            self._unsub_bootstrap = None
        if self._unsub_stop:
            self._unsub_stop()
            self._unsub_stop = None
        await self._async_save_all()

    async def _async_on_shutdown(self, _event: Event) -> None:
        """Home Assistant faehrt herunter (Eintraege werden dabei nicht entladen)."""
        self._unsub_stop = None
        await self._async_save_all()

    async def _async_save_all(self) -> None:
        await self._store.async_save(self._data_to_store())
        await self._async_save_archive(force=True)

    # ------------------------------------------------------ Messpunkt-Archiv

    @property
    def _archive_path(self) -> str:
        return self.hass.config.path(".storage", f"{DOMAIN}.{self.entry.entry_id}.messpunkte.gz")

    async def _async_load_archive(self) -> None:
        """Archiv der Messpunkte lesen (fehlt es, bleibt das aus den gelernten Werten)."""
        path = self._archive_path

        def load() -> RowArchive | None:
            if not os.path.exists(path):
                return None
            with open(path, "rb") as file:
                return RowArchive.from_bytes(file.read())

        try:
            archive = await self.hass.async_add_executor_job(load)
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Messpunkt-Archiv nicht lesbar, beginne neu: %s", err)
            return
        if archive is not None:
            self.learner.attach_archive(archive)
        _LOGGER.debug("Messpunkt-Archiv: %s Messpunkte, %.1f Tage", len(self.learner.archive), self.learner.archive.days())

    async def _async_save_archive(self, force: bool = False) -> None:
        """Archiv schreiben, wenn es sich geaendert hat (alle ARCHIVE_SAVE_EVERY)."""
        archive = self.learner.archive
        now = dt_util.utcnow()
        if not archive.changed:
            return
        if not force and self._archive_saved_at is not None and now - self._archive_saved_at < ARCHIVE_SAVE_EVERY:
            return
        if self._archive_lock.locked():
            return
        self._archive_saved_at = now
        path = self._archive_path

        def write() -> None:
            blob = archive.to_bytes()
            os.makedirs(os.path.dirname(path), exist_ok=True)
            temp = path + ".tmp"
            with open(temp, "wb") as file:
                file.write(blob)
            os.replace(temp, path)

        async with self._archive_lock:
            try:
                await self.hass.async_add_executor_job(write)
            except OSError as err:
                archive.changed = True
                _LOGGER.warning("Messpunkt-Archiv nicht gespeichert: %s", err)

    def _data_to_store(self) -> dict[str, Any]:
        return {
            "history": self.history,
            "learner": self.learner.to_dict(),
            "bootstrapped": self._bootstrapped,
            "offset_log": self.offset_log,
            "calibration": self.calibration.to_dict() if self.calibration else None,
            "calibration_log": self.calibration_log,
            "sensor_sources": self.sensor_sources,
        }

    def _save(self, urgent: bool = True) -> None:
        """Speichern (verzoegert). Seit 0.7 haelt der Lerner bis 10 Tage
        Messpunkte (etwa 1 MB): nach einem normalen Messpunkt nur alle
        SAVE_EVERY, damit nicht alle 5 Minuten die ganze Datei geschrieben wird."""
        now = dt_util.utcnow()
        if not urgent and self._saved_at is not None and now - self._saved_at < SAVE_EVERY:
            return
        self._saved_at = now
        self._store.async_delay_save(self._data_to_store, 60)

    # ------------------------------------------------------------ Einstellungen

    def setting(self, room: str | None, key: str) -> float:
        default = ROOM_DEFAULTS.get(key) if room is not None else GLOBAL_DEFAULTS.get(key)
        return self.runtime.settings.get((room, key), default)

    def enabled(self, room: str | None) -> bool:
        # Ohne gespeicherten Schalterstand: global aus (nichts steuern, bis
        # jemand einschaltet), je Raum an.
        return bool(self.runtime.settings.get((room, "automatic"), 1.0 if room is not None else 0.0))

    def controlled(self, room: str) -> bool:
        return self.enabled(None) and self.enabled(room) and self.runtime.coordinator.calendar_usable

    def room_params(self, room: str) -> RoomParams:
        return self.learner.room_params(room, PRIOR_PREHEAT_MIN)

    def plant_params(self) -> PlantParams:
        nominal = self._boiler_nominal_kw()
        return self.learner.plant_params(PlantParams(p_max_kw=nominal))

    def plan_plant(self) -> PlantParams:
        """Wie plant_params, dazu gelernt aus nachgespielten Aufheizphasen (fuer Vorhersagen)."""
        return self.learner.plan_plant(PlantParams(p_max_kw=self._boiler_nominal_kw()))

    @callback
    def resume(self, room: str | None) -> None:
        """Automatik wieder an: vorhandene Sollwerte nicht als Handverstellung werten."""
        for name, state in self.rooms.items():
            if room is None or name == room:
                state.manual_until = None
                state.last_command = None
                state.before_command = None
                state.desired = None
                if state.cycle is not None:
                    state.cycle.counts = False
        self._first_tick = True
        self._force_plan = True

    async def async_suspend(self, room: str | None) -> None:
        """Automatik aus: Heizgruppen zurueck in den Automodus, das Homematic-Profil gilt sofort."""
        for name in list(self.rooms):
            if room is not None and name != room:
                continue
            if room is None and self.calibration is not None and self.calibration.running:
                continue  # der Kalibrierlauf laeuft auch ohne Automatik weiter
            await self._release(name, "Automatik aus")
        self._force_plan = True

    async def _call(self, domain: str, service: str, data: dict[str, Any], **kwargs: Any) -> Any:
        """Dienst aufrufen, hoechstens CALL_TIMEOUT lang (sonst stuende die ganze Steuerung)."""
        async with asyncio.timeout(CALL_TIMEOUT):
            return await self.hass.services.async_call(domain, service, data, **kwargs)

    async def _release(self, room: str, reason: str) -> bool:
        """Raum dem Homematic-Profil zurueckgeben. False: hat nicht geklappt, wird wiederholt."""
        state = self.rooms.setdefault(room, RoomState())
        state.release_at = dt_util.utcnow()
        done = True
        if state.cycle is not None and not state.cycle.observed:
            self._close_cycle(dt_util.utcnow(), room, state, reason)
        climates, _ = self._climates(room)
        # Nur Gruppen im Modus Manuell umschalten: jeder Befehl kostet Funkkontingent.
        states = {c: self.hass.states.get(c) for c in climates}
        manual = [c for c, current in states.items() if current is not None and current.state == "heat"]
        if any(s is None or s.state in (STATE_UNAVAILABLE, STATE_UNKNOWN) for s in states.values()):
            done = False  # gerade nicht erreichbar, bliebe sonst fuer immer auf "Manuell"
        if manual:
            try:
                await self._call(
                    "climate", "set_hvac_mode", {"entity_id": manual, "hvac_mode": "auto"}, blocking=True
                )
            except Exception as err:  # noqa: BLE001
                _LOGGER.warning("%s: Rueckgabe an das Homematic-Profil fehlgeschlagen: %r", room, err)
                done = False
        state.last_command = None
        state.before_command = None
        state.manual_until = None
        state.mode_command_at = None
        state.desired = None
        state.send_error = None
        if done:
            self._handover.discard(room)
        else:
            self._handover.add(room)
        return done

    @callback
    def request_update(self) -> None:
        """Nach Aenderung einer Einstellung sofort neu planen."""
        self._force_plan = True
        self.hass.async_create_task(self._async_tick(dt_util.utcnow()))

    # ------------------------------------------------------------ Kalibrierlauf

    def _calibration_rooms(self) -> list[str]:
        return self.calibration.rooms if self.calibration else []

    def calibration_rooms(self) -> list[str]:
        """Raeume, die fuer einen Kalibrierlauf waehlbar sind (mit Thermostat)."""
        data = self.runtime.coordinator.data
        return [room for room in (data.rooms if data else []) if self._climates(room)[0]]

    async def async_start_calibration(
        self,
        rooms: list[str],
        target: float | None,
        others: float | None,
        hours: float | None,
        until: datetime | None = None,
    ) -> None:
        """Kalibrierlauf anfordern; er beginnt, sobald seit 90 Minuten kein Raum heizt."""
        data = self.runtime.coordinator.data
        known = data.rooms if data else []
        unknown = [room for room in rooms if room not in known]
        if unknown:
            raise HomeAssistantError(f"Unbekannte Räume: {', '.join(unknown)}")
        if not rooms:
            raise HomeAssistantError("Bitte mindestens einen Raum angeben.")
        missing = [room for room in rooms if not self._climates(room)[0]]
        if missing:
            raise HomeAssistantError(f"Ohne Thermostat: {', '.join(missing)}")
        now = dt_util.utcnow()
        if until is not None and until <= now:
            raise HomeAssistantError(
                f"Das späteste Ende ({dt_util.as_local(until).strftime('%d.%m.%Y %H:%M')}) liegt in der Vergangenheit."
            )
        setback = self.setting(None, "setback")
        others = others if others is not None else setback - CALIBRATION_OTHERS_DROP
        # Ohne Zeitgrenze ist das Ende offen; frei sein muss mindestens die uebliche
        # Dauer. Dauert es laenger, endet der Lauf rechtzeitig vor dem naechsten
        # Termin (_calibration_blocked_by).
        # Spaetestes Ende des Laufs, danach muessen die Raeume fuer den naechsten
        # Termin noch aufheizen (die anderen Raeume stehen dann unter der Absenkung):
        # ein Termin am naechsten Morgen nach einem Lauf in der Nacht zaehlt mit.
        # Startpunkt: die anderen Raeume kuehlen waehrend des Laufs Richtung
        # "andere_raeume", in einigen Stunden aber selten mehr als 2 K unter die Absenkung
        follow = self._calibration_followup(known, max(others, setback - 2.0), now)
        end = now + CALIBRATION_WAIT + timedelta(hours=(hours or CALIBRATION_FREE_HOURS) + 1)
        horizon = (end if until is None else min(end, until)) + follow
        if not self.runtime.coordinator.calendar_usable:
            self._notify(
                "calibration_calendar",
                "Kalibrierlauf ohne Kalender",
                "Nextcloud ist nicht erreichbar. Ob Räume gebucht sind, konnte nicht geprüft werden.",
            )
        busy = sorted(
            {
                room
                for event in (data.events if data else [])
                if not event.all_day and event.start < horizon and event.end > now
                for room in event.rooms
            }
        )
        if busy:
            raise HomeAssistantError(
                "Bis " + dt_util.as_local(horizon).strftime("%d.%m. %H:%M")
                + " (Lauf und anschließendes Aufheizen) sind Räume gebucht: " + ", ".join(busy)
                + ". Kalibrierläufe bitte nur an freien Tagen."
            )
        self.calibration = Calibration(
            rooms=list(rooms),
            target=target if target is not None else max(self.setting(r, "comfort") for r in rooms),
            others=others,
            hours=hours,
            requested=now,
            until=until,
        )
        self._force_plan = True
        _LOGGER.info("Kalibrierlauf angefordert: %s", self.calibration.describe())
        self._save()
        await self._async_tick(now)

    def _calibration_followup(self, rooms: list[str], start_temp: float, now: datetime) -> timedelta:
        """Laengste Aufheizdauer nach einem Kalibrierlauf (mit Sicherheitszuschlag).

        Jeder Raum allein von start_temp auf seine Komforttemperatur bei der
        kaeltesten Aussentemperatur der naechsten 24 h; hoechstens 12 h.
        """
        ahead = [v for t, v in self._forecast if now <= t <= now + timedelta(hours=24)]
        outside = min(ahead) if ahead else (self._outside_now() or 0.0)
        plant = self.plan_plant()
        longest = 0.0
        for room in rooms:
            if not self._climates(room)[0]:
                continue
            comfort = self.setting(room, "comfort")
            if comfort <= start_temp:
                continue
            minutes = solo_minutes(
                self.room_params(room), plant, t_from=start_temp, t_to=comfort, outside=outside, limit=12 * 60
            )
            longest = max(longest, minutes * self.learner.safety(room) + EARLY_MINUTES)
        return timedelta(minutes=min(longest, 12 * 60))

    def _calibration_blocked_by(self, now: datetime) -> Any | None:
        """Termin, fuer den ein laufender Kalibrierlauf jetzt Platz machen muss (oder None)."""
        data = self.runtime.coordinator.data
        calibration = self.calibration
        if data is None or calibration is None:
            return None
        coming = [e for e in data.events if e.rooms and not e.all_day and e.end > now]
        if not coming:
            return None
        event = min(coming, key=lambda e: e.start)
        if event.start - now > timedelta(hours=13):
            return None  # Aufheizen danach dauert hoechstens 12 h
        start_temp = max(calibration.others, self.setting(None, "setback") - 2.0)
        return event if now + self._calibration_followup(data.rooms, start_temp, now) >= event.start else None

    async def async_stop_calibration(self, reason: str = "abgebrochen") -> None:
        calibration = self.calibration
        if calibration is None:
            return
        self.calibration = None
        if calibration.started is not None:
            self.calibration_log.append([calibration.started.isoformat(), dt_util.utcnow().isoformat()])
            del self.calibration_log[:-100]
        self._force_plan = True
        self._save()
        self._notify(
            "calibration",
            f"Kalibrierlauf {reason}",
            self._calibration_summary(calibration, reason),
        )
        # Raeume ohne Automatik wieder dem Homematic-Profil geben
        for room in list(self.rooms):
            if not self.controlled(room):
                await self._release(room, f"Kalibrierlauf {reason}")

    def _calibration_summary(self, calibration: Calibration, reason: str) -> str:
        lines = [f"Räume: {', '.join(calibration.rooms)}, Ziel {calibration.target:.1f} °C."]
        for room in calibration.rooms:
            at = calibration.reached.get(room)
            if at and calibration.started:
                minutes = round((at - calibration.started).total_seconds() / 60)
                lines.append(f"{room}: Ziel nach {minutes} min erreicht.")
            else:
                lines.append(f"{room}: Ziel nicht erreicht.")
        if reason == "beendet":
            lines.append(
                "Die Auswertung (Pufferreserve, Leistungsbedarf) folgt, sobald alle Ventile "
                "wieder zu sind; sie steht dann im Sensor „Kalibrierung“."
            )
        return "\n".join(lines)

    def _calibration_step(self, now: datetime, infos: dict[str, dict[str, Any]]) -> None:
        calibration = self.calibration
        if calibration is None:
            return
        over = calibration.until is not None and now >= calibration.until
        ended = f"abgebrochen (spätestes Ende {_clock(calibration.until)} erreicht)" if over else ""
        if not calibration.running:
            if over:
                self.hass.async_create_task(self.async_stop_calibration(ended))
            elif self.learner.quiet_for(now) >= CALIBRATION_REST:
                calibration.started = now
                self._save()
                _LOGGER.info("Kalibrierlauf gestartet")
            elif now - calibration.requested > CALIBRATION_WAIT:
                self.hass.async_create_task(self.async_stop_calibration("abgebrochen (keine Ruhephase)"))
            return
        for room in calibration.rooms:
            temp = infos.get(room, {}).get("temp")
            if room not in calibration.reached and temp is not None and temp >= calibration.target - REACHED_TOLERANCE:
                calibration.reached[room] = now
                self._save()
        if len(calibration.reached) == len(calibration.rooms):
            self.hass.async_create_task(self.async_stop_calibration("beendet"))
        elif over:
            self.hass.async_create_task(self.async_stop_calibration(ended))
        elif calibration.hours is not None and now - calibration.started > timedelta(hours=calibration.hours):
            self.hass.async_create_task(self.async_stop_calibration("abgebrochen (Zeit überschritten)"))
        elif (event := self._calibration_blocked_by(now)) is not None:
            self.hass.async_create_task(
                self.async_stop_calibration(f"abgebrochen (nächster Termin {_clock(event.start)})")
            )

    # ---------------------------------------------------------- Fuehlerwechsel

    def _update_sources(self, rooms: list[str], now: datetime) -> None:
        """Merken, welcher Fuehler je Raum misst, und einen Wechsel dem Lerner melden.

        Beim ersten Lesen (Update auf 0.8, Raum neu) ist der fruehere Fuehler
        unbekannt: gibt es ein Wandthermostat erst seit Kurzem in Home Assistant,
        wurde bis dahin am Heizkoerper gemessen.
        """
        for room in rooms:
            climates, _ = self._climates(room)
            found = list(climate_sources(self.hass, climates).values()) if climates else []
            if not found or None in found:
                continue
            source = "|".join(sorted(found))
            known = self.sensor_sources.get(room)
            if source == known:
                self._source_pending.pop(room, None)
                continue
            created = self._wall_created(source)
            archive = self.learner.archive
            if known is None:
                self.sensor_sources[room] = source
                if created is None or archive.first is None or created < archive.first + 86400:
                    self._save()
                    continue
                when = created
            else:
                pending = self._source_pending.get(room)
                seen, count = (pending[1], pending[2] + 1) if pending and pending[0] == source else (now, 1)
                if count < SOURCE_CONFIRM:
                    self._source_pending[room] = (source, seen, count)
                    continue
                self._source_pending.pop(room, None)
                self.sensor_sources[room] = source
                # Kam das Thermostat dazu, waehrend die Integration nicht mass: Anlagezeitpunkt
                when = created if created is not None and created > (archive.last or 0) else seen.timestamp()
            self.learner.register_sensor_change(room, when)
            self._force_plan = True
            self._save()
            at = dt_util.as_local(datetime.fromtimestamp(when, tz=dt_util.UTC)).strftime("%d.%m. %H:%M")
            _LOGGER.info("%s: anderer Temperaturfuehler seit %s (%s)", room, at, source)
            self._notify(
                f"sensor_{room}",
                f"{room}: neuer Temperaturfühler",
                f"Seit {at} misst in {room} "
                + ("ein Wandthermostat" if SOURCE_WALL in source else "das Heizkörperthermostat")
                + " die Raumtemperatur. Frühere Messwerte zählen weiter: Ruhephasen sofort, Heizvorgänge "
                "umgerechnet, sobald der neue Fühler mindestens 3 Stunden Heizen gemessen hat und das "
                "Umrechnen genauer ist. Ein Kalibrierlauf für diesen Raum liefert das am schnellsten.",
            )

    def _wall_created(self, source: str) -> float | None:
        """Seit wann Home Assistant das juengste Wandthermostat kennt (Sekunden)."""
        registry = dr.async_get(self.hass)
        times = []
        for part in source.split("|"):
            if not part.startswith(SOURCE_WALL):
                continue
            for device_id in part.removeprefix(SOURCE_WALL).split(","):
                device = registry.async_get_device(identifiers={(HMIP_DOMAIN, device_id)})
                created = getattr(device, "created_at", None)
                if created is not None:
                    times.append(created.timestamp())
        return max(times, default=None)

    # --------------------------------------------------------------- Eingaben

    def _climates(self, room: str) -> tuple[list[str], str | None]:
        """Thermostat-Gruppen im HA-Bereich mit dem Namen des Raums."""
        area = ar.async_get(self.hass).async_get_area_by_name(room)
        if area is None:
            return [], None
        return self._area_entities(area.id, "climate"), area.id

    def _area_entities(self, area_id: str, domain: str) -> list[str]:
        if not self._area_map:
            self._build_area_map()
        return self._area_map.get((area_id, domain), [])

    def _build_area_map(self) -> None:
        """Einmal je Takt: Klima- und Sensor-Entitaeten nach Bereich (eigener oder des Geraets)."""
        devices = dr.async_get(self.hass)
        result: dict[tuple[str, str], list[str]] = {}
        for entry in er.async_get(self.hass).entities.values():
            if entry.domain not in ("climate", "sensor") or entry.disabled_by is not None:
                continue
            area = entry.area_id
            if area is None and entry.device_id:
                device = devices.async_get(entry.device_id)
                area = device.area_id if device else None
            if area is not None:
                result.setdefault((area, entry.domain), []).append(entry.entity_id)
        for value in result.values():
            value.sort()
        self._area_map = result

    def _valve_sensors(self, area_id: str | None) -> list[str]:
        """Ventilstellungen (%) der Heizkoerperthermostate im Bereich."""
        if area_id is None:
            return []
        registry = er.async_get(self.hass)
        result = []
        for entity_id in self._area_entities(area_id, "sensor"):
            entry = registry.async_get(entity_id)
            if entry is None or entry.platform != "homematicip_cloud":
                continue
            state = self.hass.states.get(entity_id)
            unit = state.attributes.get("unit_of_measurement") if state else None
            device_class = state.attributes.get("device_class") if state else None
            if unit != "%" or device_class in ("humidity", "battery"):
                continue
            key = f"{entry.translation_key or ''} {entry.original_name or ''} {entity_id}".lower()
            if "valve" in key or "ventil" in key or entity_id.endswith("_heizen"):
                result.append(entity_id)
        return result

    def _room_reading(self, climates: list[str]) -> tuple[float | None, float | None, float | None]:
        """(Raumtemperatur, aktueller Sollwert, Offset) gemittelt ueber die Thermostat-Gruppen.

        Offset: am Thermostat eingestellte Temperaturverschiebung, None wenn er
        sich nicht fuer alle Gruppen lesen laesst, die eine Temperatur liefern.
        """
        temps, targets, offsets = [], [], []
        known = climate_offsets(self.hass, climates) if climates else {}
        for entity_id in climates:
            state = self.hass.states.get(entity_id)
            if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
                continue
            current = state.attributes.get("current_temperature")
            target = state.attributes.get("temperature")
            if isinstance(current, (int, float)):
                temps.append(float(current))
                offsets.append(known.get(entity_id))
            if isinstance(target, (int, float)):
                targets.append(float(target))
        temp = sum(temps) / len(temps) if temps else None
        target = sum(targets) / len(targets) if targets else None
        offset = sum(offsets) / len(offsets) if offsets and None not in offsets else None
        return temp, target, offset

    def _valve_reading(
        self, room: str, sensors: list[str], target: float | None, temp: float | None
    ) -> float | None:
        """Mittlere Ventilstellung 0..1; ohne Sensoren aus Soll/Ist und Kennlinie geschaetzt."""
        values = [v for v in (_float(self.hass, s) for s in sensors) if v is not None]
        if values:
            return min(max(sum(values) / len(values) / 100.0, 0.0), 1.0)
        if target is None or temp is None:
            return None
        return valve(target, temp, self.learner.curve(room))

    def _outside_now(self) -> float | None:
        value = _float(self.hass, self.entry.options.get(CONF_OUTSIDE_SENSOR))
        if value is not None:
            return value
        weather = self.hass.states.get(self.entry.options.get(CONF_WEATHER, DEFAULT_WEATHER))
        if weather is not None:
            temp = weather.attributes.get("temperature")
            if isinstance(temp, (int, float)):
                return float(temp)
        return None

    async def _refresh_forecast(self, now: datetime) -> None:
        if self._forecast_at and now - self._forecast_at < FORECAST_INTERVAL:
            return
        self._forecast_at = now
        weather = self.entry.options.get(CONF_WEATHER, DEFAULT_WEATHER)
        if self.hass.states.get(weather) is None:
            return
        try:
            response = await self._call(
                "weather",
                "get_forecasts",
                {"type": "hourly"},
                target={"entity_id": weather},
                blocking=True,
                return_response=True,
            )
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("Wetterprognose nicht verfuegbar: %s", err)
            return
        points = []
        for item in (response or {}).get(weather, {}).get("forecast", []):
            moment = dt_util.parse_datetime(str(item.get("datetime", "")))
            temp = item.get("temperature")
            if moment is not None and isinstance(temp, (int, float)):
                points.append((dt_util.as_utc(moment), float(temp)))
        if points:
            self._forecast = sorted(points)

    def _outside_function(self, fallback: float) -> Callable[[datetime], float]:
        """Aussentemperatur zu einem Zeitpunkt laut Prognose (sonst der aktuelle Wert)."""
        points = list(self._forecast)
        times = [t for t, _ in points]
        cache: dict[datetime, float] = {}  # die Planung fragt dieselben Zeitpunkte oft ab

        def at(moment: datetime) -> float:
            value = cache.get(moment)
            if value is not None:
                return value
            if not points or moment < times[0] - timedelta(hours=1):
                value = fallback
            elif moment <= times[0]:
                value = points[0][1]
            elif moment > times[-1] + timedelta(hours=6):
                value = fallback  # Prognose reicht nicht so weit (z. B. seit Tagen nicht abrufbar)
            elif moment >= times[-1]:
                value = points[-1][1]
            else:
                index = bisect_right(times, moment)
                (t1, v1), (t2, v2) = points[index - 1], points[index]
                value = v1 + (v2 - v1) * ((moment - t1) / (t2 - t1))
            cache[moment] = value
            return value

        return at

    async def _refresh_boiler(self, now: datetime) -> None:
        """Kesselwerte aus StokerCloud lesen (nur lesend, alle 5 Minuten)."""
        if self._boiler_client is None:
            return
        if self._boiler_at and now - self._boiler_at < BOILER_INTERVAL:
            return
        self._boiler_at = now
        try:
            self.boiler = await self._boiler_client.async_read(now, dt_util.get_default_time_zone())
            self._boiler_error = None
        except StokerCloudError as err:
            self._boiler_error = str(err)
            _LOGGER.debug("StokerCloud: %s", err)
        boiler = self.boiler
        last = boiler.updated if boiler else None
        if self._boiler_error or (boiler is not None and boiler.stale):
            since = last or now
            if now - since >= BOILER_ALERT_AFTER or (self._boiler_error and boiler is None):
                self._notify(
                    "boiler",
                    "Kessel liefert keine Daten",
                    "StokerCloud meldet keine aktuellen Werte. Die Steuerung schätzt die "
                    "Pufferreserve ohne Vorlauftemperatur nur aus den Ventilstellungen.",
                )
        else:
            self._dismiss("boiler")

    def _boiler_fresh(self) -> StokerData | None:
        return self.boiler if self.boiler is not None and not self.boiler.stale else None

    def _boiler_nominal_kw(self) -> float:
        boiler = self.boiler
        if boiler is not None:
            item = boiler.values.get("8") or {}
            value = item.get("value")
            if isinstance(value, (int, float)) and 3 <= float(value) <= 500:
                return float(value)
        return BOILER_NOMINAL_KW

    def _boiler_kw(self) -> float | None:
        boiler = self._boiler_fresh()
        if boiler is None:
            return None
        if boiler.power_kw is not None:
            return boiler.power_kw
        if boiler.power is None:
            return None
        return boiler.power / 100.0 * self._boiler_nominal_kw()

    def _flow(self) -> float | None:
        """Vorlauf an den Heizkoerpern, nur von einem eigens gewaehlten Sensor.

        Die Kesseltemperatur aus StokerCloud ist kein Vorlauf: zwischen Kessel
        und Heizkoerpern liegen Puffer und Mischer, die Heizkreise laufen nicht
        ueber die Kesselsteuerung (Wetterfuehrung Zone 1/2 dort aus).
        """
        return _float(self.hass, self.entry.options.get(CONF_FLOW_SENSOR))

    def _boiler_fraction(self) -> float | None:
        """Kesselleistung als Anteil der Nennleistung (gemessene Energiezufuhr in den Puffer)."""
        kw = self._boiler_kw()
        if kw is None:
            return None
        return min(max(kw / self._boiler_nominal_kw(), 0.0), 1.5)

    def _tank(self) -> float | None:
        """Fuehler im Speicher (StokerCloud "Warmwasser"): zeigt, ob der Puffer noch Waerme hat."""
        boiler = self._boiler_fresh()
        return boiler.dhw if boiler is not None else None

    def _door_open(self, group: str | None) -> float:
        """Anteil der Zeit mit offenen Tueren in der Gruppe laut letzter Anpassung."""
        doors = (self.learner.fit_state or {}).get("doors") or {}
        value = (doors.get(group) or {}).get("offen_anteil") if group else None
        return float(value) if isinstance(value, (int, float)) else 1.0

    def room_groups(self) -> dict[str, str]:
        """Raum -> Gruppe der durch Tueren verbundenen Raeume (aus den Optionen)."""
        text = self.entry.options.get(CONF_ROOM_GROUPS)
        if text is None:
            text = DEFAULT_ROOM_GROUPS
        data = self.runtime.coordinator.data
        known = {_room_key(room): room for room in (data.rooms if data else self.rooms)}
        groups: dict[str, str] = {}
        for number, line in enumerate(text.splitlines(), start=1):
            members = [known[k] for k in (_room_key(x) for x in line.split(",")) if k in known]
            if len(members) >= 2:
                for room in members:
                    groups.setdefault(room, f"Gruppe {number}")
        return groups

    # ------------------------------------------------------------------ Takt

    async def _async_tick(self, _now: datetime) -> None:
        now = dt_util.utcnow()
        if self._lock.locked():  # ein Takt laeuft noch
            self._watch(now, "hang", "Die Steuerung hängt: ein Rechenschritt wird nicht fertig.", TICK_ALERT_AFTER)
            self._publish_problems(now)
            return
        try:
            async with self._lock:
                self._watch(now, "hang", None, TICK_ALERT_AFTER)
                await self._tick(now.replace(second=0, microsecond=0))
            self._watch(now, "tick", None, TICK_ALERT_AFTER)
        except Exception as err:  # noqa: BLE001
            _LOGGER.exception("Fehler im Steuerungstakt")
            self._watch(now, "tick", f"Fehler in der Steuerung: {err!r}", TICK_ALERT_AFTER)
        self._publish_problems(now)

    async def _tick(self, now: datetime) -> None:
        data = self.runtime.coordinator.data
        if data is None:
            return
        self._area_map = {}  # Zuordnung zu Bereichen in diesem Takt neu lesen
        await self._refresh_forecast(now)
        await self._refresh_boiler(now)
        self._check_sources(now)

        setback = self.setting(None, "setback")
        outside = self._outside_now()
        flow = self._flow()
        duty = self._duty_cycle()

        # ---- 1: Zustand je Raum
        infos: dict[str, dict[str, Any]] = {}
        tags = self._event_tags(data, now)
        for room in data.rooms:
            self.rooms.setdefault(room, RoomState())
            climates, area_id = self._climates(room)
            temp, target_now, offset = self._room_reading(climates)
            valve_sensors = self._valve_sensors(area_id)
            events = sorted(
                (e for e in data.events if room in e.rooms and not e.all_day and e.end > now),
                key=lambda e: e.start,
            )
            setting = self.setting(room, "comfort")
            targets = [
                event_target(room, e.summary, e.categories, setting, self._rules, tags[id(e)]) for e in events
            ]
            hints = ["; ".join(tags[id(e)].hints) for e in events]
            running = [t for e, t in zip(events, targets) if e.start <= now]
            following = next((t for e, t in zip(events, targets) if e.start > now), None)
            next_hint = next((h for e, h in zip(events, hints) if e.start > now), "")
            # Ziel jetzt: laufender Termin (bei mehreren der hoechste), sonst der naechste
            target = max(running, key=lambda t: t.value) if running else following or Target(setting, "Raum")
            infos[room] = {
                "climates": climates,
                "area": area_id,
                "temp": temp,
                "offset": offset,
                "target_now": target_now,
                "valve": self._valve_reading(room, valve_sensors, target_now, temp),
                "valve_count": len(valve_sensors),
                # Boost am Thermostat: Ventil fest offen (meist 80 %), Sollwert unveraendert
                "boost": any(
                    (s := self.hass.states.get(c)) is not None and s.attributes.get("preset_mode") == "boost"
                    for c in climates
                ),
                "comfort": target.value,
                "target": target,
                "next_target": following or target,
                "target_hint": next((h for e, h in zip(events, hints) if e.start <= now and h), "") or next_hint,
                "next_target_hint": next_hint,
                "targets": [t.value for t in targets],
                "events": events,
                "current": next((e for e in events if e.start <= now), None),
                "upcoming": next((e for e in events if e.start > now), None),
            }

        self._update_sources(list(data.rooms), now)
        await self._check_calendar()

        # ---- 2: Messpunkt fuers Lernen, Pufferreserve
        if not self._learning_history and (self._sample_at is None or now - self._sample_at >= SAMPLE_INTERVAL):
            self._sample_at = now
            await self._sample(now, infos, outside, flow)

        self._calibration_step(now, infos)

        # ---- 3: planen
        await self._update_plan(now, infos, setback, outside)

        # ---- 4: Sollwerte bestimmen und senden
        for room, info in infos.items():
            try:
                await self._steer(now, room, info, setback, outside, duty)
            except Exception as err:  # noqa: BLE001 - ein Raum darf die anderen nicht aufhalten
                _LOGGER.exception("%s: Fehler in der Steuerung", room)
                self._watch(now, f"room_{room}", f"{room}: Fehler in der Steuerung: {err!r}", TICK_ALERT_AFTER)
            else:
                self._watch(now, f"room_{room}", None, TICK_ALERT_AFTER)

        self._first_tick = False
        self.status = self._global_status(now, outside, flow, duty)
        self._check_problems(now, infos)

    async def _steer(
        self, now: datetime, room: str, info: dict[str, Any], setback: float, outside: float | None, duty: float | None
    ) -> None:
        """Sollwert eines Raums bestimmen und senden, Verlauf protokollieren."""
        state = self.rooms[room]
        mode, desired = self._desired(now, room, state, info, setback)
        info["mode"] = mode
        state.desired, state.mode = desired, mode
        if desired is not None and info["climates"]:
            await self._ensure_manual(now, room, state, info)
            await self._apply(now, room, state, info, desired, setback, duty)
        if mode == "aus" and info["climates"]:
            self._observe(now, room, state, info, setback, outside)
        else:
            self._track_cycle(now, room, state, info, desired, outside)
        state.status = self._room_status(room, state, info, desired)
        if info["target_now"] is not None and info["temp"] is not None:
            state.seen = True

    # ------------------------------------------------------------ Stoerungen

    def _watch(self, now: datetime, key: str, text: str | None, after: timedelta) -> None:
        """Zustand beobachten: haelt er laenger als 'after' an, gilt er als Stoerung (text None = in Ordnung)."""
        if text is None:
            self._watching.pop(key, None)
            self.problems.pop(key, None)
            return
        since = self._watching.setdefault(key, now)
        if now - since >= after:
            self.problems[key] = text

    def _check_problems(self, now: datetime, infos: dict[str, dict[str, Any]]) -> None:
        coordinator = self.runtime.coordinator
        text = None
        if not coordinator.last_update_success:
            text = f"Der Nextcloud-Kalender ist nicht erreichbar ({coordinator.last_exception}). " + (
                f"Geheizt wird nach dem Stand vom {_local(coordinator.data.fetched)}."
                if coordinator.calendar_usable
                else "Die Automatik kann nicht steuern, es gilt das Homematic-Profil."
            )
        elif coordinator.failing_calendars:
            text = "Nicht lesbar, es gilt ein älterer Stand: Kalender " + ", ".join(coordinator.failing_calendars) + "."
        self._watch(now, "calendar", text, SOURCE_ALERT_AFTER)
        for room, info in infos.items():
            state = self.rooms[room]
            used = bool(info["climates"]) and self.enabled(room)
            lost = used and (info["temp"] is None or info["target_now"] is None)
            self._watch(
                now, f"thermostat_{room}", f"{room}: Thermostat nicht erreichbar." if lost else None, THERMOSTAT_ALERT_AFTER
            )
            error = state.send_error
            if error is None and room in self._handover and not self.controlled(room):
                error = "Rückgabe an das Homematic-Profil klappt nicht"
            self._watch(now, f"send_{room}", f"{room}: {error}." if error else None, SEND_ALERT_AFTER)
            wrong = (
                used and not lost and not error and state.desired is not None and not info.get("boost")
                and abs(info["target_now"] - round(state.desired * 2) / 2) >= SETPOINT_TOLERANCE
            )
            self._watch(
                now,
                f"setpoint_{room}",
                f"{room}: Das Thermostat übernimmt den Sollwert {state.desired:.1f} °C nicht "
                f"(steht auf {info['target_now']:.1f} °C)." if wrong else None,
                MISMATCH_ALERT_AFTER,
            )

    def _publish_problems(self, now: datetime) -> None:
        self.checked = True
        if not self.problems:
            self.problem_since = None
        elif self.problem_since is None:
            self.problem_since = now
            _LOGGER.warning("Stoerung: %s", " ".join(self.problems.values()))
        async_dispatcher_send(self.hass, signal_status(self.entry))

    # ------------------------------------------------------- Messen und Lernen

    async def _sample(
        self, now: datetime, infos: dict[str, dict[str, Any]], outside: float | None, flow: float | None
    ) -> None:
        plant = self.plant_params()
        if self.gauge is None:
            self.gauge = PlantState(plant.e_buf)
        samples: dict[str, RoomSample] = {}
        prior: dict[str, float] = {}
        demand = 0.0
        for room, info in infos.items():
            if not info["climates"] or info["temp"] is None:
                continue
            stats = self.learner.room_stats(room)
            stats.valves = max(1, info["valve_count"])
            samples[room] = RoomSample(
                now,
                info["temp"],
                info["valve"],
                info["target_now"],
                measured=info["valve_count"] > 0,
                forced=info["boost"],
                offset=info.get("offset"),
            )
            prior[room] = PRIOR_PREHEAT_MIN
            demand += self.room_params(room).demand(info["valve"] or 0.0)
        # Pufferreserve fortschreiben (mit der gemessenen Kesselleistung, sonst
        # mit dem Kesselmodell); ein echter Vorlauf-Sensor korrigiert, wenn bekannt
        self.gauge.e = min(self.gauge.e, plant.e_buf)
        boiler = self._boiler_fraction()
        _, share = plant_step(demand, plant, self.gauge, SAMPLE_HOURS, boiler)
        measured = flow_share(flow, self.learner.flow_full)
        if measured is not None and measured < 0.95:
            self.gauge.e = min(self.gauge.e, 0.25 * plant.e_buf * measured)
        # Speicherfuehler: faellt er, ist der Puffer leer, egal was das Modell meint; ist er
        # heiss, hat der Puffer mindestens noch volle Versorgung (unteres Viertel, plant_step)
        tank = self._tank()
        level = tank_level(tank, GAUGE_FULL, GAUGE_EMPTY)
        if level is not None:
            edge = 0.25 * plant.e_buf
            self.gauge.e = max(self.gauge.e, edge) if level >= 1.0 else edge * level
        if not samples:
            return
        fraction = self.gauge.e / plant.e_buf if plant.e_buf > 0 else 0.0
        calibration = self.calibration is not None and self.calibration.running
        episodes = self.learner.plant.episodes
        await self.hass.async_add_executor_job(
            self.learner.add_sample,
            now,
            samples,
            outside,
            fraction,
            prior,
            plant,
            self._boiler_kw(),
            calibration,
            flow,
            share,
            boiler,
            tank,
        )
        if self.learner.plant.episodes != episodes:
            self._force_plan = True  # neue Parameter
            fit = self.learner.plant.last_fit or {}
            _LOGGER.info("Heizphase ausgewertet: %s", fit)
        retry = self._fit_tried_at is None or now - self._fit_tried_at >= timedelta(hours=1)
        if self.learner.fit_due(now) and not self._fit_running and retry:
            self.hass.async_create_task(self._async_fit(now, outside))
        elif (
            self.learner.compare_due(now)
            and not self._fit_running
            and not self._compare_running
            and (self._compare_tried_at is None or now - self._compare_tried_at >= timedelta(hours=6))
        ):
            self.hass.async_create_task(self.async_compare_windows(now, notify_always=False))
        self._save(urgent=False)
        self.hass.async_create_task(self._async_save_archive())

    def _fit_window(self) -> float:
        """Fenster der gemeinsamen Anpassung in Tagen (Einstellung)."""
        return self.setting(None, "fit_window")

    async def async_compare_windows(self, now: datetime | None = None, notify_always: bool = True) -> dict[str, Any] | None:
        """Fenstervergleich: Mit welcher Fensterlaenge sagt das Modell die letzten
        Tage am besten voraus? (Anpassung je Laenge ohne diese Tage, dann Pruefung
        an ihnen.) Ergebnis im Sensor "Modellanpassung", Attribut fenstervergleich."""
        if self._compare_running:
            raise HomeAssistantError("Der Fenstervergleich läuft bereits.")
        now = now or dt_util.utcnow()
        self._compare_running = True
        self._compare_tried_at = now
        learner = self.learner
        try:
            plant = PlantParams(p_max_kw=self._boiler_nominal_kw())
            prior = {room: PRIOR_PREHEAT_MIN for room in learner.rooms}
            data = learner.prepare_compare(now, plant, prior, self.room_groups())
            if data is None:
                if notify_always:
                    self._notify(
                        "compare",
                        "Fenstervergleich",
                        "Noch zu wenige Messpunkte: nötig sind mindestens "
                        f"{COMPARE_MIN_DAYS} Tage. Das Archiv hat {learner.archive.days():.1f} Tage.",
                    )
                return None
            state = await self.hass.async_add_executor_job(learner.run_compare, data, now)
            if learner is not self.learner:
                return None
            learner.compare_state = state
            self._save()
            best = state.get("bestes_fenster_tage")
            current = self._fit_window()
            lines = [
                f"{r['tage']:g} Tage: beim Heizen {_k(r['heizen_k'])}, ohne Heizen {_k(r['ohne_heizen_k'])}"
                for r in state.get("ergebnisse", [])
            ]
            _LOGGER.info("Fenstervergleich: %s", "; ".join(lines))
            # automatisch nur melden, wenn ein anderes Fenster deutlich passt
            if notify_always or (best is not None and abs(best - current) > 1):
                if best is None:
                    message = "Keine Anpassung möglich."
                else:
                    message = (
                        f"Geprüft an den letzten {state['pruefzeitraum_tage']} Tagen, mittlerer Fehler 2 h voraus:\n"
                        + "\n".join(lines)
                        + f"\n\nAm genauesten: {best:g} Tage. Eingestellt ist das Anpassungsfenster "
                        f"(Einstellung der Heizungssteuerung) auf {current:g} Tage."
                    )
                self._notify("compare", "Fenstervergleich", message)
            return state
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Fenstervergleich fehlgeschlagen")
            return None
        finally:
            self._compare_running = False

    async def _async_fit(self, now: datetime, outside: float | None) -> None:
        """Gemeinsame Anpassung im Hintergrund rechnen und uebernehmen."""
        if self._fit_running:
            return
        self._fit_running = True
        self._fit_tried_at = now
        learner = self.learner
        try:
            plant = PlantParams(p_max_kw=self._boiler_nominal_kw())
            prior = {room: PRIOR_PREHEAT_MIN for room in learner.rooms}
            data = learner.prepare_fit(now, plant, prior, self.room_groups(), days=self._fit_window())
            # Zuerst: wie gut hat das bisherige Modell die Stunden seither vorhergesagt?
            check = learner.prepare_unseen(now, plant, prior, self.room_groups(), days=self._fit_window())
            unseen = await self.hass.async_add_executor_job(learner.run_unseen, check)
            # Testlaeufe fuer die kaelteste Stunde der naechsten 24 h bewerten
            ahead = [v for t, v in self._forecast if now <= t <= now + timedelta(hours=24)]
            cold = min(ahead) if ahead else outside
            state = await self.hass.async_add_executor_job(learner.run_fit, data, now, plant, cold)
            if state is None or learner is not self.learner:
                return
            learner.apply_fit(state, unseen)
            self._force_plan = True
            self._save()
            _LOGGER.info(
                "Gemeinsame Anpassung: %s Messpunkte, Fehler %.2f K, empfohlener Testlauf %s",
                state["rows"],
                state["rms"],
                (state["experiments"] or [{}])[0].get("label"),
            )
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Gemeinsame Anpassung fehlgeschlagen")
        finally:
            self._fit_running = False

    # ------------------------------------------------- Lernen aus der Historie

    def _calibration_spans(self, now: datetime) -> list[tuple[datetime, datetime]]:
        """Zeitraeume der Kalibrierlaeufe (abgeschlossene und ein laufender)."""
        spans = []
        for started, ended in self.calibration_log:
            first, last = dt_util.parse_datetime(started), dt_util.parse_datetime(ended)
            if first is not None and last is not None:
                spans.append((dt_util.as_utc(first), dt_util.as_utc(last)))
        if self.calibration is not None and self.calibration.started is not None:
            spans.append((self.calibration.started, now))
        return spans

    def _offset_log_series(self, room: str) -> Series:
        result: Series = []
        for when, value in self.offset_log.get(room, []):
            moment = dt_util.parse_datetime(when)
            if moment is not None:
                result.append((dt_util.as_utc(moment), float(value)))
        return sorted(result)

    def set_offset_log(self, room: str, entries: list[tuple[datetime, float]]) -> None:
        """Offset-Verlauf eines Raums nachtragen (ersetzt den bisher nachgetragenen)."""
        known = {_room_key(name): name for name in self.rooms}
        name = known.get(_room_key(room))
        if name is None:
            raise HomeAssistantError(f"Raum „{room}“ ist nicht bekannt.")
        if entries:
            self.offset_log[name] = [
                [dt_util.as_utc(when).isoformat(), round(float(value), 2)] for when, value in sorted(entries)
            ]
        else:
            self.offset_log.pop(name, None)
        self._save()

    async def async_learn_from_history(self, reset: bool = True) -> ReplayResult | None:
        """Raumtemperaturen, Sollwerte und Ventile aus dem Recorder lesen und lernen.

        reset=True (Dienst): gelernte Raum- und Anlagenwerte verwerfen und neu
        aus der Historie lernen; Sicherheitsfaktoren aus dem Heizprotokoll
        bleiben erhalten. reset=False (erster Start): nur, wenn noch nichts
        gelernt ist.
        """
        from homeassistant.components.recorder import get_instance, history  # noqa: PLC0415

        if not reset and (self.learner.plant.episodes or any(
            stats.cool_windows or stats.heat_windows for stats in self.learner.rooms.values()
        )):
            self._bootstrapped = True
            self._learning_history = False
            self._save()
            return None
        if self._history_running:
            raise HomeAssistantError("Das Lernen aus der Historie läuft bereits.")
        self._history_running = True
        self._learning_history = True
        try:
            data = self.runtime.coordinator.data
            room_names = list(data.rooms) if data else list(self.rooms)
            end = dt_util.utcnow().replace(second=0, microsecond=0)
            start = end - timedelta(days=HISTORY_DAYS)
            sources: dict[str, tuple[list[str], list[str]]] = {}
            for room in room_names:
                climates, area_id = self._climates(room)
                if climates:
                    sources[room] = (climates, self._valve_sensors(area_id))
            outside_id = self.entry.options.get(CONF_OUTSIDE_SENSOR) or self.entry.options.get(
                CONF_WEATHER, DEFAULT_WEATHER
            )
            # nur ein echter Vorlauf-Sensor; die Kesseltemperatur ist kein Vorlauf
            flow_id = self.entry.options.get(CONF_FLOW_SENSOR)
            # Offset-Verlauf: eigener Sensor (ab 0.6.3), davor Attribut der Raumtemperatur (0.6.2)
            registry = er.async_get(self.hass)
            offset_ids: dict[str, tuple[str | None, str | None]] = {
                room: (
                    registry.async_get_entity_id("sensor", DOMAIN, room_unique_id(self.entry, room, "thermostat_offset")),
                    registry.async_get_entity_id("sensor", DOMAIN, room_unique_id(self.entry, room, "room_temperature")),
                )
                for room in sources
            }
            # Kesselleistung (eigener Sensor, Prozent der Nennleistung)
            boiler_id = registry.async_get_entity_id("sensor", DOMAIN, room_unique_id(self.entry, None, "boiler_power"))
            tank_id = registry.async_get_entity_id("sensor", DOMAIN, room_unique_id(self.entry, None, "boiler_dhw"))
            entity_ids = sorted(
                {e for climates, valves in sources.values() for e in climates + valves}
                | {e for e in (outside_id, flow_id, boiler_id, tank_id) if e}
                | {e for pair in offset_ids.values() for e in pair if e}
            )
            if not entity_ids:
                return None
            states = await get_instance(self.hass).async_add_executor_job(
                partial(
                    history.get_significant_states,
                    self.hass,
                    start,
                    end,
                    entity_ids=entity_ids,
                    include_start_time_state=True,
                    significant_changes_only=False,
                    minimal_response=False,
                    no_attributes=False,
                )
            )

            def series(entity_id: str | None, attribute: str | None = None) -> Series:
                result: Series = []
                for state in (states or {}).get(entity_id, []) if entity_id else []:
                    raw = state.attributes.get(attribute) if attribute else state.state
                    try:
                        value = float(raw)
                    except (TypeError, ValueError):
                        continue
                    result.append((state.last_updated, value))
                return result

            def boost_series(entity_id: str) -> Series:
                return [
                    (state.last_updated, 1.0 if state.attributes.get("preset_mode") == "boost" else 0.0)
                    for state in (states or {}).get(entity_id, [])
                ]

            rooms = {
                room: RoomSeries(
                    temps=[series(c, "current_temperature") for c in climates],
                    targets=[series(c, "temperature") for c in climates],
                    valves=[series(v) for v in valves],
                    boosts=[boost_series(c) for c in climates],
                    offsets=[
                        series(offset_ids[room][0]),
                        series(offset_ids[room][1], "thermostat_offset"),
                        self._offset_log_series(room),
                    ],
                )
                for room, (climates, valves) in sources.items()
            }
            outside = series(outside_id, None if outside_id.startswith("sensor.") else "temperature")
            flow = series(flow_id)
            # Kesselleistung: "unbekannt"/"nicht verfuegbar" als Luecke (NaN), sonst
            # gaelte der letzte Wert weiter; gleichbleibende Werte speichert der
            # Recorder nur einmal, deshalb kein kurzes Hoechstalter
            def with_gaps(entity_id: str | None) -> Series:
                result: Series = []
                for state in (states or {}).get(entity_id, []) if entity_id else []:
                    try:
                        result.append((state.last_updated, float(state.state)))
                    except (TypeError, ValueError):
                        result.append((state.last_updated, math.nan))
                return result

            fresh = Learner()
            old = self.learner
            self._update_sources(list(sources), end)
            fresh.sensor_changes = dict(old.sensor_changes)
            for room, (_climates, valves) in sources.items():
                fresh.room_stats(room).valves = max(1, len(valves))
            prior = {room: PRIOR_PREHEAT_MIN for room in sources}
            result = await self.hass.async_add_executor_job(
                replay,
                fresh,
                rooms,
                outside,
                flow,
                start,
                end,
                prior,
                PlantParams(p_max_kw=self._boiler_nominal_kw()),
                with_gaps(boiler_id),
                self._calibration_spans(end),
                with_gaps(tank_id),
            )
            # Sicherheitsfaktoren bleiben, ausser sie stammen noch vom frueheren Fuehler
            for room in sources:
                previous = old.rooms.get(room)
                if previous is not None and old.sensor_applied.get(room) == old.sensor_changes.get(room):
                    stats = fresh.room_stats(room)
                    stats.ratios, stats.cycles = list(previous.ratios), previous.cycles
            # Das Archiv der Messpunkte bleibt (es reicht weiter zurueck als der
            # Recorder); die gerade gelesenen Messpunkte fuellen nur Luecken
            fresh.attach_archive(old.archive)
            self.learner = fresh
            self.gauge = None
            self._sample_at = None
            self._bootstrapped = True
            self._force_plan = True
            if result.samples or len(fresh.archive):
                # alle Werte gemeinsam an die gelesene Historie anpassen
                await self._async_fit(end, None)
            self._save()
            await self._async_save_archive(force=True)
            cool = sum(s.cool_windows for s in fresh.rooms.values())
            heat = fresh.plant.episodes
            first = min((p[0][0] for r in rooms.values() for p in r.temps if p), default=None)
            if not result.samples:
                _LOGGER.info("Keine Historie zum Lernen gefunden")
                return result
            self._notify(
                "history",
                "Aus der Historie gelernt",
                f"Ausgewertet: {result.days:.1f} Tage"
                + (f" ab {dt_util.as_local(first).strftime('%d.%m. %H:%M')}" if first else "")
                + f", {cool} Auskühlfenster, {heat} Heizphasen. Die Werte stehen in den Sensoren der Räume.",
            )
            _LOGGER.info("Aus der Historie gelernt: %s Messpunkte, %s Heizphasen", result.samples, heat)
            return result
        finally:
            self._learning_history = False
            self._history_running = False

    # ------------------------------------------------------------ Planen

    def _plan_inputs(self, now: datetime, infos: dict[str, dict[str, Any]], setback: float) -> list[RoomInput]:
        inputs = []
        calibration_rooms = self._calibration_rooms()
        groups = self.room_groups()
        states = self.learner.room_states()
        for room, info in infos.items():
            if not info["climates"] or info["temp"] is None:
                continue
            state = self.rooms[room]
            hidden = states.get(room) or {}
            comfort = info["next_target"].value  # Ziel des Termins, fuer den geplant wird
            fixed = None
            calibration = self.calibration
            # gleiche Reihenfolge wie in _desired
            if calibration is not None and calibration.running and self.enabled(room):
                fixed = calibration.target if room in calibration_rooms else calibration.others
            elif not self.controlled(room):
                fixed = info["target_now"] if info["target_now"] is not None else setback
            elif calibration is not None:
                fixed = setback  # wartet auf die Ruhephase vor dem Kalibrierlauf
            elif state.manual_until is not None and state.manual_until > now:
                fixed = info["target_now"]
            # Laeuft das Aufheizen schon, wird es nicht wieder verschoben. Ist
            # der Raum schon warm und der Termin noch fern, darf der Plan ihn
            # wieder abkuehlen lassen (Auskuehlen kostet weniger als Halten).
            committed = None
            if fixed is None and info["current"] is None and info["upcoming"] is not None:
                committed = {"aufheizen": "main", "halten": "warm", "Vorstufe": "pre"}.get(state.mode or "")
                if not state.seen:
                    committed = self._committed_after_restart(info, comfort, setback)
            inputs.append(
                RoomInput(
                    name=room,
                    params=self.room_params(room),
                    temp=info["temp"],
                    comfort=comfort,
                    setback=setback,
                    priority=int(self.setting(room, "priority")),
                    safety=self.learner.safety(room),
                    events=[(e.start, e.end) for e in info["events"]],
                    targets=info["targets"],
                    fixed=fixed,
                    committed=committed,
                    valve=info["valve"],
                    group=groups.get(room),
                    door_open=self._door_open(groups.get(room)),
                    wall=hidden.get("wall"),
                    heat=hidden.get("heat"),
                    seen=hidden.get("seen"),
                )
            )
        return inputs

    def _committed_after_restart(self, info: dict[str, Any], comfort: float, setback: float) -> str | None:
        """Nach einem Neustart: stehen die Gruppen noch auf unserem Sollwert (Modus Manuell)?

        Die Steuerung sendet nur wenige Sollwerte: Komfort (Aufheizen, Halten),
        Komfort minus 3 K (Vorstufe), Absenkung und Absenkung minus 2 K (wartend).
        Daraus laesst sich ablesen, was vor dem Neustart lief. Im Automodus
        stammen die Sollwerte vom Homematic-Profil und zaehlen nicht.
        """
        target = info["target_now"]
        manual = all(
            (state := self.hass.states.get(c)) is not None and state.state == "heat" for c in info["climates"]
        )
        if target is None or not manual:
            return None
        if target >= comfort - SETPOINT_TOLERANCE:
            warm = info["temp"] is not None and info["temp"] >= comfort - REACHED_TOLERANCE
            return "warm" if warm else "main"
        if target > setback + SETPOINT_TOLERANCE:
            return "pre"
        return None

    async def _update_plan(
        self, now: datetime, infos: dict[str, dict[str, Any]], setback: float, outside: float | None
    ) -> None:
        inputs = self._plan_inputs(now, infos, setback)
        self._inputs = {i.name: i for i in inputs}
        plant = self.plan_plant()
        state = (self.gauge or PlantState(plant.e_buf)).copy()
        level = tank_level(self._tank())
        if plant.uptake and level is not None:  # Anfang wie beim Nachspielen: der Speicherfuehler
            state.e = plant.e_buf * level
        else:
            state.e = min(state.e, plant.e_buf)
        outside_at = self._outside_function(outside if outside is not None else 0.0)
        signature = (
            plan_signature(inputs, now),
            tuple((i.name, round(i.params.b, 1), round(i.params.w, 2), round(i.safety, 2)) for i in inputs),
            round(plant.e_buf, 2),
        )
        replan = (
            self._force_plan
            or self.plan is None
            or signature != self._plan_signature
            or self._plan_at is None
            or now - self._plan_at >= PLAN_MAX_AGE
        )
        if not replan and (self._plan_checked_at is None or now - self._plan_checked_at >= PLAN_CHECK_INTERVAL):
            self._plan_checked_at = now
            valid = await self.hass.async_add_executor_job(
                plan_still_valid, inputs, self.plan, plant, state, outside_at, now
            )
            replan = not valid
            if not valid:
                _LOGGER.debug("Plan geht nicht mehr auf, neu planen")
        if not replan:
            return
        self.plan = await self.hass.async_add_executor_job(plan_heating, inputs, plant, state, outside_at, now)
        self._plan_signature = signature
        self._plan_at = self._plan_checked_at = now
        self._force_plan = False
        for room, plan in self.plan.plans.items():
            if plan.late and self.controlled(room) and self.calibration is None:
                # Nur neu melden, wenn sich die erwartete Zeit um mehr als 15 min aendert
                previous = self._late_notified.get(room)
                reach = plan.reach or plan.deadline + timedelta(days=1)
                if previous is None or abs(reach - previous) > timedelta(minutes=15):
                    self._late_notified[room] = reach
                    self._notify(
                        f"plan_{room}",
                        f"{room} wird voraussichtlich nicht rechtzeitig warm",
                        f"Laut Plan ist {room} erst um {self._clock(plan.reach)} warm "
                        f"(Frist {self._clock(plan.deadline)}). Höhere Priorität anderer Räume oder "
                        "die Außentemperatur lassen nicht mehr zu.",
                    )
            elif self._late_notified.pop(room, None) is not None:
                self._dismiss(f"plan_{room}")

    def _event_tags(self, data: Any, now: datetime) -> dict[int, EventTags]:
        """Temperatur-Tags je Termin auswerten; Uebergangenes einmal je Termin melden."""
        known = list(data.rooms)
        result: dict[int, EventTags] = {}
        for event in data.events:
            if event.all_day or event.end <= now:
                continue
            parsed = parse_event_tags(event.categories, event.rooms, known)
            result[id(event)] = parsed
            for hint in parsed.hints:
                key = (event.start.isoformat(), event.summary, hint)
                if key in self._hint_notified:
                    continue
                self._hint_notified.add(key)
                self._notify(
                    f"target_{event.start:%Y%m%d%H%M}_{len(self._hint_notified)}",
                    "Temperatur-Tag übergangen",
                    f"„{event.summary}“ am {dt_util.as_local(event.start):%d.%m. %H:%M}: {hint}. "
                    "Bitte den Tag im Kalender korrigieren; bis dahin zählt er nicht.",
                )
        return result

    @staticmethod
    def _clock(moment: datetime | None) -> str:
        return dt_util.as_local(moment).strftime("%H:%M") if moment else "nie"

    def _room_plan(self, room: str) -> RoomPlan | None:
        if self.plan is None:
            return None
        return self.plan.plans.get(room)

    # --------------------------------------------------------- Entscheidungen

    def _desired(
        self, now: datetime, room: str, state: RoomState, info: dict[str, Any], setback: float
    ) -> tuple[str, float | None]:
        """(Betriebsart, gewuenschter Sollwert oder None = nicht eingreifen)."""
        if not info["climates"]:
            return "kein Thermostat", None
        calibration = self.calibration
        if calibration is not None and calibration.running and self.enabled(room):
            if room in calibration.rooms:
                return "Kalibrierung", calibration.target
            return "Kalibrierung (andere Räume)", calibration.others
        if not self.controlled(room):
            return "aus", None
        if calibration is not None:
            return "wartet auf Kalibrierung", setback
        if state.manual_until is not None:
            if state.manual_until > now:
                return "Handverstellung", None
            # Handverstellung abgelaufen: den verstellten Wert als bekannt
            # uebernehmen, damit er nicht erneut als Handverstellung gilt.
            state.manual_until = None
            state.last_command = info["target_now"]
            state.last_command_at = None
        comfort = info["comfort"]
        room_input = self._inputs.get(room)
        plan = self._room_plan(room)
        if info["current"] is not None:
            # Ziel des laufenden Termins; heizt der Plan schon fuer den naechsten, der hoehere Wert
            if room_input is not None and plan is not None and self.plan is not None:
                return "Termin", max(comfort, setpoint_at(room_input, plan, now, self.plan.idle))
            return "Termin", comfort
        if room_input is None or plan is None or self.plan is None:
            return "abgesenkt", setback
        desired = setpoint_at(room_input, plan, now, self.plan.idle)
        if desired >= comfort - SETPOINT_TOLERANCE:
            warm = info["temp"] is not None and info["temp"] >= comfort - REACHED_TOLERANCE
            return ("halten" if warm else "aufheizen"), desired
        if desired > setback + SETPOINT_TOLERANCE:
            return "Vorstufe", desired
        if desired < setback - SETPOINT_TOLERANCE:
            return "abgesenkt (Priorität)", desired
        return "abgesenkt", desired

    async def _ensure_manual(self, now: datetime, room: str, state: RoomState, info: dict[str, Any]) -> None:
        """Gesteuerte Heizgruppen in den Modus "Manuell" bringen (Profil greift nicht)."""
        auto = []
        for entity_id in info["climates"]:
            current = self.hass.states.get(entity_id)
            if current is not None and current.state not in ("heat", STATE_UNAVAILABLE, STATE_UNKNOWN):
                auto.append(entity_id)
        if not auto:
            return
        if state.mode_command_at is not None and now - state.mode_command_at < MIN_COMMAND_GAP:
            return
        state.mode_command_at = now
        try:
            await self._call(
                "climate", "set_hvac_mode", {"entity_id": auto, "hvac_mode": "heat"}, blocking=True
            )
            self._sent.append(now)
            state.send_error = None
            _LOGGER.info("%s: Heizgruppe auf Manuell gestellt", room)
        except Exception as err:  # noqa: BLE001
            state.send_error = "Umschalten auf Manuell klappt nicht"
            _LOGGER.warning("%s: Umschalten auf Manuell fehlgeschlagen: %r", room, err)

    async def _apply(
        self,
        now: datetime,
        room: str,
        state: RoomState,
        info: dict[str, Any],
        desired: float,
        setback: float,
        duty: float | None,
    ) -> None:
        """Sollwert senden, wenn noetig. Erkennt Handverstellungen."""
        desired = round(desired * 2) / 2  # Homematic kennt nur halbe Grad
        current = info["target_now"]
        if current is None or info.get("boost"):
            return  # waehrend eines Boosts nichts senden, er endet von selbst
        if abs(current - desired) < SETPOINT_TOLERANCE:
            if state.mode_command_at is None or now - state.mode_command_at >= MIN_COMMAND_GAP:
                state.send_error = None
            return
        ours = state.last_command is not None and abs(current - state.last_command) < SETPOINT_TOLERANCE
        profile_reset = abs(current - setback) < SETPOINT_TOLERANCE
        # Unser letzter Befehl ist (noch) nicht angekommen, z. B. weil der
        # Access Point kurz keine Cloud-Verbindung hatte: erneut senden.
        not_arrived = (
            state.before_command is not None
            and state.last_command_at is not None
            and now - state.last_command_at < COMMAND_RETRY_WINDOW
            and abs(current - state.before_command) < SETPOINT_TOLERANCE
        )
        calibrating = self.calibration is not None and self.calibration.running
        # Erster gueltiger Wert seit dem Start oder dem Wiedereinschalten: keine Handverstellung
        fresh = self._first_tick or not state.seen
        if not ours and not profile_reset and not not_arrived and not fresh and not calibrating:
            # Jemand hat am Thermostat oder in der App verstellt.
            event = info["current"] or (info["upcoming"] if info.get("mode") in ("aufheizen", "halten", "Vorstufe") else None)
            state.manual_until = event.end if event is not None else now + MANUAL_HOLD_OUTSIDE_EVENT
            if state.cycle is not None:
                state.cycle.counts = False
            self._force_plan = True
            _LOGGER.info("%s: Handverstellung auf %.1f, gilt bis %s", room, current, state.manual_until)
            return
        if state.last_command_at is not None and now - state.last_command_at < MIN_COMMAND_GAP:
            return
        if duty is not None and duty >= DUTY_CYCLE_LIMIT and desired < current:
            return  # Funkkontingent knapp: Absenken darf warten
        # Eigene Obergrenze, falls der Access Point keinen Duty Cycle meldet.
        self._sent = [t for t in self._sent if now - t < timedelta(hours=1)]
        if len(self._sent) >= MAX_COMMANDS_PER_HOUR and desired < current:
            return
        try:
            await self._call(
                "climate",
                "set_temperature",
                {"entity_id": info["climates"], "temperature": desired},
                blocking=True,
            )
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("%s: Sollwert %.1f nicht gesendet: %r", room, desired, err)
            state.send_error = "Der Sollwert lässt sich nicht senden"
            state.last_command_at = now  # in MIN_COMMAND_GAP erneut versuchen
            return
        self._sent.append(now)
        state.send_error = None
        state.before_command = current
        state.last_command = desired
        state.last_command_at = now
        _LOGGER.debug("%s: Sollwert %.1f gesendet (%s)", room, desired, info.get("mode"))

    def _duty_cycle(self) -> float | None:
        entity_id = self.entry.options.get(CONF_DUTY_CYCLE_SENSOR)
        if not entity_id:
            # Suche im Register hoechstens stuendlich
            now = dt_util.utcnow()
            if self._duty_lookup_at is None or now - self._duty_lookup_at >= timedelta(hours=1):
                self._duty_lookup_at = now
                self._duty_entity = next(
                    (
                        e.entity_id for e in er.async_get(self.hass).entities.values()
                        if e.platform == "homematicip_cloud"
                        and e.disabled_by is None
                        # Entitaets-ID ist uebersetzt ("..._tastverhaltnis"), Schluessel und ID nicht
                        and (
                            e.translation_key == "duty_cycle"
                            or str(e.unique_id).lower().endswith("duty_cycle")
                            or "duty_cycle" in e.entity_id
                        )
                    ),
                    None,
                )
            entity_id = self._duty_entity
        value = _float(self.hass, entity_id)
        if value is not None and value >= DUTY_CYCLE_ALERT:
            self._notify(
                "duty_cycle",
                "Funkkontingent knapp",
                f"Der Duty Cycle des Homematic Access Points liegt bei {value:.0f} %. "
                "Die Steuerung sendet nur noch Aufheiz-Befehle.",
            )
        elif value is not None:
            self._dismiss("duty_cycle")
        return value

    # ------------------------------------------------------- Protokoll

    def _track_cycle(
        self,
        now: datetime,
        room: str,
        state: RoomState,
        info: dict[str, Any],
        desired: float | None,
        outside: float | None,
    ) -> None:
        temp = info["temp"]
        comfort = info["comfort"]
        cycle = state.cycle
        heating = desired is not None and desired >= comfort - SETPOINT_TOLERANCE
        event = info["current"] or info["upcoming"]
        mode = info.get("mode")

        # Ende: Termin vorbei oder keine Komfortphase mehr
        if cycle is not None and (now >= cycle.event_end or (not heating and mode != "Handverstellung")):
            self._close_cycle(now, room, state, "Terminende" if now >= cycle.event_end else "abgebrochen")
            cycle = None

        # Beginn eines neuen Aufheizvorgangs
        if cycle is None and heating and temp is not None and event is not None and mode != "Kalibrierung":
            if temp < comfort - REACHED_TOLERANCE - 0.3:
                plan = self._room_plan(room)
                deadline = event.start - timedelta(minutes=EARLY_MINUTES)
                start = plan.heat_start() if plan and plan.heat_start() else now
                predicted = None
                if plan is not None and plan.reach_nominal is not None:
                    predicted = (plan.reach_nominal - max(start, plan.main or start)).total_seconds() / 60
                state.cycle = Cycle(
                    event=event.summary,
                    calendar=event.calendar,
                    event_start=event.start,
                    event_end=event.end,
                    deadline=deadline,
                    planned_start=start,
                    heat_start=now,
                    temp_start=temp,
                    outside_start=outside,
                    target=comfort,
                    predicted_minutes=predicted,
                    lead_minutes=(deadline - start).total_seconds() / 60,
                    counts=not self._first_tick and state.seen and state.manual_until is None,
                )
            cycle = state.cycle
        if cycle is None or temp is None:
            return

        # Ziel erreicht
        if cycle.reached_at is None and temp >= cycle.target - REACHED_TOLERANCE:
            cycle.reached_at = now
            minutes = (now - cycle.heat_start).total_seconds() / 60
            if cycle.counts and cycle.predicted_minutes:
                self.learner.add_ratio(room, minutes, cycle.predicted_minutes)
            self._save()
            if now > cycle.deadline + timedelta(minutes=5):
                late = round((now - cycle.deadline).total_seconds() / 60)
                self._notify(
                    f"late_{room}",
                    f"{room} zu spät warm",
                    f"{room} hat die Zieltemperatur für „{cycle.event}“ erst "
                    f"{late} min nach der Frist erreicht. Der Sicherheitszuschlag wird angepasst.",
                )

    def _observe(
        self,
        now: datetime,
        room: str,
        state: RoomState,
        info: dict[str, Any],
        setback: float,
        outside: float | None,
    ) -> None:
        """Automatik aus: Aufheizvorgaenge des Homematic-Profils protokollieren.

        Gelernt wird ohnehin aus den 5-Minuten-Messpunkten; hier entsteht nur
        der Eintrag im Heizprotokoll.
        """
        temp = info["temp"]
        target = info["target_now"]
        cycle = state.cycle
        if temp is None or target is None:
            return
        if cycle is not None and (
            not cycle.observed
            or abs(target - cycle.target) >= SETPOINT_TOLERANCE
            or now - cycle.heat_start > timedelta(hours=12)
        ):
            self._close_cycle(now, room, state, "beobachtet" if cycle.observed else "Automatik aus")
            cycle = None
        if cycle is None and target > setback + 0.5 and target - temp >= 1.5:
            state.cycle = cycle = Cycle(
                event="Homematic-Profil",
                calendar="",
                event_start=now,
                event_end=now + timedelta(hours=12),
                deadline=now,
                planned_start=now,
                heat_start=now,
                temp_start=temp,
                outside_start=outside,
                target=target,
                predicted_minutes=None,
                lead_minutes=0,
                counts=False,
                observed=True,
            )
        if cycle is not None and cycle.reached_at is None and temp >= cycle.target - REACHED_TOLERANCE:
            cycle.reached_at = now
            self._save()

    def _close_cycle(self, now: datetime, room: str, state: RoomState, reason: str) -> None:
        cycle = state.cycle
        state.cycle = None
        if cycle is None:
            return
        if cycle.reached_at is None and reason == "Terminende" and not cycle.observed:
            elapsed = (now - cycle.heat_start).total_seconds() / 60
            if cycle.counts and cycle.predicted_minutes and elapsed > cycle.predicted_minutes:
                self.learner.add_ratio(room, elapsed, cycle.predicted_minutes)
            self._notify(
                f"late_{room}",
                f"{room} nicht warm geworden",
                f"{room} hat die Zieltemperatur für „{cycle.event}“ bis zum Terminende nicht erreicht.",
            )
        history = self.history.setdefault(room, [])
        history.insert(0, cycle.record(reason))
        del history[HISTORY_LENGTH:]
        self._save()

    # ----------------------------------------------------------- Ausgaben

    def _room_status(self, room: str, state: RoomState, info: dict[str, Any], desired: float | None) -> dict[str, Any]:
        params = self.room_params(room)
        plant = self.plan_plant()
        plan = self._room_plan(room)
        stats = self.learner.room_stats(room)
        upcoming = info["upcoming"]
        lead = None
        if plan is not None and plan.deadline is not None and plan.heat_start() is not None:
            lead = (plan.deadline - plan.heat_start()).total_seconds() / 60
        # Bestfall: der Raum allein, voller Puffer, jetzige Aussentemperatur, ohne Zuschlag
        solo = None
        hidden = self.learner.room_states().get(room) or {}
        outside = self._outside_now()
        if info["temp"] is not None and outside is not None:
            solo = solo_minutes(
                params, plant, t_from=info["temp"], t_to=info["comfort"], outside=outside, limit=24 * 60,
                wall=hidden.get("wall"), heat=hidden.get("heat", 0.0), seen=hidden.get("seen"),
            )
        return {
            "solo": None if solo is None or solo >= 24 * 60 else round(solo),
            "mode": info.get("mode"),
            "demand": is_heating(desired, info["comfort"], self.setting(None, "setback")),
            "temp": info["temp"],
            "offset": info.get("offset"),
            "desired": desired,
            "valve": None if info["valve"] is None else round(info["valve"] * 100),
            "valve_count": info["valve_count"],
            "lead": lead,
            "planned_start": plan.heat_start() if plan else None,
            "pre_start": plan.pre if plan else None,
            "pre_level": plan.pre_level if plan else None,
            "main_start": plan.main if plan else None,
            "deadline": plan.deadline if plan else None,
            "reach": plan.reach if plan else None,
            "reach_nominal": plan.reach_nominal if plan else None,
            "planned_late": plan.late if plan else False,
            "next_event": upcoming.summary if upcoming else None,
            "target": info["target"].value,
            "target_source": info["target"].label(),
            "next_target": info["next_target"].value,
            "next_target_source": info["next_target"].label(),
            "target_hint": info["target_hint"],
            "next_target_hint": info["next_target_hint"],
            "next_start": upcoming.start if upcoming else None,
            "climates": info["climates"],
            "area": info["area"],
            "a": params.a,
            "b": params.b,
            "w": params.w,
            "d": params.d,
            "tau": params.tau,
            "c": params.c,
            "r": params.r,
            "m": params.m,
            "wall": hidden.get("wall"),
            "probe": params.probe if params.flow is not None else None,
            "probe_now": params.probe * hidden["seen"] if params.flow is not None and "seen" in hidden else None,
            "boost": info.get("boost", False),
            "sigma": self.learner.sigma(room),
            "curve": params.curve,
            "curve_points": self.learner.curve_points(room),
            "dead_events": stats.dead_events,
            "calibrated": self.learner.calibrated(room),
            "calibration_gaps": self.learner.calibration_gaps(room),
            "err_idle": stats.err_idle,
            "err_heat": stats.err_heat,
            "err_idle_n": stats.err_idle_n,
            "err_heat_n": stats.err_heat_n,
            "err_idle_unseen": stats.err_idle_unseen,
            "err_heat_unseen": stats.err_heat_unseen,
            "boiler_kw": plant.p_max_kw,
            "safety": self.learner.safety(room),
            "cool_windows": stats.cool_windows,
            # Grundlage der Aufheizrate: seit der gemeinsamen Anpassung die
            # Vorhersagen mit Heizen, nicht mehr nur die (oft verworfenen) Heizphasen
            "heat_windows": max(stats.heat_windows, stats.err_heat_n),
            "w_measured": stats.sw_w >= 0.8,
            "learned_cycles": stats.cycles,
            "manual_until": state.manual_until,
            "history": self.history.get(room, []),
        }

    def _replay_summary(self) -> dict[str, Any] | None:
        """Aufheizphasen im Modell gegen die Messung; "vorher_unbekannt" kannte das Modell noch nicht."""
        played = (self.learner.fit_state or {}).get("replay")
        if not played:
            return None

        def rows(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
            return [
                {
                    "beginn": _local(datetime.fromtimestamp(x["t"], tz=dt_util.UTC)),
                    "raum": x["room"],
                    "gemessen_min": x["real"],
                    "modell_min": x["model"],
                    "beobachtet_min": x["observed"],
                }
                for x in items[-40:]
            ]

        return {
            "phasen": played["phases"],
            "waermebedarf_faktor": played.get("load"),
            "puffer_kessel_stunden": played.get("e_buf"),
            "ventile_oeffnen_min": None if played.get("valve_lag") is None else round(60 * played["valve_lag"]),
            "abweichung": played.get("cost"),
            "abweichung_ohne": played.get("cost_before"),
            "dauern": rows(played.get("items") or []),
            "vorher_unbekannt": rows([x for item in self.learner.unseen for x in item.get("heatups") or []]),
        }

    def _compare_summary(self) -> dict[str, Any] | None:
        state = self.learner.compare_state
        if not state:
            return None
        return {
            "zeitpunkt": _local(datetime.fromtimestamp(state["time"], tz=dt_util.UTC)) if state.get("time") else None,
            "pruefzeitraum_tage": state.get("pruefzeitraum_tage"),
            "bestes_fenster_tage": state.get("bestes_fenster_tage"),
            "fenster": [
                {"tage": r["tage"], "heizen_k": r["heizen_k"], "ohne_heizen_k": r["ohne_heizen_k"]}
                for r in state.get("ergebnisse", [])
            ],
        }

    def _fit_summary(self) -> dict[str, Any] | None:
        fit = self.learner.fit_state
        if not fit:
            return None
        sigma = fit.get("sigma") or {}

        def percent(key: str) -> int | None:
            value = sigma.get(key)
            return None if value is None else round(100 * (math.exp(value) - 1))

        rooms = {}
        for room, error in (fit.get("rms_rooms") or {}).items():
            d = sigma.get(f"{room}|d")
            rooms[room] = {
                "fehler_k": error,
                "auskuehlrate_prozent": percent(f"{room}|a"),
                "aufheizrate_prozent": percent(f"{room}|b"),
                "totzeit_min": None if d is None else round(d * 60),
                "traegheit_prozent": percent(f"{room}|tau"),
                "leistungsbedarf_prozent": percent(f"{room}|w"),
                # Heizkoerper als Speicher: Durchfluss bei offenem Ventil (gross = schon wenig
                # Oeffnung heizt fast voll) und wie lange er abgesperrt nachwirkt
                "durchfluss_pro_h": (fit.get("values") or {}).get(f"{room}|flow"),
                "durchfluss_unsicherheit_prozent": percent(f"{room}|flow"),
                "heizkoerper_auskuehlzeit_h": (fit.get("values") or {}).get(f"{room}|tau"),
                # So viel zeigt der Fuehler bei voll heissem Heizkoerper mehr an, als der Raum hat
                "fuehler_mehr_bei_voller_waerme_k": (fit.get("values") or {}).get(f"{room}|probe"),
                "fuehler_mehr_unsicherheit_k": sigma.get(f"{room}|probe"),
                "fuehler_verzoegerung_h": (fit.get("values") or {}).get(f"{room}|probe_lag"),
                "ventil_waerme_gamma": (fit.get("values") or {}).get(f"{room}|gamma"),
                "gamma_unsicherheit": sigma.get(f"{room}|gamma"),
                "austausch_nachbarn_pro_h": (fit.get("values") or {}).get(f"{room}|k"),
                "austausch_unsicherheit_pro_h": sigma.get(f"{room}|k"),
                "uebergang_waende_pro_h": (fit.get("values") or {}).get(f"{room}|c"),
                "speicher_luft_zu_waenden": (fit.get("values") or {}).get(f"{room}|r"),
                "waerme_bei_leerem_puffer": (fit.get("values") or {}).get(f"{room}|m"),
                "waerme_bei_leerem_puffer_unsicherheit": sigma.get(f"{room}|m"),
                "aufheizdauer_prozent": round(100 * (fit.get("duration_sigma") or {}).get(room, 0.0)),
            }
            change = self.learner.sensor_changes.get(room)
            if change is not None:
                item = (fit.get("sensors") or {}).get(room) or {}
                rooms[room]["fuehlerwechsel"] = {
                    "seit": _local(datetime.fromtimestamp(change, tz=dt_util.UTC)),
                    "alte_messwerte": item.get("verfahren") or "nicht mehr im Fenster",
                    "heizstarts_neuer_fuehler": item.get("heizstarts"),
                    "fehler_umgerechnet_k": item.get("fehler_umgerechnet_k"),
                    "fehler_nur_ruhephasen_k": item.get("fehler_nur_ruhephasen_k"),
                    "alter_fuehler_zeigt_beim_heizen_mehr_k": (fit.get("values") or {}).get(f"{room}|excess"),
                }
        return {
            "rms": fit.get("rms"),
            "zeitpunkt": _local(datetime.fromtimestamp(fit["time"], tz=dt_util.UTC)) if fit.get("time") else None,
            "rows": fit.get("rows"),
            "fenster_tage": self._fit_window(),
            "archiv_tage": round(self.learner.archive.days(), 1),
            "archiv_messpunkte": len(self.learner.archive),
            "fenstervergleich": self._compare_summary(),
            "nachgespielt": self._replay_summary(),
            "unbekannte_stunden": {
                "heizen_k": self.learner.unseen_error(None, "heat")[0],
                "ohne_heizen_k": self.learner.unseen_error(None, "idle")[0],
                "pruefungen": len(self.learner.unseen),
            },
            "residuals": fit.get("residuals"),
            "iterations": fit.get("iterations"),
            "e_buf_spread": percent("|e_buf"),
            "rooms": rooms,
            "experiments": fit.get("experiments"),
            "outside": fit.get("outside"),
            "grenzen": fit.get("limits") or [],
            "tueren": fit.get("doors") or {},
        }

    def _global_status(self, now: datetime, outside: float | None, flow: float | None, duty: float | None) -> dict[str, Any]:
        plant = self.plant_params()
        plan_rows = []
        if self.plan is not None:
            for room, plan in sorted(
                self.plan.plans.items(), key=lambda item: item[1].heat_start() or now + timedelta(days=9)
            ):
                if plan.deadline is None:
                    continue
                room_status = self.rooms[room].status if room in self.rooms else {}
                plan_rows.append(
                    {
                        "raum": room,
                        "termin": room_status.get("next_event"),
                        "ziel": room_status.get("next_target"),
                        "ziel_grund": room_status.get("next_target_source"),
                        "ziel_hinweis": room_status.get("next_target_hint") or None,
                        "vorstufe_ab": _local(plan.pre),
                        "vorstufe_soll": plan.pre_level,
                        "komfort_ab": _local(plan.main),
                        "frist": _local(plan.deadline),
                        "warm_um": _local(plan.reach),
                        "knapp": plan.late,
                    }
                )
        heating = sum(1 for room in self.rooms.values() if room.status.get("demand"))
        return {
            "automatik": self.enabled(None),
            "kalender_ok": self.runtime.coordinator.calendar_usable,
            "kalender_stand": _local(self.runtime.coordinator.data.fetched),
            "aussen": outside,
            "vorlauf": flow,
            "kesseltemperatur": self.boiler.flow if self._boiler_fresh() is not None else None,
            "kessel_aktuell": self._boiler_fresh() is not None,
            "duty_cycle": duty,
            "heizen": heating,
            "plan": plan_rows,
            "plan_um": _local(self._plan_at),
            "absenkfenster": None
            if self.plan is None or self.plan.idle.start is None
            else [_local(self.plan.idle.start), _local(self.plan.idle.end)],
            "puffer_reserve": None if self.gauge is None or plant.e_buf <= 0 else self.gauge.e / plant.e_buf,
            "puffer_kapazitaet_h": plant.e_buf,
            "kessel_kw": plant.p_max_kw,
            "kessel_volllast": self.learner.archive.boiler_power(),
            "anlaufzeit_h": plant.t_start,
            "puffer_gemessen": self.learner.plant.e_w >= 1.0,
            "auswertungen": self.learner.plant.episodes,
            "letzte_auswertung": self.learner.plant.last_fit,
            "kalibrierung": None if self.calibration is None else self.calibration.describe(),
            "fit": self._fit_summary(),
            "rows_pending": self.learner.rows_pending,
            "historie_gelernt": self._bootstrapped,
            "lernt_aus_historie": self._learning_history,
            "kalibrierung_status": "kein Lauf"
            if self.calibration is None
            else ("läuft" if self.calibration.running else "wartet auf Ruhe"),
        }

    def _check_sources(self, now: datetime) -> None:
        if self.runtime.coordinator.last_update_success:
            self._source_failed_since = None
            self._dismiss("nextcloud")
            return
        if self._source_failed_since is None:
            self._source_failed_since = now
        if now - self._source_failed_since >= SOURCE_ALERT_AFTER:
            self._notify(
                "nextcloud",
                "Nextcloud nicht erreichbar",
                "Die Raumbuchungen konnten seit über 30 Minuten nicht gelesen werden "
                f"({self.runtime.coordinator.last_exception}). "
                + (
                    "Die Steuerung plant mit dem zuletzt bekannten Stand"
                    f" ({_local(self.runtime.coordinator.data.fetched)})."
                    if self.runtime.coordinator.calendar_usable
                    else "Gesteuert wird nicht, es gilt das Homematic-Profil. Messen, Lernen und "
                    "Anzeigen laufen weiter."
                ),
            )

    async def _check_calendar(self) -> None:
        """Ohne brauchbare Termine die Heizgruppen einmal ans Homematic-Profil zurueckgeben."""
        usable = self.runtime.coordinator.calendar_usable
        if usable != self._calendar_ok:
            if usable:
                self._handover.clear()
                if self._calendar_ok is not None:
                    self.resume(None)  # Sollwerte des Profils sind keine Handverstellung
            elif self.enabled(None):
                self._handover = {room for room in self.rooms if self.enabled(room)}
            self._calendar_ok = usable
        if self.calibration is not None and self.calibration.running:
            return
        # Auch bei ausgeschalteter Automatik: eine fehlgeschlagene Rueckgabe wiederholen
        now = dt_util.utcnow()
        for room in list(self._handover):
            if self.controlled(room):
                self._handover.discard(room)
                continue
            state = self.rooms.setdefault(room, RoomState())
            climates, _ = self._climates(room)
            states = [self.hass.states.get(c) for c in climates]
            if any(s is None or s.state in (STATE_UNAVAILABLE, STATE_UNKNOWN) for s in states):
                continue  # nach einem Neustart meldet Homematic IP erst spaeter Werte
            if state.release_at is not None and now - state.release_at < MIN_COMMAND_GAP:
                continue
            await self._release(room, "Kalender fehlt" if self.enabled(None) else "Automatik aus")

    def _notify(self, key: str, title: str, message: str) -> None:
        persistent_notification.async_create(
            self.hass, message, title=f"Heizung: {title}", notification_id=f"{DOMAIN}_{key}"
        )

    def _dismiss(self, key: str) -> None:
        persistent_notification.async_dismiss(self.hass, f"{DOMAIN}_{key}")
