"""Binaersensoren: Stoerung (Anlage); je Raum Heizbedarf, Belegt (Kalender), Modell kalibriert."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from .entity import StatusEntity, add_room_entities, checked_on
from .learning import CALIBRATED_ERROR, CALIBRATED_HEAT_ERROR


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    add_room_entities(
        entry,
        async_add_entities,
        lambda room: [HeatingDemand(entry, room), Occupied(entry, room), ModelCalibrated(entry, room)],
        [Problem(entry, None, "problem")],
    )


def _iso(value):
    return dt_util.as_local(value).isoformat(timespec="minutes") if value else None


class Problem(StatusEntity, BinarySensorEntity):
    """An, wenn die Steuerung nicht so arbeitet, wie sie soll (fuer Benachrichtigungen)."""

    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    @property
    def is_on(self) -> bool | None:
        controller = self._controller
        return bool(controller.problems) if controller is not None and controller.checked else None

    def _extra(self) -> dict[str, Any] | None:
        controller = self._controller
        if controller is None:
            return None
        return {
            "gruende": list(controller.problems.values()),
            "seit": _iso(controller.problem_since),
            "automatik": "an" if controller.enabled(None) else "aus",
        }


class HeatingDemand(StatusEntity, BinarySensorEntity):
    """An, wenn die Steuerung deutlich mehr als die Absenkung vorgibt (targets.is_heating).

    Bewusst ohne Geraeteklasse: "heat" wuerde als "Heiss/Normal" angezeigt.
    Die Zustandsnamen kommen aus den Uebersetzungen (Heizen/Abgesenkt).
    """

    _attr_icon = "mdi:radiator"

    def __init__(self, entry: ConfigEntry, room: str) -> None:
        super().__init__(entry, room, "heating_demand")

    @property
    def is_on(self) -> bool | None:
        status = self._status
        return status.get("demand") if status else None

    def _extra(self) -> dict[str, Any] | None:
        status = self._status
        return {
            "betriebsart": status.get("mode"),
            "sollwert": status.get("desired"),
            "zieltemperatur": status.get("target"),
            "ziel_grund": status.get("target_source"),
            "ziel_hinweis": status.get("target_hint") or None,
            "naechster_termin": status.get("next_event"),
            "termin_beginn": _iso(status.get("next_start")),
            "geplanter_heizstart": _iso(status.get("planned_start")),
            "warm_um": _iso(status.get("reach")),
            "thermostate": status.get("climates"),
        }


class Occupied(StatusEntity, BinarySensorEntity):
    """An, solange laut Kalender ein Termin im Raum laeuft."""

    _attr_device_class = BinarySensorDeviceClass.OCCUPANCY

    def __init__(self, entry: ConfigEntry, room: str) -> None:
        super().__init__(entry, room, "occupied")

    @property
    def is_on(self) -> bool | None:
        now = dt_util.utcnow()
        coordinator = self._entry.runtime_data.coordinator
        if not coordinator.calendar_usable:
            return None  # ohne Kalender unbekannt, nicht "frei"
        data = coordinator.data
        return any(
            self._room in event.rooms and not event.all_day and event.start <= now < event.end
            for event in (data.events if data else [])
        )


class ModelCalibrated(StatusEntity, BinarySensorEntity):
    """An, wenn das Modell den Raum genau genug vorhersagt (2 h voraus: 0,5 K ohne, 0,75 K mit Heizen)."""

    _attr_icon = "mdi:check-decagram"

    def __init__(self, entry: ConfigEntry, room: str) -> None:
        super().__init__(entry, room, "calibrated")

    @property
    def is_on(self) -> bool | None:
        if not self._status:
            return None
        return bool(self._status.get("calibrated"))

    def _extra(self) -> dict[str, Any] | None:
        status = self._status
        idle, heat = status.get("err_idle"), status.get("err_heat")
        return {
            "sicherheitsfaktor": round(status["safety"], 2) if status.get("safety") else None,
            "fehler_ohne_heizen": round(idle, 2) if idle is not None else None,
            "fehler_beim_heizen": round(heat, 2) if heat is not None else None,
            "grenze_ohne_heizen": CALIBRATED_ERROR,
            "grenze_beim_heizen": CALIBRATED_HEAT_ERROR,
            "fenster_ohne_heizen": status.get("err_idle_n"),
            "fenster_beim_heizen": status.get("err_heat_n"),
            "geprueft_ohne_heizen": checked_on(status.get("err_idle_unseen")),
            "geprueft_beim_heizen": checked_on(status.get("err_heat_unseen")),
            # Leer, wenn kalibriert; sonst je nicht erfuellte Bedingung ein Satz
            "fehlt_noch": status.get("calibration_gaps") or [],
        }
