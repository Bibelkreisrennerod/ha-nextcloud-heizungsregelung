"""Aus der Home-Assistant-Historie lernen (reine Logik, ohne Home Assistant).

Der Recorder speichert Raumtemperaturen, Sollwerte und Ventilstellungen
ohnehin. Beim ersten Start (und auf Wunsch per Dienst) liest die Steuerung
diese Historie, bringt sie auf das 5-Minuten-Raster der Live-Messung und
spielt sie dem Lerner in zeitlicher Reihenfolge vor. So kennt das Modell
Auskuehlraten, Aufheizvorgaenge der Homematic-Profile und Totzeiten schon
am ersten Tag, statt erst Wochen zu sammeln.

Eingabe sind einfache Zeitreihen (Zeitpunkt, Wert), die die Steuerung aus
den Recorder-Zustaenden zieht; hier wird nur gerastert und vorgespielt.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
import math

from .learning import SAMPLE, Learner, RoomSample
from .physics import PlantParams, PlantState, plant_step, valve

Series = list[tuple[datetime, float]]  # (Zeitpunkt, Wert), aufsteigend
# Der Recorder speichert nur Aenderungen: ein Ventil bleibt nachts oft stundenlang
# auf 0 %, ohne dass ein neuer Wert kommt. Erst nach 12 h gilt ein Wert als unbekannt
# (z. B. Home Assistant war so lange aus).
MAX_AGE = timedelta(hours=12)


@dataclass
class RoomSeries:
    """Zeitreihen eines Raums."""

    temps: list[Series] = field(default_factory=list)  # je Heizgruppe: Raumtemperatur
    targets: list[Series] = field(default_factory=list)  # je Heizgruppe: Sollwert
    valves: list[Series] = field(default_factory=list)  # je Ventilsensor: Stellung in %
    boosts: list[Series] = field(default_factory=list)  # je Heizgruppe: 1 = Boost aktiv
    offsets: list[Series] = field(default_factory=list)  # Thermostat-Offset (K), wo aufgezeichnet


@dataclass
class ReplayResult:
    samples: int = 0
    days: float = 0.0
    start: datetime | None = None
    end: datetime | None = None


class _Cursor:
    """Liest eine Zeitreihe als Treppenfunktion (letzter Wert bis zum Zeitpunkt)."""

    def __init__(self, series: Series, max_age: timedelta | None = MAX_AGE) -> None:
        self._series = series
        self._index = -1
        self._max_age = max_age

    def at(self, moment: datetime) -> float | None:
        series = self._series
        while self._index + 1 < len(series) and series[self._index + 1][0] <= moment:
            self._index += 1
        if self._index < 0:
            return None
        when, value = series[self._index]
        return value if self._max_age is None or moment - when <= self._max_age else None

    @property
    def when(self) -> datetime | None:
        """Zeitpunkt des zuletzt gelesenen Werts."""
        return self._series[self._index][0] if self._index >= 0 else None


def _mean(values: list[float | None]) -> float | None:
    known = [v for v in values if v is not None]
    return sum(known) / len(known) if known else None


def _floor(moment: datetime) -> datetime:
    minutes = moment.minute - moment.minute % 5
    return moment.replace(minute=minutes, second=0, microsecond=0)


def replay(
    learner: Learner,
    rooms: dict[str, RoomSeries],
    outside: Series,
    flow: Series,
    start: datetime,
    end: datetime,
    prior_minutes: dict[str, float],
    plant_base: PlantParams,
    boiler: Series | None = None,
    calibration: list[tuple[datetime, datetime]] | None = None,
    tank: Series | None = None,
) -> ReplayResult:
    """Historie im 5-Minuten-Raster an den Lerner geben.

    Die Pufferreserve wird dabei wie im Live-Betrieb aus den Ventilstellungen
    fortgeschrieben (ohne Vorlauf ist sie nur geschaetzt).

    boiler: Kesselleistung in Prozent der Nennleistung (StokerCloud), geht wie
    im Live-Betrieb in Pufferstand und Messpunkte ein.

    tank: Speicherfuehler in Grad (StokerCloud "Warmwasser").

    calibration: Zeitraeume der Kalibrierlaeufe (Start, Ende); Heizphasen, die
    darin beginnen, werden wie im Live-Betrieb als Kalibrierlauf gewertet.
    """
    cursors = {
        name: (
            [_Cursor(s) for s in series.temps],
            [_Cursor(s) for s in series.targets],
            [_Cursor(s) for s in series.valves],
            [_Cursor(s) for s in series.boosts],
            [_Cursor(s, max_age=None) for s in series.offsets],  # Einstellung: gilt bis zur Aenderung
        )
        for name, series in rooms.items()
    }
    outside_cursor = _Cursor(outside)
    flow_cursor = _Cursor(flow)
    # Der Recorder speichert nur Aenderungen; Luecken (unbekannt) stehen als NaN darin
    boiler_cursor = _Cursor(boiler or [])
    tank_cursor = _Cursor(tank or [])
    plant = learner.plant_params(plant_base)
    gauge = PlantState(plant.e_buf)
    hours = SAMPLE.total_seconds() / 3600
    result = ReplayResult(start=start, end=end)
    moment = _floor(start) + SAMPLE
    while moment <= end:
        samples: dict[str, RoomSample] = {}
        demand = 0.0
        for name, (temps, targets, valves, boosts, offsets) in cursors.items():
            temp = _mean([c.at(moment) for c in temps])
            target = _mean([c.at(moment) for c in targets])
            if temp is None:
                continue
            opening = _mean([c.at(moment) for c in valves])
            measured = opening is not None
            if opening is not None:
                opening = min(max(opening / 100.0, 0.0), 1.0)
            elif target is not None and all(c.when is None for c in valves):
                # Kein Ventil hat je gemeldet: Kennlinie. Ein lange unveraendertes Ventil bleibt
                # unbekannt; geschaetzt gaelte ein geschlossenes sonst als offen und die Ruhezeit
                # vor einem Kalibrierlauf begaenne neu (28.12.2026, Sonntagsschulraum)
                opening = valve(target, temp, learner.curve(name))
            forced = any((c.at(moment) or 0.0) > 0.5 for c in boosts)
            # Nach einem Fuehlerwechsel gilt der Offset des alten Fuehlers nicht weiter
            change = learner.sensor_changes.get(name)
            offset = next(
                (
                    v for v, c in ((c.at(moment), c) for c in offsets)
                    if v is not None
                    and not (change is not None and moment.timestamp() >= change > c.when.timestamp())
                ),
                None,
            )
            samples[name] = RoomSample(
                moment, temp, opening, target, measured=measured, forced=forced, offset=offset
            )
            demand += learner.room_params(name, prior_minutes.get(name, 120.0)).demand(opening or 0.0)
        gauge.e = min(gauge.e, plant.e_buf)
        power = boiler_cursor.at(moment)
        fraction_on = None if power is None or math.isnan(power) else min(max(power / 100.0, 0.0), 1.5)
        _, share = plant_step(demand, plant, gauge, hours, fraction_on)
        if samples:
            fraction = gauge.e / plant.e_buf if plant.e_buf > 0 else 0.0
            learner.add_sample(
                moment,
                samples,
                outside_cursor.at(moment),
                fraction,
                prior_minutes,
                plant,
                None,
                any(first <= moment <= last for first, last in calibration or ()),
                flow_cursor.at(moment),
                share,
                fraction_on,
                None if (level := tank_cursor.at(moment)) is None or math.isnan(level) else level,
            )
            result.samples += 1
            plant = learner.plant_params(plant_base)
        moment += SAMPLE
    result.days = result.samples * hours / 24
    return result
