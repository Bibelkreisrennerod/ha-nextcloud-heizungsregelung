"""Aufheizphasen nachspielen (reine Logik, ohne Home Assistant).

Die gemeinsame Anpassung (estimation.py) sagt 2 h voraus und kennt dabei die gemessenen
Ventile und den gemessenen Speicher. Planung und Laufdauer muessen beides selbst vorhersagen.
Beim Nachspielen heizt das Modell jede gemessene Aufheizphase von ihrem Beginn an noch einmal,
nur mit den Sollwerten und der Aussentemperatur von damals. Daraus kommen

- load, e_buf, valve_lag (physics.PlantParams): die drei Werte, mit denen Verlauf und Dauer am
  besten passen. Messungen 22.-29.12.2026, je Lauf ohne ihn angepasst, Saal: 190, 445 und
  125 min (gemessen 150, 445 und 135), vorher 75, 930 und 85;
- je Raum das Verhaeltnis gemessene / vorhergesagte Dauer, fuer den Sicherheitsfaktor.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import Any

from .estimation import STEP_H, FitInput, Name, _Model, _to_internal
from .physics import (
    REACH_TOLERANCE,
    PlantParams,
    PlantState,
    Radiator,
    RoomParams,
    drive,
    hold_opening,
    plant_step,
    shortage,
    tank_level,
    valve,
    wall_step,
)

MIN_JUMP = 2.0  # K: so weit liegt der Sollwert zu Beginn einer Aufheizphase ueber der Anzeige
MIN_TARGET = 17.0  # Grad: darunter ist es keine Nutzung, sondern Absenkung
STEADY = 6  # Messpunkte, die der Sollwert mindestens gleich bleibt (30 min)
JOIN = 3  # Raeume, die hoechstens so viele Messpunkte spaeter beginnen, gehoeren dazu
MAX_STEPS = 144  # Messpunkte (12 h) je Phase
MAX_PHASES = 12  # die letzten so vielen
MIN_PHASES = 3  # vorher gilt das Kesselmodell der Anpassung
SOFT = 0.7
LAG_START = 0.2  # h
LOG_CAP = 1.5  # ein Ausreisser zaehlt hoechstens so viel
# Schrittweiten und Vorwissen (Streuung) im Suchraum: ln load, ln e_buf, valve_lag
STEPS = (0.2, 0.4, 0.1)
SPREAD = (0.5, 1.0, 0.3)
PRIOR_WEIGHT = 0.05
LIMITS = ((math.log(0.3), math.log(2.0)), (math.log(0.1), math.log(5.0)), (0.0, 1.0))
ROUNDS = 5


@dataclass
class Phase:
    """Eine gemessene Aufheizphase."""

    first: int  # Index des ersten Messpunkts
    steps: int
    rooms: dict[str, float]  # aufgeheizte Raeume -> Sollwert


def find_phases(model: _Model) -> list[Phase]:
    """Aufheizphasen in den Messpunkten; nur mit gemessenem Speicher (Anfangszustand)."""
    rows = model.rows
    setpoints = {
        room: [(row["r"].get(room) or [None, None, None])[2:3] or [None] for row in rows] for room in model.rooms
    }
    targets = {room: [x[0] for x in values] for room, values in setpoints.items()}

    def begins(room: str, i: int) -> float | None:
        """Sollwert, wenn der Raum bei Messpunkt i aufzuheizen beginnt."""
        values, temp = targets[room], model.series[room][0][i]
        if i < 1 or i + STEADY >= len(rows) or temp is None or values[i] is None or values[i - 1] is None:
            return None
        if i < model.split.get(room, 0):  # alter Fuehler
            return None
        if values[i] < MIN_TARGET or values[i] - temp < MIN_JUMP or values[i - 1] - temp >= MIN_JUMP:
            return None
        return values[i] if all(values[k] == values[i] for k in range(i, i + STEADY)) else None

    phases = []
    i = 1
    while i < len(rows) - STEADY:
        started = {
            room: value
            for k in range(i, min(i + JOIN, len(rows) - STEADY))
            for room in model.rooms
            if (value := begins(room, k)) is not None
        }
        if not any(begins(room, i) is not None for room in model.rooms) or tank_level(rows[i].get("w")) is None:
            i += 1
            continue
        steps = 0
        while steps < MAX_STEPS and i + steps + 1 < len(rows) and i + steps + 1 not in model.breaks:
            j = i + steps + 1
            # vorbei, wenn alle Raeume wieder abgesenkt sind
            if steps > JOIN and all((targets[r][j] or 0.0) < value - 1.0 for r, value in started.items()):
                break
            steps += 1
        if steps >= STEADY:
            phases.append(Phase(i, steps, started))
        i += max(steps, 1)
    return phases[-MAX_PHASES:]


class Replay:
    """Messpunkte, Raumwerte und Anfangszustaende fuer das Nachspielen."""

    def __init__(
        self, data: FitInput, values: dict[Name, float], curves: dict[str, tuple[float, ...]], base: PlantParams
    ) -> None:
        names = [n for n in values if n[1] != "excess"]
        self.model = _Model(data, names)
        rooms, e_buf = self.model.params([_to_internal(k, values[(r, k)]) for r, k in names])
        self.rooms: dict[str, RoomParams] = {r: replace(p, curve=curves.get(r)) for r, p in rooms.items()}
        self.base = base
        lack, _ = self.model.lacks(rooms, e_buf, {r: self.model.heats(r, p) for r, p in rooms.items()})
        self.course = {r: self.model._course(r, p, lack) for r, p in rooms.items()}
        self.phases = find_phases(self.model)

    def play(self, phase: Phase, plant: PlantParams, steps: int | None = None) -> dict[str, list[float]]:
        """Anzeige je Raum, wie das Modell die Phase von ihrem Beginn an rechnet."""
        model, first, rooms = self.model, phase.first, self.rooms
        rows = model.rows
        state = PlantState(plant.e_buf * (tank_level(rows[first].get("w")) or 0.0))
        if (model.boiler[first] or 0.0) > 0.02:
            state.boiler_on, state.on_for = True, plant.t_start
        radiators, air, walls, positions = {}, {}, {}, {}
        for room, params in rooms.items():
            heats, seens, wall = self.course[room][:3]
            radiators[room] = Radiator(params, STEP_H, heat=heats[first], seen=seens[first])
            temp = model.series[room][0][first]
            air[room] = (15.0 if temp is None else temp) - radiators[room].shown
            walls[room] = air[room] if wall[first] is None else wall[first]
            positions[room] = model.series[room][1][first] or 0.0
        targets = {}
        shown: dict[str, list[float]] = {room: [] for room in rooms}
        for step in range(phase.steps if steps is None else steps):
            i = min(first + step, first + phase.steps)
            outside = model.outside[i] if model.outside[i] is not None else 5.0
            before = dict(air)
            flux = {}
            for room, params in rooms.items():
                near = [before[r] for r, g in model.group.items() if r != room and g == model.group.get(room)]
                flux[room] = params.c * (walls[room] - before[room])
                if params.k > 0 and near:
                    flux[room] += params.k * (sum(near) / len(near) - before[room])
                display = before[room] + radiators[room].shown
                shown[room].append(display)
                entry = rows[i]["r"].get(room) or []
                if len(entry) > 2 and entry[2] is not None:
                    targets[room] = entry[2]
                hold = hold_opening(params, before[room], outside, flux[room])
                wanted = valve(targets.get(room), display, params.curve, hold)
                positions[room] = plant.follow(positions[room], wanted, STEP_H)
            demands = [(plant.demand(p, positions[r], before[r]), p.m) for r, p in rooms.items()]
            _, share = plant_step(sum(d for d, _ in demands), plant, state, STEP_H)
            lack = shortage(demands, share)
            for room, params in rooms.items():
                heat = radiators[room].push(positions[room], drive(params, lack, before[room]))
                walls[room] = wall_step(walls[room], before[room], params, STEP_H)
                air[room] += (params.b * heat - params.a * (before[room] - outside) + flux[room]) * STEP_H
        return shown

    def compare(self, phase: Phase, plant: PlantParams, steps: int | None = None) -> list[dict[str, Any]]:
        """Je aufgeheiztem Raum: Dauer gemessen und im Modell (None = nicht erreicht) und
        mittlere Abweichung der Anzeige."""
        shown = self.play(phase, plant, steps)
        result = []
        for room, target in phase.rooms.items():
            temps = self.model.series[room][0][phase.first : phase.first + phase.steps]
            pairs = [abs(a - b) for a, b in list(zip(shown[room], temps))[STEADY::3] if b is not None]
            warm = target - REACH_TOLERANCE
            real = next((k for k, t in enumerate(temps) if t is not None and t >= warm), None)
            modelled = next((k for k, t in enumerate(shown[room]) if t >= warm), None)
            result.append(
                {
                    "room": room,
                    "t": self.model.rows[phase.first]["t"],
                    "real": None if real is None else real * 5,
                    "model": None if modelled is None else modelled * 5,
                    "observed": phase.steps * 5,
                    "error": sum(pairs) / len(pairs) if pairs else 0.0,
                }
            )
        return result

    def cost(self, plant: PlantParams) -> float:
        """Mittlere Abweichung (K) plus Verhaeltnis der Dauern (ln)."""
        total, count = 0.0, 0
        for phase in self.phases:
            for item in self.compare(phase, plant):
                total += min(item["error"], 3.0) + duration_error(item)
                count += 1
        return total / count if count else 0.0

    def plant(self, x: list[float]) -> PlantParams:
        return replace(
            self.base, load=math.exp(x[0]), e_buf=math.exp(x[1]), valve_lag=x[2], soft=SOFT, uptake=True
        )

    def fit(self) -> PlantParams | None:
        """load, e_buf und valve_lag anpassen (Mustersuche); None bei zu wenigen Phasen."""
        if len(self.phases) < MIN_PHASES:
            return None
        prior = [0.0, math.log(max(self.base.e_buf, 0.1)), LAG_START]

        def total(x: list[float]) -> float:
            distance = sum(((v - p) / s) ** 2 for v, p, s in zip(x, prior, SPREAD))
            return self.cost(self.plant(x)) + PRIOR_WEIGHT * distance

        best = [min(max(v, low), high) for v, (low, high) in zip(prior, LIMITS)]
        value = total(best)
        scale = 1.0
        for _ in range(ROUNDS):
            for axis, step in enumerate(STEPS):
                for sign in (1.0, -1.0):
                    moved = False
                    while True:
                        trial = best[:]
                        low, high = LIMITS[axis]
                        trial[axis] = min(max(trial[axis] + sign * step * scale, low), high)
                        if trial == best or (new := total(trial)) >= value - 1e-6:
                            break
                        best, value, moved = trial, new, True
                    if moved:
                        break
            scale *= 0.6
        return self.plant(best)


def duration_error(item: dict[str, Any]) -> float:
    """|ln(Modell / gemessen)|; wurde der Raum nicht warm, zaehlt nur ein zu fruehes Modell."""
    real, modelled = item["real"], item["model"]
    if real is not None:
        end = modelled if modelled is not None else 2 * max(item["observed"], real)
        return min(abs(math.log((end + 10) / (real + 10))), LOG_CAP)
    if modelled is not None and modelled < item["observed"]:
        return min(math.log((item["observed"] + 10) / (modelled + 10)), LOG_CAP)
    return 0.0


def ratios(items: list[dict[str, Any]]) -> dict[str, list[float]]:
    """Gemessene / vorhergesagte Dauer je Raum; nicht warm geworden: mindestens so viel."""
    result: dict[str, list[float]] = {}
    for item in items:
        if item["model"] is None:
            continue
        if item["real"] is not None:
            value = (item["real"] + 10) / (item["model"] + 10)
        elif item["observed"] > item["model"]:
            value = (item["observed"] + 10) / (item["model"] + 10)
        else:
            continue
        result.setdefault(item["room"], []).append(round(value, 2))
    return result
