"""Gemeinsame Anpassung aller Modellwerte an gemessene Verlaeufe (reine Logik).

Grundlage ist die Systemidentifikation mit einem Grey-Box-Modell: Die
Gleichungen kommen aus der Physik (physics.py), die Zahlen aus den Messungen.
Gesucht werden die Werte, mit denen das Modell die gemessenen Verlaeufe am
besten nachrechnet:

- Je Raum Auskuehlrate a, Aufheizrate b, Totzeit d, Leistungsbedarf w, der
  Heizkoerper als Speicher (Durchfluss flow, gamma, Auskuehlzeit tau; ab 0.10) und was
  der Fuehler davon mitsieht (probe, probe_lag; ab 0.10),
  in Raumgruppen dazu der Waermeaustausch k mit den Nachbarn; fuer die
  Anlage die Pufferreserve. Die Kesselleistung aus StokerCloud geht als
  gemessene Energiezufuhr in den Puffer ein.
- Waende (ab 0.9): c und r je Raum. Die Wandtemperatur ist nicht messbar; sie
  wird ueber alle Messpunkte aus der gemessenen Raumtemperatur fortgeschrieben.
- Versorgung (ab 0.9): Kennt ein Messpunkt den Speicherfuehler (oder einen
  Vorlauf), rechnen die Raeume mit diesem gemessenen Mangel und lernen m (Waerme
  bei leerem Puffer). Ab 0.10 zaehlt dabei auch, wie viel der Kessel gerade liefert und wie
  viele Heizkoerper offen sind: was dem Puffer fehlt, teilt sich die Kesselleistung. Leistungsbedarf und Pufferreserve werden daran angepasst,
  dass das Kesselmodell denselben Mangel ergibt. Ohne Messung gilt das Kesselmodell.
- Tueren zwischen Nachbarraeumen sind mal offen, mal zu. Ihr Zustand wird je
  Gruppe und halbe Stunde geschaetzt (Viterbi: der Zustand, mit dem die
  Raeume der Gruppe am besten nachgerechnet werden, Wechsel kosten etwas,
  im Zweifel offen), danach werden die Werte mit diesen Zustaenden neu
  angepasst.
- Temperatur-Offset der Thermostate: Homematic IP verschiebt die angezeigte
  Temperatur um den eingestellten Offset. Aendert er sich, springt die
  Messung, ohne dass sich im Raum etwas aendert. Die Messpunkte werden
  deshalb auf den aktuellen Offset umgerechnet (gemessene Temperatur minus
  Offset damals plus Offset jetzt); Planung und Thermostat arbeiten in
  derselben Skala.
- Fuehlerwechsel: Misst in einem Raum ab einem Zeitpunkt ein anderer Fuehler
  (Wandthermostat statt Heizkoerperthermostat), gelten die Messwerte davor
  nicht einfach weiter. Ein Fuehler am Heizkoerper zeigt beim Heizen dessen
  Waerme mit an: alt = Raum + excess * Waermeabgabe. Zwei Verfahren: von den
  alten Messwerten nur die Ruhephasen (Auskuehlen, Nachbarn, Halten; dort ist
  der Heizkoerper kalt: "nur Ruhephasen"), oder alle alten umgerechnet
  ("umgerechnet", mit excess als weiterem Wert der Anpassung). excess und die Aufheizrate b lassen
  sich aus alten Messwerten allein nicht trennen (Nebenraum gross, 11. bis
  21.12.2026: excess 10 K, b an der Untergrenze); umgerechnet wird deshalb erst,
  wenn der neue Fuehler Heizvorgaenge gemessen hat und das Verfahren neue
  Messwerte besser vorhersagt (choose_translation).
- Nachgerechnet wird ab Starts alle 30 min (in langen Fenstern ausgeduennt) 30, 60 und 120 min
  voraus, mit den gemessenen Ventilstellungen. Das ist genau die Vorhersage,
  die die Planung braucht.
- Verfahren: Levenberg-Marquardt (gewichtete kleinste Quadrate). Vorwissen
  (bayessch, MAP): das Ergebnis der letzten Anpassung, dessen Gewicht je Tag
  sinkt (Halbwertszeit etwa 12 Tage); beim ersten Mal die bisherigen
  Einzelschaetzungen mit breiter Unsicherheit. Feste Startwerte gibt es also
  nicht, nur Vorwissen, das Messungen ueberstimmen.
- Unsicherheit: Kehrwert der Fisher-Information (J^T J plus Vorwissen). Sie
  zeigt, welche Werte die bisherigen Verlaeufe gut festlegen und welche sich
  noch gegenseitig erklaeren koennen (z. B. Pufferreserve und Leistungsbedarf).
- Versuchsplanung: Fuer moegliche Testlaeufe wird berechnet, wie stark sie die
  Unsicherheit verkleinern wuerden (Informationsgewinn, D-optimal); der
  groesste Gewinn ist die Empfehlung. Ab 0.10 wird ein simulierter Lauf genauso
  ausgewertet wie ein gemessener (Vorhersagen bis 2 h); vorher zaehlte sein ganzer
  Verlauf am Stueck und eine Wiederholung sah viel lohnender aus, als sie war.

Alles in reinem Python, ohne zusaetzliche Pakete; eine Anpassung ueber einen
Tag dauert Sekundenbruchteile, ueber zehn Tage wenige Sekunden.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
import math
from typing import Any

from .physics import (
    ROOM_REF,
    WATER_SPAN,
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

STEP_H = 5 / 60  # Abstand der Messpunkte (h)
HORIZONS = (6, 12, 24)  # Messpunkte voraus: 30, 60, 120 min
START_EVERY = 6  # alle 30 min ein Vorhersagestart
# Hoechstens so viele Vorhersagestarts je Raum und Anpassung (mit bzw. ohne
# Heizen). Laengere Fenster (bis 90 Tage) werden gleichmaessig ausgeduennt;
# die Rechenzeit haengt so kaum von der Fensterlaenge ab. Starts mit Heizen
# sind seltener und fuer die Planung wichtiger, sie werden zuletzt ausgeduennt.
MAX_HEAT_STARTS = 250
MAX_IDLE_STARTS = 250
SIGMA_ASSUMED = 0.2  # K, Massstab der Residuen waehrend der Anpassung
SIGMA_MIN = 0.15  # K, so genau kann ein Modell die Raumtemperatur hoechstens treffen
CORRELATION = 6.0  # ueberlappende Vorhersagen sind nicht unabhaengig: Information so viel kleiner
LACK_SIGMA = 0.3  # so genau trifft das Kesselmodell den gemessenen Mangel an Versorgung
MAX_ITER = 15
RUN_LIMIT_H = 24  # h: dauert ein Lauf laut Modell laenger, wird er nicht empfohlen
RUN_RECORD_H = 12.0  # so viele Stunden davon zaehlen fuer den Informationsgewinn
AFTER_RUN_H = 4.0  # ... und so lange danach (Heizkoerper kuehlen aus, Fuehler folgen)
HEATING_SHARE = 0.3  # Ventil ab diesem Anteil der Hoechstoeffnung: Vorhersage "mit Heizen"
CHECK_HORIZON = 24  # Messpunkte (2 h): Horizont fuer "kalibriert"
SENSOR_SETTLE = 7200  # s: so lange nach einem Wechsel misst ein neuer Fuehler noch nicht den Raum (Handwaerme)
SENSOR_QUIET = 72  # Messpunkte (6 h) ohne Heizen, ab denen auch ein Fuehler am Heizkoerper den Raum misst
SENSOR_MIN_HEAT = 6  # Vorhersagestarts mit Heizen (3 h) am neuen Fuehler, ab denen Umrechnen geprueft wird
DAY_FORGET = 0.944  # Vorwissen behaelt je Tag so viel Gewicht (wie DECAY je 5 min)

# Breite des Vorwissens bei der ersten Anpassung (Logarithmus bzw. absolut)
# Breite des Vorwissens (Logarithmus bzw. absolut). Seit 0.7 wird bei jeder
# Anpassung das ganze gespeicherte Fenster (bis 10 Tage) neu gerechnet und
# nur dieses physikalische Vorwissen verwendet, nicht das Ergebnis der
# letzten Anpassung (das zaehlte dieselben Messungen doppelt und liess Werte
# davonlaufen, z. B. Kueche 49 K/h).
# w: Leistungsbedarf nach Zahl der Heizkoerper (Saal 5). Aus den
# Raumtemperaturen allein ist nur die Summe aller Bedarfe gut bestimmt, die
# Aufteilung auf die Raeume kaum; ohne enges Vorwissen wanderte sie beliebig
# (Vorraum Kueche 2 mit 231 % der Kesselleistung). Messungen vom 22.11. bis
# 3.12.2026: feste Aufteilung nach Heizkoerpern erklaert die Verlaeufe so gut
# wie freie Werte.
PRIOR_SIGMA = {
    "a": 0.3, "b": 0.3, "d": 0.04, "tau": 0.2, "flow": 0.35, "gamma": 0.2, "w": 0.3, "c": 0.25, "r": 0.25,
    "m": 0.12, "k": 0.08, "probe": 1.0, "probe_lag": 0.2, "e_buf": 0.7, "excess": 4.0,
}
# Startwerte (ab 0.10). Breite und Mitte so gewaehlt, dass Tage, die nicht in der Anpassung
# waren, am besten vorhergesagt wurden (18.-28.12.2026, elf Bloecke von je einem Tag); die
# gelernten Werte liegen teils weit davon weg (b 0,5 bis 3,6; flow 3 bis 110; probe 0 bis 13).
PRIOR_B = 3.0  # K/h bei voller Waerme des Heizkoerpers
PRIOR_D = 0.08  # h; den Rest der Verzoegerung erklaeren Heizkoerper und Fuehler
PRIOR_TAU = 0.7  # h
PRIOR_FLOW = 12.0  # 1/h
PRIOR_GAMMA = 1.5
PRIOR_PROBE = 5.0  # K; ein Wandthermostat zieht den Wert von selbst gegen 0
PRIOR_PROBE_LAG = 0.2  # h
PRIOR_K = 0.1  # 1/h
PRIOR_C = 0.2
PRIOR_R = 0.2
PRIOR_M = 0.5
LOG_KEYS = {"a", "b", "tau", "flow", "w", "e_buf", "c", "r", "probe_lag"}
ROOM_KEYS = ("a", "b", "d", "tau", "flow", "gamma", "w", "c", "r", "m", "probe", "probe_lag")  # dazu "k" fuer Raeume mit Nachbarn
# Wirken (fast) nur auf den eigenen Raum. tau, flow und gamma veraendern ueber den Bedarf auch
# die Versorgung der anderen, aber wenig: in der Ableitung vernachlaessigt, im Ergebnis nicht
LOCAL_KEYS = ("a", "b", "d", "tau", "flow", "gamma", "k", "excess", "c", "r", "probe", "probe_lag")
DURATION_KEYS = ("a", "b", "d", "tau", "flow", "gamma", "c", "r", "probe", "probe_lag")  # bestimmen die Aufheizdauer allein
BOUNDS = {
    # nur Schutz vor Rechenfehlern, keine Plausibilitaet: die Werte duerfen
    # beschreiben, was die Thermostate messen (Fuehler am Heizkoerper)
    "a": (math.log(0.005), math.log(0.5)),  # Auskuehl-Zeitkonstante 2 bis 200 h
    "b": (math.log(0.3), math.log(60.0)),  # K/h bei voller Waerme
    "d": (0.0, 1.5),
    "tau": (math.log(0.1), math.log(4.0)),
    "flow": (math.log(0.2), math.log(400.0)),
    "probe": (0.0, 15.0),  # K
    "probe_lag": (math.log(0.03), math.log(1.5)),
    "w": (math.log(0.02), math.log(10.0)),
    "gamma": (0.3, 4.0),
    "k": (0.0, 2.0),
    "excess": (0.0, 15.0),  # K
    "c": (math.log(0.02), math.log(3.0)),
    "r": (math.log(0.005), math.log(2.0)),
    "m": (0.0, 1.0),
    "e_buf": (math.log(0.05), math.log(5.0)),
}
STEPS = {"a": 0.02, "b": 0.02, "d": 0.03, "tau": 0.03, "flow": 0.05, "w": 0.03, "gamma": 0.03, "probe": 0.1, "probe_lag": 0.05, "k": 0.03, "excess": 0.1, "c": 0.05, "r": 0.05, "m": 0.03, "e_buf": 0.03}
# Tuerzustand
DOOR_ROUNDS = 2
DOOR_SWITCH = 4.0  # Kosten eines Wechsels (in quadrierten, normierten Residuen)
DOOR_BIAS = 0.5  # je halbe Stunde "zu": im Zweifel offen

Name = tuple[str | None, str]  # (Raum oder None fuer die Anlage, Groesse)


@dataclass
class FitInput:
    """Alles, was eine Anpassung braucht (Momentaufnahme, unabhaengig vom Learner)."""

    # {"t": Sekunden, "o": aussen, "f": Vorlauf, "p": Kesselleistung (Anteil der Nennleistung),
    #  "w": Speicherfuehler (Grad),
    #  "r": {Raum: [T, Ventil, Soll, Offset]}}  (Offset fehlt in aelteren Messpunkten)
    rows: list[dict[str, Any]]
    prior_mean: dict[Name, float]  # natuerliche Einheiten
    prior_info: dict[Name, dict[Name, float]] | None  # Information im Transformationsraum, None = erste Anpassung
    t_start: float
    flow_full: float | None = None
    flow_room: float = 20.0
    flow_min_span: float = 15.0
    groups: dict[str, str] = field(default_factory=dict)  # Raum -> Gruppe (durch Tueren verbunden)
    start: dict[Name, float] | None = None  # Startwerte (letzte Anpassung), nur fuer schnellere Rechnung
    tops: dict[str, float] = field(default_factory=dict)  # Hoechstoeffnung je Raum (Schwelle "heizt")
    changes: dict[str, float] = field(default_factory=dict)  # Raum -> Zeit des letzten Fuehlerwechsels (Sekunden)
    power: float = 1.0  # Kesselleistung unter Volllast (Anteil der Nennleistung)
    translate: set[str] = field(default_factory=set)  # Raeume, deren alte Messwerte umgerechnet werden (sonst: nur Ruhephasen)


@dataclass
class FitResult:
    names: list[Name]
    values: dict[Name, float]  # natuerliche Einheiten
    sigma: dict[Name, float]  # Logarithmus (= relativ) bzw. Stunden bei d
    info: dict[Name, dict[Name, float]]  # Information im Transformationsraum (Vorwissen fuers naechste Mal)
    covariance: list[list[float]]
    rms: float  # K, mittlerer Fehler der Vorhersagen
    rms_rooms: dict[str, float]
    residuals: int
    iterations: int
    start: float  # Zeit des ersten und letzten Messpunkts (Sekunden)
    end: float
    extra: dict[str, Any] = field(default_factory=dict)


# ------------------------------------------------------------------ Hilfen


def _to_internal(key: str, value: float) -> float:
    return math.log(max(value, 1e-6)) if key in LOG_KEYS else value


def _to_natural(key: str, value: float) -> float:
    return math.exp(value) if key in LOG_KEYS else value


def _clamp(key: str, value: float) -> float:
    low, high = BOUNDS[key]
    return min(max(value, low), high)


def _offset(entry: list | None) -> float | None:
    """Offset eines Messpunkts (viertes Feld), None wenn unbekannt."""
    if not entry or len(entry) < 4 or entry[3] is None:
        return None
    return float(entry[3])


def _on_current_offset(temps: list[float | None], offsets: list[float | None]) -> list[float | None]:
    """Temperaturen auf den zuletzt bekannten Offset umrechnen.

    Unbekannter Offset: der zuletzt davor bekannte, vor dem ersten bekannten der
    erste (aeltere Messpunkte bleiben dann, wie sie sind).
    """
    known = [o for o in offsets if o is not None]
    if not known:
        return temps
    current, last = known[-1], known[0]
    result = []
    for temp, offset in zip(temps, offsets):
        if offset is not None:
            last = offset
        result.append(None if temp is None else temp - last + current)
    return result


def _solve(matrix: list[list[float]], rhs: list[float]) -> list[float] | None:
    """Gauss-Elimination mit Spaltenpivot (kleine dichte Systeme)."""
    n = len(rhs)
    a = [row[:] + [rhs[i]] for i, row in enumerate(matrix)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(a[r][col]))
        if abs(a[pivot][col]) < 1e-12:
            return None
        a[col], a[pivot] = a[pivot], a[col]
        for r in range(col + 1, n):
            factor = a[r][col] / a[col][col]
            if factor:
                for c in range(col, n + 1):
                    a[r][c] -= factor * a[col][c]
    x = [0.0] * n
    for r in range(n - 1, -1, -1):
        x[r] = (a[r][n] - sum(a[r][c] * x[c] for c in range(r + 1, n))) / a[r][r]
    return x


def _inverse(matrix: list[list[float]]) -> list[list[float]] | None:
    n = len(matrix)
    columns = []
    for i in range(n):
        unit = [1.0 if j == i else 0.0 for j in range(n)]
        column = _solve(matrix, unit)
        if column is None:
            return None
        columns.append(column)
    return [[columns[j][i] for j in range(n)] for i in range(n)]


def _logdet(matrix: list[list[float]]) -> float | None:
    """log det einer symmetrisch positiv definiten Matrix (Cholesky)."""
    n = len(matrix)
    low = [[0.0] * n for _ in range(n)]
    total = 0.0
    for i in range(n):
        for j in range(i + 1):
            s = matrix[i][j] - sum(low[i][k] * low[j][k] for k in range(j))
            if i == j:
                if s <= 0:
                    return None
                low[i][i] = math.sqrt(s)
                total += math.log(low[i][i])
            else:
                low[i][j] = s / low[j][j]
    return 2.0 * total


# ------------------------------------------------------------- Nachrechnen


class _Model:
    """Rechnet die gespeicherten Messpunkte mit einem Parametersatz nach."""

    def __init__(self, data: FitInput, names: list[Name], since: float | None = None, thin: bool = True) -> None:
        """since: nur Vorhersagen ab diesem Zeitpunkt (Pruefzeitraum), die
        Messpunkte davor dienen als Vorgeschichte. thin: Starts ausduennen."""
        self.data = data
        self.names = names
        self.rows = data.rows
        self.since = since
        self.thin = thin
        self.rooms = sorted({n[0] for n in names if n[0] is not None})
        n = len(self.rows)
        # Luecken (Home Assistant aus): dort beginnt ein neuer Abschnitt
        self.breaks = {i for i in range(1, n) if self.rows[i]["t"] - self.rows[i - 1]["t"] > 600}
        self.outside = self._fill([r.get("o") for r in self.rows])
        self.boiler = [r.get("p") for r in self.rows]  # gemessene Kesselleistung oder None
        self.series: dict[str, tuple[list, list]] = {}
        # Fuehlerwechsel: erster Messpunkt danach; Vorhersagen laufen nie darueber hinweg
        self.split: dict[str, int] = {}
        shown: dict[str, list] = {}  # Anzeige ohne Trennung (als Nachbartemperatur)
        for room in self.rooms:
            raw = [(r["r"].get(room) or [None])[0] for r in self.rows]
            offsets = [_offset(r["r"].get(room)) for r in self.rows]
            change = data.changes.get(room)
            split = 0 if change is None else sum(1 for r in self.rows if r["t"] < change)
            if split:
                self.split[room] = split
                # Der Offset gehoert zum Fuehler: nur innerhalb desselben umrechnen
                old = _on_current_offset(raw[:split], offsets[:split])
                new = [
                    None if row["t"] < change + SENSOR_SETTLE else temp
                    for row, temp in zip(self.rows[split:], _on_current_offset(raw[split:], offsets[split:]))
                ]
                shown[room] = old + new
                temps = shown[room]
            else:
                temps = shown[room] = _on_current_offset(raw, offsets)
            valves = [
                (r["r"][room][1] if room in r["r"] and len(r["r"][room]) > 1 else None) for r in self.rows
            ]
            # Fehlende Ventilwerte: letzter bekannter Wert (sonst fehlte der Raum im
            # Bedarf und ein Engpass wuerde falsch erklaert)
            self.series[room] = (temps, self._fill(valves))
        # Nachbarn: mittlere gemessene Temperatur der anderen Raeume der Gruppe
        self.group = {room: data.groups[room] for room in self.rooms if room in data.groups}
        self.neighbors: dict[str, list[float | None]] = {}
        for room, group in self.group.items():
            others = [r for r, g in self.group.items() if g == group and r != room]
            if not others:
                continue
            filled = {r: self._fill(shown[r]) for r in others}
            means = []
            for i in range(n):
                values = [filled[r][i] for r in others if filled[r][i] is not None]
                means.append(sum(values) / len(values) if values else None)
            self.neighbors[room] = means
        self.doors: dict[str, list[int]] = {g: [1] * n for g in set(self.group.values())}
        # Gemessener Mangel an Versorgung (0 = voll versorgt, 1 = Puffer leer): aus dem
        # Speicherfuehler, sonst aus einem Vorlauf-Sensor; None = nicht gemessen
        span = None
        if data.flow_full is not None and data.flow_full - data.flow_room >= data.flow_min_span:
            span = data.flow_full - data.flow_room
        self.measured_lack: list[float | None] = []
        for row in self.rows:
            level = tank_level(row.get("w"))
            flow = row.get("f")
            if level is None and span is not None and flow is not None:
                level = min(max((flow - data.flow_room) / span, 0.0), 1.0)
            self.measured_lack.append(None if level is None else 1.0 - level)

    def _fill(self, values: list) -> list:
        """Luecken mit dem letzten bekannten Wert fuellen, nicht ueber Abschnittsgrenzen."""
        result, last = [], None
        for i, value in enumerate(values):
            if i in self.breaks:
                last = None
            if value is None:
                value = last
            else:
                last = value
            result.append(value)
        return result

    def params(self, vector: list[float]) -> tuple[dict[str, RoomParams], float]:
        values = {name: _to_natural(name[1], v) for name, v in zip(self.names, vector)}
        rooms = {}
        for room in self.rooms:
            rooms[room] = RoomParams(
                a=values[(room, "a")],
                b=values[(room, "b")],
                w=values[(room, "w")],
                d=values[(room, "d")],
                tau=values[(room, "tau")],
                flow=values.get((room, "flow"), PRIOR_FLOW),
                gamma=values.get((room, "gamma"), 1.0),
                k=values.get((room, "k"), 0.0),
                excess=values.get((room, "excess"), 0.0),
                c=values.get((room, "c"), 0.0),
                r=values.get((room, "r"), PRIOR_R),
                m=values.get((room, "m"), 0.0),
                probe=values.get((room, "probe"), 0.0),
                probe_lag=values.get((room, "probe_lag"), PRIOR_PROBE_LAG),
            )
        return rooms, values[(None, "e_buf")]

    def heats(self, room: str, params: RoomParams) -> list[float]:
        """Waermeanteil laut Ventilkennlinie je Messpunkt (ohne Versorgungsmangel)."""
        cache: dict[float, float] = {}  # Ventilstellungen wiederholen sich oft
        result = []
        for u in self.series[room][1]:
            u = u or 0.0
            value = cache.get(u)
            if value is None:
                value = cache[u] = params.heat(u)
            result.append(value)
        return result

    def lacks(
        self, rooms: dict[str, RoomParams], e_buf: float, heats: dict[str, list[float]]
    ) -> tuple[list[float], list[float]]:
        """(Mangel fuer die Raeume, Mangel laut Kesselmodell) je Messpunkt.

        Fuer die Raeume gilt der gemessene Mangel im Puffer, wo es ihn gibt; soweit der
        Kessel liefert, deckt er davon seinen Anteil am Bedarf der offenen Heizkoerper."""
        plant = PlantParams(e_buf=e_buf, t_start=self.data.t_start, power=self.data.power)
        state = PlantState(e_buf)
        loads = [(params.w, params.m, heats[room]) for room, params in rooms.items()]
        modelled, used = [], []
        for i in range(len(self.rows)):
            if i in self.breaks:
                state = PlantState(e_buf)
            demand = 0.0
            for w, _m, heat in loads:
                demand += w * heat[i]
            _, share = plant_step(demand, plant, state, STEP_H, self.boiler[i])
            lack = 0.0 if share >= 1.0 else shortage([(w * h[i], m) for w, m, h in loads], share)
            modelled.append(lack)
            measured = self.measured_lack[i]
            if measured is not None:
                if measured <= 0.0 or demand <= 1e-9:
                    lack = 0.0
                elif self.boiler[i] is None:
                    lack = measured
                else:  # wie plant_step: der Puffer deckt die Luecke zum Kessel nur, soweit er noch warm ist
                    share = 1.0 - measured * (1.0 - min(max(self.boiler[i], 0.0) / demand, 1.0))
                    lack = 0.0 if share >= 1.0 else shortage([(w * h[i], m) for w, m, h in loads], share)
            used.append(lack)
        return used, modelled

    def _course(self, room: str, params: RoomParams, lack: list[float]) -> tuple[list, list, list, list, list]:
        """Je Messpunkt, Stand zu Beginn des Schritts: Waerme im Heizkoerper, davon am Fuehler
        sichtbar, Temperatur der Waende; dazu Zufluss (1/h) und Versorgung (bei ROOM_REF).

        Die Raumluft ist die Anzeige ohne die Waerme, die der Fuehler vom Heizkoerper sieht."""
        temps, valves = self.series[room]
        split = self.split.get(room, 0)
        less, cool = 1.0 - params.m, 1.0 / params.tau
        wall_follow = 1.0 - math.exp(-params.c * params.r * STEP_H)
        seen_follow = 1.0 - math.exp(-STEP_H / params.probe_lag)
        flow, gamma = params.flow, params.gamma
        steps = params.d / STEP_H
        whole = int(steps)
        part = steps - whole
        cache: dict[float, float] = {}  # Ventilstellungen wiederholen sich oft
        inflows = []
        for u in valves:
            u = u or 0.0
            value = cache.get(u)
            if value is None:
                value = cache[u] = flow * u**gamma if u > 0 else 0.0
            inflows.append(value)
        heats, seens, walls, delayed, supplies = [], [], [], [], []
        first = 0  # Beginn des Abschnitts
        heat = seen = 0.0
        wall = None
        air = ROOM_REF
        exp = math.exp
        for i, temp in enumerate(temps):
            supply = 1.0 - less * lack[i]
            if i == 0 or i in self.breaks:
                first = i
                heat = seen = inflows[i] / (inflows[i] + cool) * supply
                if wall is not None and temp is not None:
                    gap = (self.rows[i]["t"] - self.rows[i - 1]["t"]) / 3600
                    wall = wall_step(wall, temp, params, gap)
            if temp is not None:
                air = temp - (params.excess if i < split else params.probe) * seen
                if wall is None:
                    wall = air
            heats.append(heat)
            seens.append(seen)
            walls.append(wall)
            inflow = (1.0 - part) * inflows[max(first, i - whole)] + part * inflows[max(first, i - whole - 1)]
            delayed.append(inflow)
            supplies.append(supply)
            rate = inflow + cool
            target = inflow * max(supply + (ROOM_REF - air) / WATER_SPAN, 0.0) / rate
            after = target + (heat - target) * exp(-rate * STEP_H)
            seen += ((heat + after) / 2 - seen) * seen_follow
            heat = after
            if temp is not None:
                wall += (air - wall) * wall_follow
        return heats, seens, walls, delayed, supplies

    def room_residuals(
        self,
        room: str,
        params: RoomParams,
        lack: list[float],
        with_start: bool = False,
        detail: bool = False,
    ) -> list:
        """Normierte Vorhersagefehler; with_start: Paare (Startindex, Fehler);
        detail: (Startindex, Messpunkte voraus, Fehler in K, geheizt)."""
        temps, valves = self.series[room]
        n = len(self.rows)
        out: list = []
        last = max(HORIZONS)
        neighbors = self.neighbors.get(room) if params.k > 0 else None
        doors = self.doors.get(self.group.get(room, ""), None)
        heat_from = HEATING_SHARE * self.data.tops.get(room, 1.0)
        split = self.split.get(room, 0)
        # Zustand zu jedem Vorhersagestart: einmal ueber alle Messpunkte rechnen
        heats, seens, walls, inflows, supplies = self._course(room, params, lack)
        a, b, c, exchange_rate = params.a, params.b, params.c, params.k
        follow = c * params.r * STEP_H
        cool = 1.0 / params.tau
        seen_follow = 1.0 - math.exp(-STEP_H / params.probe_lag)
        decay = [math.exp(-(q + cool) * STEP_H) for q in inflows]
        outside = self.outside
        breaks = self.breaks
        for s in self.starts(room):
            probe = params.excess if s < split else params.probe
            heat, seen = heats[s], seens[s]
            air = temps[s] - probe * seen
            wall = walls[s] if walls[s] is not None else air
            heated = False
            for k in range(1, last + 1):
                i = s + k - 1
                if i + 1 >= n or (i + 1) in breaks or (s < split <= i + 1):
                    break
                u, o = valves[i], outside[i]
                if u is None or o is None:
                    break
                heated = heated or u >= heat_from
                supply = supplies[i] + (ROOM_REF - air) / WATER_SPAN
                target = inflows[i] * supply / (inflows[i] + cool) if supply > 0 else 0.0
                after = target + (heat - target) * decay[i]
                mean = (heat + after) / 2
                heat = after
                seen += (mean - seen) * seen_follow
                change = b * mean - a * (air - o) + c * (wall - air)
                if neighbors is not None and neighbors[i] is not None and doors is not None:
                    change += exchange_rate * doors[i] * (neighbors[i] - air)
                wall += follow * (air - wall)
                air += change * STEP_H
                if k in HORIZONS and temps[i + 1] is not None:
                    error = air + probe * seen - temps[i + 1]
                    if detail:
                        out.append((s, k, error, heated))
                        continue
                    value = error / SIGMA_ASSUMED
                    out.append((s, value) if with_start else value)
        return out

    def starts(self, room: str) -> list[int]:
        """Vorhersagestarts eines Raums (alle 30 min, ausgeduennt; haengt nur
        von den Messungen ab, nicht von den Werten)."""
        cache = self.__dict__.setdefault("_starts", {})
        if room in cache:
            return cache[room]
        temps, valves = self.series[room]
        n = len(self.rows)
        heat_from = HEATING_SHARE * self.data.tops.get(room, 1.0)
        heat, idle = [], []
        split = self.split.get(room, 0)
        for s in range(0, n - 1, START_EVERY):
            if temps[s] is None or self.outside[s] is None or valves[s] is None:
                continue
            if self.since is not None and self.rows[s]["t"] < self.since:
                continue
            if s < split and room not in self.data.translate:
                around = valves[max(0, s - SENSOR_QUIET) : s + CHECK_HORIZON]
                if any(v is not None and v >= heat_from for v in around):
                    continue
            ahead = valves[s : s + CHECK_HORIZON]
            (heat if any(v is not None and v >= heat_from for v in ahead) else idle).append(s)
        if self.thin:
            heat = self._thinned(heat, MAX_HEAT_STARTS)
            idle = self._thinned(idle, MAX_IDLE_STARTS)
        cache[room] = sorted(heat + idle)
        return cache[room]

    def _thinned(self, starts: list[int], limit: int) -> list[int]:
        """Gleichmaessig zufaellig ausduennen, reproduzierbar (Zufall aus der Uhrzeit des Starts)."""
        if len(starts) <= limit:
            return starts
        keep = limit / len(starts)
        return [s for s in starts if (int(self.rows[s]["t"]) // 300 * 2654435761) % 4294967296 < keep * 4294967296]

    def plant_residuals(self, modelled: list[float], used: list[float]) -> list[float]:
        """Kesselmodell gegen gemessenen Mangel (alle 30 min)."""
        return [
            (modelled[i] - used[i]) / LACK_SIGMA
            for i in range(0, len(modelled), START_EVERY)
            if self.measured_lack[i] is not None
        ]

    def residuals(self, vector: list[float]) -> dict[str, list[float]]:
        rooms, e_buf = self.params(vector)
        heats = {room: self.heats(room, params) for room, params in rooms.items()}
        lack, modelled = self.lacks(rooms, e_buf, heats)
        result = {room: self.room_residuals(room, rooms[room], lack) for room in self.rooms}
        result["_plant"] = self.plant_residuals(modelled, lack)
        return result

    def jacobian(self, vector: list[float], base: dict[str, list[float]]) -> list[dict[str, list[float]]]:
        """Spalten der Ableitungsmatrix, je Spalte nur die Gruppen, die sich aendern.

        LOCAL_KEYS wirken nur auf den eigenen Raum; w, m und die Pufferreserve ueber
        den Mangel an Versorgung auf alle.
        """
        rooms, e_buf = self.params(vector)
        heats = {room: self.heats(room, params) for room, params in rooms.items()}
        lack, _ = self.lacks(rooms, e_buf, heats)
        columns = []
        for index, (room, key) in enumerate(self.names):
            h = STEPS[key]
            value = _to_natural(key, vector[index] + h)
            if room is not None and key in LOCAL_KEYS:
                new = self.room_residuals(room, replace(rooms[room], **{key: value}), lack)
                columns.append({room: [(x - y) / h for x, y in zip(new, base[room])]})
                continue
            changed_rooms, changed_buf = rooms, e_buf
            if room is None:
                changed_buf = value
            else:
                changed_rooms = {**rooms, room: replace(rooms[room], **{key: value})}
            new_lack, modelled = self.lacks(changed_rooms, changed_buf, heats)
            column = {}
            affected = self.rooms if new_lack != lack else [room] if key == "m" else []
            for name in affected:
                new = self.room_residuals(name, changed_rooms[name], new_lack)
                column[name] = [(x - y) / h for x, y in zip(new, base[name])]
            if base["_plant"]:
                column["_plant"] = [(x - y) / h for x, y in zip(self.plant_residuals(modelled, new_lack), base["_plant"])]
            columns.append(column)
        return columns

    def door_costs(self, vector: list[float], group: str) -> dict[int, dict[int, float]]:
        """Fehler je Vorhersagestart, wenn die Tueren der Gruppe zu (0) bzw. offen (1) waeren."""
        saved = self.doors[group]
        rooms, e_buf = self.params(vector)
        heats = {room: self.heats(room, params) for room, params in rooms.items()}
        lack, _ = self.lacks(rooms, e_buf, heats)
        members = [r for r in self.rooms if self.group.get(r) == group and r in self.neighbors]
        costs: dict[int, dict[int, float]] = {}
        for state in (0, 1):
            self.doors[group] = [state] * len(self.rows)
            per: dict[int, float] = {}
            for room in members:
                for start, value in self.room_residuals(room, rooms[room], lack, with_start=True):
                    per[start] = per.get(start, 0.0) + value * value
            costs[state] = per
        self.doors[group] = saved
        return costs

    def set_doors(self, group: str, costs: dict[int, dict[int, float]]) -> None:
        """Wahrscheinlichsten Verlauf der Tuer (Viterbi) uebernehmen."""
        starts = sorted(set(costs[0]) | set(costs[1]))
        if not starts:
            return
        best = {0: costs[0].get(starts[0], 0.0) + DOOR_BIAS, 1: costs[1].get(starts[0], 0.0)}
        back: list[dict[int, int]] = []
        for s in starts[1:]:
            current, choice = {}, {}
            for state in (0, 1):
                previous = min((0, 1), key=lambda p: best[p] + (DOOR_SWITCH if p != state else 0.0))
                current[state] = (
                    best[previous]
                    + (DOOR_SWITCH if previous != state else 0.0)
                    + costs[state].get(s, 0.0)
                    + (DOOR_BIAS if state == 0 else 0.0)
                )
                choice[state] = previous
            back.append(choice)
            best = current
        state = min((0, 1), key=lambda x: best[x])
        path = [state]
        for choice in reversed(back):
            state = choice[state]
            path.append(state)
        path.reverse()
        doors, index = [], 0
        for i in range(len(self.rows)):
            while index + 1 < len(starts) and starts[index + 1] <= i:
                index += 1
            doors.append(path[index])
        self.doors[group] = doors


def _normal(columns: list[dict[str, list[float]]], residual: dict[str, list[float]]) -> tuple[list[list[float]], list[float]]:
    n = len(columns)
    jtj = [[0.0] * n for _ in range(n)]
    jtr = [0.0] * n
    for i in range(n):
        ci = columns[i]
        for group, values in ci.items():
            jtr[i] += sum(x * y for x, y in zip(values, residual[group]))
        for j in range(i, n):
            cj = columns[j]
            total = 0.0
            for group, values in ci.items():
                other = cj.get(group)
                if other is not None:
                    total += sum(x * y for x, y in zip(values, other))
            jtj[i][j] = jtj[j][i] = total
    return jtj, jtr


def _sum_squares(residual: dict[str, list[float]]) -> float:
    return sum(x * x for values in residual.values() for x in values)


# --------------------------------------------------------------- Anpassen


def _levenberg(model: _Model, names: list[Name], prior: list[float], info: list[list[float]], vector: list[float]):
    """MAP-Anpassung mit Levenberg-Marquardt; liefert (Vektor, Residuen, Iterationen)."""
    n = len(names)

    def prior_cost(vec: list[float]) -> float:
        diff = [x - y for x, y in zip(vec, prior)]
        return sum(diff[i] * info[i][j] * diff[j] for i in range(n) for j in range(n))

    residual = model.residuals(vector)
    cost = _sum_squares(residual) + prior_cost(vector)
    mu = 1e-2
    iterations = 0
    for iterations in range(1, MAX_ITER + 1):
        columns = model.jacobian(vector, residual)
        jtj, jtr = _normal(columns, residual)
        diff = [x - y for x, y in zip(vector, prior)]
        grad = [jtr[i] + sum(info[i][j] * diff[j] for j in range(n)) for i in range(n)]
        hess = [[jtj[i][j] + info[i][j] for j in range(n)] for i in range(n)]
        improved = False
        change = 0.0
        for _ in range(8):
            damped = [row[:] for row in hess]
            for i in range(n):
                damped[i][i] += mu * max(hess[i][i], 1e-6)
            step = _solve(damped, [-g for g in grad])
            if step is None:
                mu *= 10
                continue
            trial = [_clamp(name[1], v + s) for name, v, s in zip(names, vector, step)]
            trial_residual = model.residuals(trial)
            trial_cost = _sum_squares(trial_residual) + prior_cost(trial)
            if trial_cost < cost:
                change = cost - trial_cost
                vector, residual, cost = trial, trial_residual, trial_cost
                mu = max(mu / 3, 1e-6)
                improved = True
                break
            mu *= 4
        if not improved or change < 1e-4 * cost:
            break
    return vector, residual, iterations


def fit(data: FitInput) -> FitResult | None:
    """Alle Werte gemeinsam an die Messpunkte anpassen (MAP, Levenberg-Marquardt).

    Mit Raumgruppen abwechselnd: Werte anpassen, Tuerzustaende schaetzen.
    """
    if len(data.rows) < max(HORIZONS) + 1:
        return None
    rooms = sorted(
        {room for row in data.rows for room in row["r"] if (room, "a") in data.prior_mean}
    )
    if not rooms:
        return None
    probe = _Model(data, [(room, "a") for room in rooms])
    names: list[Name] = []
    for room in rooms:
        names += [(room, key) for key in ROOM_KEYS]
        if room in probe.neighbors:
            names.append((room, "k"))
        if room in data.translate and room in probe.split:
            names.append((room, "excess"))
    names.append((None, "e_buf"))
    n = len(names)
    defaults = {
        "b": PRIOR_B, "d": PRIOR_D, "tau": PRIOR_TAU, "flow": PRIOR_FLOW, "gamma": PRIOR_GAMMA,
        "k": PRIOR_K, "excess": PRIOR_PROBE, "c": PRIOR_C, "r": PRIOR_R, "m": PRIOR_M,
        "probe": PRIOR_PROBE, "probe_lag": PRIOR_PROBE_LAG,
    }
    prior = [
        _clamp(k, _to_internal(k, data.prior_mean.get((r, k), defaults.get(k, 1.0)))) for r, k in names
    ]
    info = [[0.0] * n for _ in range(n)]
    for i, name in enumerate(names):
        stored = (data.prior_info or {}).get(name)
        for j, other in enumerate(names):
            if stored is not None and other in stored:
                info[i][j] = stored[other]
        if info[i][i] <= 0:
            info[i][i] = 1.0 / PRIOR_SIGMA[name[1]] ** 2
            for j in range(n):
                if j != i:
                    info[i][j] = info[j][i] = 0.0

    model = _Model(data, names)
    vector = prior[:]
    if data.start:
        vector = [
            _clamp(k, _to_internal(k, data.start[(r, k)])) if (r, k) in data.start else v
            for (r, k), v in zip(names, vector)
        ]
    residual = model.residuals(vector)
    if sum(len(v) for g, v in residual.items() if not g.startswith("_")) < 10:
        return None
    groups = sorted({model.group[r] for r in model.neighbors})
    total_iterations = 0
    for round_index in range(DOOR_ROUNDS + 1 if groups else 1):
        vector, residual, iterations = _levenberg(model, names, prior, info, vector)
        total_iterations += iterations
        if round_index == DOOR_ROUNDS or not groups:
            break
        for group in groups:
            model.set_doors(group, model.door_costs(vector, group))

    # Unsicherheit: Information der Messungen (mit tatsaechlichem Fehler und
    # Korrelation der ueberlappenden Vorhersagen) plus Vorwissen
    raw = [x * SIGMA_ASSUMED for g, values in residual.items() if not g.startswith("_") for x in values]
    rms = math.sqrt(sum(x * x for x in raw) / len(raw)) if raw else 0.0
    sigma = max(SIGMA_MIN, rms)
    columns = model.jacobian(vector, residual)
    jtj, _ = _normal(columns, residual)
    scale = (SIGMA_ASSUMED / sigma) ** 2 / CORRELATION
    posterior = [[jtj[i][j] * scale + info[i][j] for j in range(n)] for i in range(n)]
    covariance = _inverse(posterior) or [[0.0] * n for _ in range(n)]
    rms_rooms = {}
    for room in rooms:
        values = residual.get(room) or []
        if values:
            rms_rooms[room] = math.sqrt(sum(x * x for x in values) / len(values)) * SIGMA_ASSUMED
    # Werte am Rand des Rechenbereichs melden (dann passt das Modell nicht)
    limits = []
    for (room, key), value in zip(names, vector):
        low, high = BOUNDS[key]
        if value <= low + 1e-6 or value >= high - 1e-6:
            limits.append(f"{room or 'Anlage'}: {key} an der Grenze")
    # Vorhersageguete je Raum wie die Pruefung "kalibriert": 2 h voraus, mit
    # denselben Gleichungen, Nachbarn, Tueren und Versorgungsanteilen wie die
    # Anpassung (bis 0.6 rechnete die Pruefung ohne Nachbarn und mit einem
    # anderen Pufferstand und lag deshalb beim Heizen um mehrere Kelvin daneben)
    check = _check(model, vector)
    doors = {}
    for group in groups:
        series = model.doors[group]
        members = sorted(r for r, g in model.group.items() if g == group)
        doors[group] = {
            "raeume": members,
            "offen_anteil": round(sum(series) / len(series), 2) if series else None,
            "zuletzt": "offen" if series and series[-1] else "zu",
        }
    return FitResult(
        names=names,
        values={name: _to_natural(name[1], v) for name, v in zip(names, vector)},
        sigma={name: math.sqrt(max(covariance[i][i], 0.0)) for i, name in enumerate(names)},
        info={names[i]: {names[j]: posterior[i][j] for j in range(n) if posterior[i][j]} for i in range(n)},
        covariance=covariance,
        rms=rms,
        rms_rooms=rms_rooms,
        residuals=len(raw),
        iterations=total_iterations,
        start=data.rows[0]["t"],
        end=data.rows[-1]["t"],
        extra={"limits": limits, "doors": doors, "check": check},
    )


def _check(model: _Model, vector: list[float]) -> dict[str, dict[str, Any]]:
    """Mittlerer Fehler je Raum 2 h voraus, getrennt mit und ohne Heizen."""
    rooms, e_buf = model.params(vector)
    lack, _ = model.lacks(rooms, e_buf, {room: model.heats(room, params) for room, params in rooms.items()})
    result = {}
    for room in model.rooms:
        heat, idle = [], []
        split = model.split.get(room, 0)
        for s, k, error, heated in model.room_residuals(room, rooms[room], lack, detail=True):
            # nach einem Fuehlerwechsel zaehlt nur, wie gut der neue Fuehler vorhergesagt wird
            if k == CHECK_HORIZON and s >= split:
                (heat if heated else idle).append(abs(error))
        result[room] = {
            "idle": round(sum(idle) / len(idle), 3) if idle else None,
            "idle_n": len(idle),
            "heat": round(sum(heat) / len(heat), 3) if heat else None,
            "heat_n": len(heat),
        }
    return result


def evaluate(data: FitInput, values: dict[Name, float], since: float) -> dict[str, dict[str, Any]]:
    """Angepasste Werte an Messpunkten pruefen, die nicht in der Anpassung waren.

    Vorhersagen 2 h voraus ab 'since' (alle 30 min, nicht ausgeduennt); die
    Messpunkte davor sind nur Vorgeschichte. Tueren gelten als offen (der
    Tuerzustand wird im Pruefzeitraum nicht geschaetzt; fuer alle verglichenen
    Fenster gleich). Fuer den Fenstervergleich.
    """
    rooms = sorted({r for r, _ in values if r is not None} & {room for row in data.rows for room in row["r"]})
    names = [name for name in values if name[0] is None or name[0] in rooms]
    if not rooms or (None, "e_buf") not in values:
        return {}
    model = _Model(data, names, since=since, thin=False)
    vector = [_to_internal(k, values[(r, k)]) for r, k in names]
    return _check(model, vector)


def room_states(
    rows: list[dict[str, Any]], rooms: dict[str, RoomParams], changes: dict[str, float] | None = None
) -> dict[str, dict[str, float]]:
    """Nicht messbarer Zustand je Raum am Ende der Messpunkte (Startwert der Planung):
    wall (Temperatur der Waende), heat (Waerme im Heizkoerper), seen (davon am Fuehler sichtbar)."""
    known = [room for room in rooms if any(room in row["r"] for row in rows)]
    if not known:
        return {}
    model = _Model(FitInput(rows, {}, None, 0.0, changes=changes or {}), [(room, "a") for room in known])
    params = {room: rooms[room] for room in known}
    heats = {room: model.heats(room, p) for room, p in params.items()}
    lack, _ = model.lacks(params, PlantParams().e_buf, heats)
    result = {}
    for room, p in params.items():
        course = model._course(room, p, lack)
        if course[2][-1] is not None and any(t is not None for t in model.series[room][0]):
            result[room] = {"heat": course[0][-1], "seen": course[1][-1], "wall": course[2][-1]}
    return result


def new_heat_starts(data: FitInput, room: str) -> list[int]:
    """Vorhersagestarts mit Heizen, die der neue Fuehler gemessen hat (Index der Messpunkte)."""
    model = _Model(data, [(room, "a")], thin=False)
    split = model.split.get(room)
    if split is None:
        return []
    valves = model.series[room][1]
    heat_from = HEATING_SHARE * data.tops.get(room, 1.0)
    return [
        s for s in model.starts(room)
        if s >= split and any(v is not None and v >= heat_from for v in valves[s : s + CHECK_HORIZON])
    ]


def choose_translation(data: FitInput, room: str) -> dict[str, Any]:
    """Alte Messwerte eines Raums nach einem Fuehlerwechsel umrechnen oder weglassen?

    Entscheidung an Messwerten des neuen Fuehlers, die keine der beiden
    Anpassungen kennt: angepasst wird bis zur Mitte der Heizstarts nach dem
    Wechsel, geprueft an der zweiten Haelfte. Ohne genug Heizen am neuen Fuehler
    (SENSOR_MIN_HEAT) zaehlen von den alten Messwerten nur die Ruhephasen.
    """
    heat = new_heat_starts(data, room)
    result: dict[str, Any] = {"verfahren": "nur Ruhephasen", "heizstarts": len(heat)}
    if len(heat) < SENSOR_MIN_HEAT:
        return result
    since = data.rows[heat[len(heat) // 2]]["t"]
    known = [row for row in data.rows if row["t"] < since]
    # Beide Anpassungen starten gleich (ohne die letzte): sonst haette eine Vorsprung
    scores: dict[str, float] = {}
    for label, translate in (("nur Ruhephasen", data.translate - {room}), ("umgerechnet", data.translate | {room})):
        fitted = fit(replace(data, rows=known, translate=translate, start=None))
        if fitted is None:
            continue
        check = evaluate(replace(data, translate=set()), fitted.values, since).get(room) or {}
        if check.get("heat") is None:
            continue
        # beim Heizen zaehlt doppelt: das braucht die Planung (wie im Fenstervergleich)
        scores[label] = 2 * check["heat"] + (check.get("idle") or 0.0)
        result[f"fehler_{label.lower().replace(' ', '_')}_k"] = check["heat"]
    if len(scores) == 2 and scores["umgerechnet"] < scores["nur Ruhephasen"]:
        result["verfahren"] = "umgerechnet"
    return result


def forget(info: dict[Name, dict[Name, float]], days: float) -> dict[Name, dict[Name, float]]:
    """Vorwissen altern lassen: aeltere Messungen zaehlen weniger."""
    factor = DAY_FORGET ** max(days, 0.0)
    return {a: {b: v * factor for b, v in row.items()} for a, row in info.items()}


# ---------------------------------------------------------- Versuchsplanung


@dataclass
class Candidate:
    label: str
    rooms: list[str]


def _simulate_run(
    rooms: dict[str, RoomParams],
    plant: PlantParams,
    heated: list[str],
    target: float,
    others: float,
    start: float | dict[str, dict[str, float]],
    outside: float,
    groups: dict[str, str] | None = None,
) -> tuple[list[dict[str, Any]], float | None]:
    """Testlauf im Modell (Tueren offen) als Messpunkte, wie sie ein echter Lauf lieferte.

    Liefert (Messpunkte, Dauer bis alle warm in h). Der Lauf endet, wenn alle warm sind,
    spaetestens nach RUN_LIMIT_H (Dauer dann None); aufgezeichnet werden hoechstens
    RUN_RECORD_H und danach AFTER_RUN_H Auskuehlen. start: Temperatur ueberall oder je Raum
    {"temp", "wall", "heat", "seen"} (Stand von jetzt)."""
    state = PlantState(plant.e_buf)
    first = {r: start.get(r, {}) if isinstance(start, dict) else {"temp": start} for r in rooms}
    radiators = {
        r: Radiator(p, STEP_H, heat=first[r].get("heat"), seen=first[r].get("seen")) for r, p in rooms.items()
    }
    air = {r: first[r].get("temp", 14.0) - radiators[r].shown for r in rooms}
    walls = {r: first[r].get("wall", air[r]) for r in rooms}
    positions = {r: 0.0 for r in rooms}
    groups = groups or {}
    rows: list[dict[str, Any]] = []
    done = None
    after = 0
    for step in range(int((RUN_LIMIT_H + AFTER_RUN_H) / STEP_H)):
        before = dict(air)
        shown = {r: before[r] + radiators[r].shown for r in rooms}
        if done is None and step and all(shown[r] >= target - 0.5 for r in heated):
            done = step * STEP_H
        if done is not None or step * STEP_H >= RUN_LIMIT_H:
            after += 1
            if after * STEP_H > AFTER_RUN_H:
                break
        exchange = {}
        for room, params in rooms.items():
            near = [before[r] for r in rooms if r != room and groups.get(r) and groups.get(r) == groups.get(room)]
            exchange[room] = (
                params.k * (sum(near) / len(near) - before[room]) if params.k > 0 and near else 0.0
            ) + params.c * (walls[room] - before[room])
        valves = {}
        for room, params in rooms.items():
            setpoint = target if room in heated and not after else others
            hold = hold_opening(params, before[room], outside, exchange[room])
            wanted = valve(setpoint, shown[room], params.curve, hold)
            valves[room] = positions[room] = plant.follow(positions[room], wanted, STEP_H)
        demands = [(plant.demand(rooms[r], valves[r], before[r]), rooms[r].m) for r in rooms]
        on = state.boiler_on and state.on_for >= plant.t_start
        _, share = plant_step(sum(d for d, _ in demands), plant, state, STEP_H)
        lack = shortage(demands, share)
        if step * STEP_H < RUN_RECORD_H or after:
            rows.append(
                {
                    "t": len(rows) * STEP_H * 3600, "o": outside, "p": plant.power if on else 0.0, "lack": lack,
                    "r": {r: [shown[r], valves[r], None] for r in rooms},
                }
            )
        for room, params in rooms.items():
            heat = radiators[room].push(valves[room], drive(params, lack, before[room]))
            walls[room] = wall_step(walls[room], before[room], params, STEP_H)
            air[room] += (params.b * heat - params.a * (before[room] - outside) + exchange[room]) * STEP_H
    return rows, done


def rank_experiments(
    result: FitResult,
    curves: dict[str, tuple[float, ...]],
    t_start: float,
    candidates: list[Candidate],
    outside: float,
    target: float = 21.0,
    others: float = 10.0,
    start: float | dict[str, dict[str, float]] = 14.0,
    groups: dict[str, str] | None = None,
    plant: PlantParams | None = None,
) -> list[dict[str, Any]]:
    """Moegliche Testlaeufe nach Informationsgewinn ordnen (D-optimal).

    Gewinn = halbe Differenz von log det der Information mit und ohne den Lauf;
    1,0 heisst: das Volumen der Unsicherheit schrumpft um den Faktor e. Der simulierte Lauf
    wird wie ein gemessener ausgewertet (gleiche Vorhersagen, gleiche Gewichte). Laeufe, die
    laut Modell nicht alle Raeume warm bekommen, stehen am Ende.
    """
    names = [name for name in result.names if name[1] != "excess"]  # alter Fuehler: misst nicht mehr
    n = len(names)
    vector = [_to_internal(k, result.values[(r, k)]) for r, k in names]
    posterior = [[result.info.get(a, {}).get(b, 0.0) for b in names] for a in names]
    base_logdet = _logdet(posterior)
    known = _inverse(posterior)
    if base_logdet is None or known is None:
        return []
    model = _Model(FitInput([], {}, None, t_start), names)
    rooms, e_buf = model.params(vector)
    rooms = {room: replace(params, curve=curves.get(room)) for room, params in rooms.items()}
    plant = plant or PlantParams(e_buf=e_buf, t_start=t_start)
    tops = {room: max(max(params.curve or (1.0,)), 0.1) for room, params in rooms.items()}
    scale = (SIGMA_ASSUMED / max(SIGMA_MIN, result.rms)) ** 2 / CORRELATION
    ranked = []
    for candidate in candidates:
        rows, done = _simulate_run(rooms, plant, candidate.rooms, target, others, start, outside, groups)
        run = _Model(FitInput(rows, {}, None, t_start, groups=groups or {}, tops=tops), names)
        # Die Laeufe messen den Speicherfuehler mit: der Mangel ist bekannt
        run.measured_lack = [row["lack"] for row in rows]
        run.boiler = [None] * len(rows)
        columns = run.jacobian(vector, run.residuals(vector))
        added, _ = _normal(columns, {g: [0.0] * len(v) for g, v in run.residuals(vector).items()})
        total = [[posterior[i][j] + added[i][j] * scale for j in range(n)] for i in range(n)]
        logdet = _logdet(total)
        gain = 0.5 * (logdet - base_logdet) if logdet is not None else 0.0
        after = _inverse(total)
        improved = []
        if after is not None:
            for i, name in enumerate(names):
                if known[i][i] > 0:
                    improved.append((1 - math.sqrt(max(after[i][i], 0.0) / known[i][i]), name))
        improved.sort(key=lambda item: item[0], reverse=True)
        ranked.append(
            {
                "label": candidate.label,
                "rooms": candidate.rooms,
                "gain": round(gain, 2),
                "hours": None if done is None else round(done, 1),
                "improves": [
                    {"raum": r or "Anlage", "groesse": k, "unsicherheit_minus_prozent": round(100 * f)}
                    for f, (r, k) in improved[:3]
                    if f > 0.05
                ],
            }
        )
    ranked.sort(key=lambda item: (item["hours"] is None, -item["gain"]))
    return ranked


def candidates_for(rooms: dict[str, RoomParams]) -> list[Candidate]:
    """Sinnvolle Testlaeufe: jeder Raum allein, der groesste (meiste Leistung)
    mit jedem anderen, alle ausser einem, alle zusammen."""
    if not rooms:
        return []
    load = {r: p.demand(max(p.curve or (1.0,))) for r, p in rooms.items()}
    order = sorted(rooms, key=lambda r: load[r], reverse=True)
    result = [Candidate(f"{r} allein", [r]) for r in order]
    result += [Candidate(f"{order[0]} und {r}", [order[0], r]) for r in order[1:]]
    if len(order) >= 3:
        result += [Candidate(f"alle außer {r}", [x for x in order if x != r]) for r in order]
        result.append(Candidate("alle zusammen", order))
    return result


def duration_uncertainty(result: FitResult, room: str, base: RoomParams, plant: PlantParams, minutes) -> float:
    """Relative Unsicherheit der Aufheizdauer eines Raums (aus a, b, d und deren Kovarianz).

    minutes(params) -> Aufheizdauer allein in Minuten.
    """
    keys = [k for k in DURATION_KEYS if (room, k) in result.values]
    index = {name: i for i, name in enumerate(result.names)}
    reference = minutes(base)
    if reference <= 0:
        return 0.0
    grad = []
    for key in keys:
        value = getattr(base, key)
        step = 0.05
        changed = replace(base, **{key: math.exp(math.log(value) + step) if key in LOG_KEYS else value + step})
        grad.append((minutes(changed) - reference) / reference / step)
    var = 0.0
    for i, ki in enumerate(keys):
        for j, kj in enumerate(keys):
            var += grad[i] * grad[j] * result.covariance[index[(room, ki)]][index[(room, kj)]]
    return math.sqrt(max(var, 0.0))
