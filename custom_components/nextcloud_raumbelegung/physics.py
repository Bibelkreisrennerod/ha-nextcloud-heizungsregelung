"""Physikalisches Modell der Anlage (reine Logik, ohne Home Assistant).

Raeume (je Raum r, Zeit in Stunden):

    dT_r/dt = b_r * h_r(t - d_r) - a_r * (T_r - T_aussen) + k_r * o_g * (Tn_r - T_r)
              + c_r * (W_r - T_r)
    dW_r/dt = c_r * r_r * (T_r - W_r)

    a_r  Auskuehlkonstante (1/h): Waermeverlust / Waermespeicher des Raums
    b_r  Aufheizrate bei offenen Ventilen und voller Versorgung (K/h)
    h_r  gelieferte Waerme, 0..1 = Kennlinie(Ventilstellung) x Versorgungsanteil.
         Kennlinie ab 0.7.5: ((1 - exp(-u/s_r)) / (1 - exp(-1/s_r))) ** gamma_r,
         s_r und gamma_r gelernt. Kleines s_r: schon ein wenig geoeffnetes
         Ventil gibt fast die volle Waerme (gemessen 2.-12.12.2026: Saal,
         Kueche, Sonntagsschulraum); grosses s_r: Potenz u ** gamma_r wie bis
         0.7.2 (Nebenraeume eher proportional oder darueber).
    k_r  Waermeaustausch mit den Nachbarraeumen der Gruppe (1/h), Tn_r deren
         mittlere Temperatur, o_g Tuerzustand der Gruppe (1 offen, 0 zu; wird
         in der Anpassung je halbe Stunde geschaetzt, in der Planung zaehlt
         vorsichtig nur der Verlust)
    W_r  Temperatur von Waenden, Boden und Einrichtung (nicht messbar, aus dem
         Verlauf der Raumtemperatur fortgeschrieben), c_r Waermeuebergang Luft -
         Waende (1/h), r_r Waermespeicher der Luft im Verhaeltnis zu dem der
         Waende. Ab 0.9: nach dem Heizen faellt die Temperatur erst schnell
         (Luft gibt an die kalten Waende ab), dann langsam; mit nur einem
         Speicher ging beides nicht zugleich (Messungen 12.-22.12.2026: Fehler
         2 h voraus ohne Heizen im Mittel 0,45 -> 0,33 K)
    d_r  Totzeit (h): so lange dauert es, bis Waerme aus geoeffneten Ventilen
         am Temperaturfuehler ankommt (Heizkoerper aufwaermen, Luft umwaelzen)

Heizkoerper als eigener Speicher (ab 0.10, class Radiator): Bei offenem Ventil
stroemt heisses Wasser nach, der Heizkoerper ist in Minuten heiss; ist es zu, gibt
er seine Waerme nur noch an die Luft ab und wirkt ein bis zwei Stunden nach.
H_r = Uebertemperatur des Heizkoerpers (1 = volle Waerme):

    dH_r/dt = f_r * u ** gamma_r * (Versorgung_r - H_r) - H_r / tau_r
    h_r = H_r;  Versorgung_r = supplied(...) + (20 - T_r) / 40

    f_r   Durchfluss bei offenem Ventil (1/h), gamma_r Kruemmung der Ventilkennlinie
    tau_r Zeit, in der ein abgesperrter Heizkoerper auskuehlt (h)

Daraus folgt die Saettigung von selbst: bei grossem f_r heizt schon ein wenig
geoeffnetes Ventil fast voll. Ein warmer Raum bekommt aus demselben Heizkoerper
weniger Waerme (40 K Abstand zwischen Heizwasser und Raum bei 20 Grad).

Anzeige und Raumluft (ab 0.10): Ein Thermostat am Heizkoerper misst dessen Waerme mit:

    Anzeige = T_r + probe_r * S_r;   dS_r/dt = (H_r - S_r) / probe_lag_r

Nebenraum (gross) am 19.12.2026: der Fuehler am Heizkoerper zeigte 23 Grad, mit den
Werten des spaeteren Wandthermostats nachgerechnet hatte der Raum etwa 16. Soll,
Ventilregelung und "warm" beziehen sich weiter auf die Anzeige. Messungen 18.-28.12.2026,
Vorhersage 2 h voraus an Tagen, die nicht in der Anpassung waren, Mittel der sechs
Raeume: beim Heizen 1,85 -> 0,66 K, ohne Heizen 0,42 -> 0,32 K.

Kessel und Puffer (Leistungen in Vielfachen der Kessel-Dauerleistung):

    w_r  Leistungsbedarf des Raums bei offenen Ventilen (1.0 = genau die
         Dauerleistung des Kessels; der Saal liegt darueber)
    D    = sum(w_r * Ventil_r), gesamter Bedarf
    E    Pufferreserve in Kessel-Stunden (Energie, die der Puffer ueber dem
         nutzbaren Mindestniveau abgeben kann)

Ist der Puffer voll, bekommt jeder Raum, was er braucht; die Luecke zum
Kessel deckt der Puffer. Wird er leer, sinkt der Vorlauf und alle offenen
Raeume teilen sich die Kesselleistung, aber nicht gleichmaessig (ab 0.9): Raum
r bekommt 1 - (1 - m_r) * Mangel, m_r = Waermeanteil bei leerem Puffer (gemessen:
Kueche 0,6, Saal 0,4, Nebenraeume und Vorraum fast 0). Der Mangel (0..1) folgt aus
der Energiebilanz (shortage) oder direkt aus dem Fuehler im Speicher
(tank_level). Der Kessel springt an, wenn der
Puffer unter 90 % faellt, und liefert erst nach seiner Anlaufzeit.

Ventilkennlinie: Die Homematic-Thermostate regeln selbst (PI-Regler, der
aus frueheren Heizvorgaengen lernt) und oeffnen das Ventil fast nie ganz;
jeder Heizkoerper hat seine eigene Hoechstoeffnung (gemessen am 19.11.2026:
Saal 48 %, Nebenraum gross 83 %). Das Modell beschreibt das je Raum mit einer
gelernten Kennlinie: Ventilstellung beim Aufheizen an Stuetzstellen der
Abweichung Soll minus Ist (CURVE_DEV), dazwischen linear. Weil der Regler
einen I-Anteil hat, haelt er einen Raum auf Dauer genau am Sollwert, solange
die Hoechstoeffnung reicht. Im Modell oeffnet das Ventil deshalb um die
Halte-Oeffnung (a * (Raum - aussen) / b) herum: unter dem Sollwert
mindestens so weit wie die Halte-Oeffnung plus den Anstieg der Kennlinie
ueber ihren Wert am Sollwert, darueber entsprechend weniger (siehe valve). Ohne Messwerte gilt
PRIOR_SHAPE, ebenfalls aus diesen Messungen: am Sollwert halb offen, voll ab
2,5 K darunter, zu ab 0,5 K darueber. b und w gelten je Einheit
Ventilstellung (1.0 = 100 %), wie sie die Thermostate melden.
"""

from __future__ import annotations

from bisect import bisect_right
import math
from collections import deque
from dataclasses import dataclass
from functools import lru_cache

REACH_TOLERANCE = 0.5  # "warm" = Sollwert minus diese Kelvin
# Speicherfuehler ("Warmwasser" in StokerCloud, Grad): darueber voll versorgt, darunter
# leer. 12.-22.12.2026: er faellt binnen einer Stunde von 57 auf 25 Grad, waehrend die
# Raeume trotz offener Ventile kaum waermer werden, und steigt danach wieder auf ueber 60.
# Mit 60/35 statt 55/28 sagt das Modell ab 0.10 genauer voraus (18.-28.12.2026).
TANK_FULL = 60.0
TANK_EMPTY = 35.0
ROOM_REF = 20.0  # Raumtemperatur, auf die sich die Aufheizrate b bezieht (Grad)
WATER_SPAN = 40.0  # Abstand Heizwasser - Raum bei ROOM_REF und voller Versorgung (K)

# Stuetzstellen der Ventilkennlinie: Abweichung Soll minus Ist (K)
CURVE_DEV = (-1.0, -0.5, 0.0, 0.5, 1.0, 1.5, 2.0, 2.5, 3.0, 4.0)


def _prior_shape(dev: float) -> float:
    if dev <= -0.5:
        return 0.0
    if dev < 0.0:
        return 0.5 + dev
    return min(0.5 + 0.2 * dev, 1.0)


# Startform relativ zur Hoechstoeffnung (Messungen Saal und Nebenraum gross)
PRIOR_SHAPE = tuple(_prior_shape(x) for x in CURVE_DEV)


@dataclass
class RoomParams:
    """Gelernte Eigenschaften eines Raums."""

    a: float = 0.05  # 1/h  (Auskuehlzeitkonstante 1/a = 20 h)
    b: float = 2.0  # K/h
    w: float = 0.3  # Anteil der Kessel-Dauerleistung
    d: float = 0.15  # Totzeit in h (9 min)
    # Traegheit der Heizkoerper in h: Wasser und Stahl speichern Waerme, sie
    # kommt verzoegert an und wirkt nach dem Schliessen noch nach (Saal am
    # 20.11.2026 gemessen: etwa 35 min, dazu 10 min Totzeit)
    tau: float = 0.0
    # Ventilstellung 0..1 an den Stuetzstellen CURVE_DEV; None = PRIOR_SHAPE
    curve: tuple[float, ...] | None = None
    # Ventilstellung -> Waerme: Anteil = Oeffnung ** gamma (1.0 = proportional)
    gamma: float = 1.0
    # Saettigung (ab 0.7.3): Anteil = ((1 - exp(-u/sat)) / (1 - exp(-1/sat))) ** gamma;
    # None = reine Potenz (Simulation der "wahren" Physik, Startwerte)
    sat: float | None = None
    # Waermeaustausch mit den Nachbarraeumen (1/h) bei offenen Tueren
    k: float = 0.0
    # Nur fuer Messwerte vor einem Fuehlerwechsel (estimation.py): so viel K zeigte
    # der alte Fuehler am Heizkoerper bei voller Waermeabgabe mehr an als der Raum
    excess: float = 0.0
    c: float = 0.0  # Waermeuebergang Luft - Waende (1/h); 0 = nur ein Speicher
    r: float = 0.15  # Speicher der Luft / Speicher der Waende
    m: float = 0.0  # Waermeanteil bei leerem Puffer (ueberall 0 = gleichmaessig verteilt)
    # Heizkoerper als Speicher (ab 0.10): Durchfluss bei offenem Ventil (1/h); tau ist dann
    # die Auskuehlzeit des abgesperrten Heizkoerpers. None = Kennlinie und Traegheit wie bisher
    # (Einzelschaetzungen vor der ersten Anpassung)
    flow: float | None = None
    probe: float = 0.0  # K, die der Fuehler bei voller Waermeabgabe mehr anzeigt als der Raum hat
    probe_lag: float = 0.2  # h, so verzoegert sieht der Fuehler die Waerme des Heizkoerpers

    def heat(self, opening: float) -> float:
        """Anteil der vollen Heizkoerperleistung bei dieser Ventilstellung."""
        if opening <= 0:
            return 0.0
        if self.flow is not None:  # stationaer: Zufluss gegen Abgabe
            inflow = self.flow * opening**self.gamma
            return inflow / (inflow + 1.0 / max(self.tau, 1e-3))
        if self.sat is not None:
            s = max(self.sat, 1e-3)
            opening = min((1.0 - math.exp(-opening / s)) / (1.0 - math.exp(-1.0 / s)), 1.0)
        return opening**self.gamma

    def opening_for(self, fraction: float) -> float:
        """Ventilstellung, die diesen Anteil der vollen Waerme liefert (Umkehrung
        von heat; ab dem vollen Anteil waechst sie ueber 1 hinaus weiter, die
        Kennlinie des Thermostats begrenzt dann auf die Hoechstoeffnung)."""
        if fraction <= 0:
            return 0.0
        if self.flow is not None:
            if fraction >= self.heat(1.0):
                return max(1.0, fraction)
            inflow = fraction / (1.0 - fraction) / max(self.tau, 1e-3)
            return (inflow / self.flow) ** (1.0 / self.gamma)
        if self.sat is not None and fraction >= 1.0:
            return fraction
        base = fraction ** (1.0 / self.gamma) if self.gamma > 0 else fraction
        if self.sat is None:
            return base
        s = max(self.sat, 1e-3)
        return -s * math.log(1.0 - base * (1.0 - math.exp(-1.0 / s)))

    def demand(self, opening: float) -> float:
        """Leistungsbedarf (Vielfache der Kessel-Dauerleistung) bei dieser Ventilstellung."""
        return self.w * self.heat(opening)

    def heat_loss(self, delta: float = 20.0) -> float:
        """Temperaturverlust in K/h bei 'delta' Kelvin Unterschied nach aussen."""
        return self.a * delta


@dataclass
class PlantParams:
    """Gelernte Eigenschaften von Kessel und Puffer."""

    e_buf: float = 0.6  # Kessel-Stunden
    t_start: float = 0.33  # Anlaufzeit des Kessels in h
    p_max_kw: float = 30.0  # Dauerleistung in kW (nur fuer die Anzeige)
    # So viel davon liefert der Kessel unter Volllast wirklich (aus der gemessenen Leistung)
    power: float = 1.0
    # Aus nachgespielten Aufheizphasen gelernt (replay.py, ab 0.10.3); Vorgaben = ohne:
    load: float = 1.0  # so viel ziehen die Raeume wirklich, Vielfaches ihres w
    valve_lag: float = 0.0  # h, Zeitkonstante, mit der die Ventile oeffnen
    soft: float = 0.25  # unter diesem Anteil von e_buf wird der Vorlauf kaelter
    uptake: bool = False  # ein warmer Raum zieht weniger (wie drive)

    def demand(self, params: RoomParams, opening: float, air: float) -> float:
        """Leistung, die ein Raum bei dieser Ventilstellung und Raumluft zieht."""
        result = params.demand(opening) * self.load
        if self.uptake and params.flow is not None:
            result *= max(1.0 + (ROOM_REF - air) / WATER_SPAN, 0.1)
        return result

    def follow(self, current: float, wanted: float, dt: float) -> float:
        """Ventilstellung nach dt Stunden: oeffnet verzoegert, schliesst sofort."""
        if self.valve_lag <= 0 or wanted <= current:
            return wanted
        return current + (wanted - current) * (1.0 - math.exp(-dt / self.valve_lag))


@dataclass
class PlantState:
    """Zustand von Kessel und Puffer."""

    e: float
    boiler_on: bool = False
    on_for: float = 0.0  # h seit Kesselstart

    def copy(self) -> PlantState:
        return PlantState(self.e, self.boiler_on, self.on_for)


def _interp(points: tuple[float, ...], dev: float) -> float:
    if dev <= CURVE_DEV[0]:
        return points[0]
    if dev >= CURVE_DEV[-1]:
        return points[-1]
    i = bisect_right(CURVE_DEV, dev) - 1
    f = (dev - CURVE_DEV[i]) / (CURVE_DEV[i + 1] - CURVE_DEV[i])
    return points[i] + f * (points[i + 1] - points[i])


def valve(
    setpoint: float | None,
    temp: float,
    curve: tuple[float, ...] | None = None,
    hold: float | None = None,
) -> float:
    """Ventilstellung 0..1 laut Kennlinie des Raums.

    hold: Ventilstellung, mit der die aktuelle Temperatur gerade gehalten wird
    (a * (Raum - aussen) / b). Ohne hold gilt die Kennlinie allein.
    Mit hold (I-Anteil des Reglers): unter dem Sollwert die Kennlinie, aber
    mindestens hold plus deren Anstieg ueber den Wert am Sollwert; ueber dem
    Sollwert hold abzueglich des Abfalls der Kennlinie. Am Sollwert also genau
    hold: der Raum bleibt dort stehen. Hoechstens bis zur Hoechstoeffnung.
    """
    if setpoint is None:
        return 0.0
    points = curve or PRIOR_SHAPE
    dev = setpoint - temp
    opening = _interp(points, dev)
    if hold is None:
        return opening
    around_hold = hold + opening - _interp(points, 0.0)
    if dev > 0:
        opening = max(opening, around_hold)
    else:
        opening = around_hold
    return min(max(opening, 0.0), max(points))


def hold_opening(params: RoomParams, temp: float, outside: float, exchange: float = 0.0) -> float:
    """Ventilstellung, mit der die Temperatur gerade gehalten wird.

    exchange: Waermeaustausch mit den Nachbarn (K/h, negativ = Verlust); den
    gleicht der I-Anteil des Thermostats genauso aus wie den Verlust nach aussen.
    """
    if params.b <= 0:
        return 0.0
    needed = (params.a * (temp - outside) - exchange) / params.b  # Waermeanteil
    if needed <= 0:
        return 0.0
    if params.flow is not None:
        needed /= max(drive(params, 0.0, temp), 0.05)
    return params.opening_for(needed)


def plant_step(
    demand: float, plant: PlantParams, state: PlantState, dt: float, measured: float | None = None
) -> tuple[float, float]:
    """Kessel und Puffer um dt Stunden fortschreiben.

    measured: tatsaechliche Kesselleistung (Anteil der Nennleistung, StokerCloud);
    ohne sie springt der Kessel im Modell an, wenn der Puffer unter 90 % faellt,
    und liefert plant.power.
    Liefert (gelieferte Leistung, Versorgungsanteil 0..1) und veraendert state.
    """
    if plant.e_buf <= 0:
        state.e = 0.0
    if measured is not None:
        boiler = max(measured, 0.0)
        if (boiler > 0.02) != state.boiler_on:
            state.boiler_on = boiler > 0.02
            state.on_for = 0.0
    else:
        if not state.boiler_on and state.e < 0.9 * plant.e_buf:
            state.boiler_on = True
            state.on_for = 0.0
        boiler = plant.power if state.boiler_on and state.on_for >= plant.t_start else 0.0
    # Je leerer der Puffer, desto kaelter der Vorlauf: im unteren Viertel
    # deckt er die Luecke zum Kessel nur noch anteilig.
    quality = min(max(state.e / (plant.soft * plant.e_buf), 0.0), 1.0) if plant.e_buf > 0 else 0.0
    if demand <= boiler:
        supply = demand
    else:
        supply = boiler + quality * (demand - boiler)
    share = supply / demand if demand > 1e-9 else 1.0
    state.e = min(max(state.e + (boiler - supply) * dt, 0.0), plant.e_buf)
    if state.boiler_on:
        state.on_for += dt
        if measured is None and state.e >= plant.e_buf - 1e-9 and demand < plant.power:
            state.boiler_on = False
    return supply, share


def tank_level(temp: float | None, full: float = TANK_FULL, empty: float = TANK_EMPTY) -> float | None:
    """Versorgung laut Speicherfuehler: 1 = voll, 0 = leer."""
    if temp is None:
        return None
    return min(max((temp - empty) / (full - empty), 0.0), 1.0)


def shortage(demands: list[tuple[float, float]], share: float) -> float:
    """Mangel 0..1, mit dem die Raeume zusammen genau share ihres Bedarfs bekommen.

    demands: (Bedarf, m) je Raum. Mit m = 0 ueberall bekommt jeder genau share.
    """
    if share >= 1.0:
        return 0.0
    total = sum(d for d, _ in demands)
    flexible = sum(d * (1.0 - m) for d, m in demands)
    if flexible <= 1e-9:
        return 1.0 if total > 1e-9 else 0.0
    return min((1.0 - share) * total / flexible, 1.0)


def supplied(params: RoomParams, lack: float) -> float:
    """Anteil des Bedarfs, den ein Raum bei diesem Mangel bekommt."""
    return 1.0 - (1.0 - params.m) * lack


def drive(params: RoomParams, lack: float, air: float) -> float:
    """Versorgung eines Heizkoerpers: Mangel und, ab 0.10, die Raumtemperatur (ein warmer
    Raum nimmt weniger Waerme ab)."""
    supply = supplied(params, lack)
    if params.flow is None:
        return supply
    return max(supply + (ROOM_REF - air) / WATER_SPAN, 0.0)


def wall_step(wall: float, temp: float, params: RoomParams, dt: float) -> float:
    """Temperatur der Waende um dt Stunden fortschreiben."""
    return wall + (temp - wall) * (1.0 - math.exp(-params.c * params.r * dt))


class Delay:
    """Weg der Waerme vom Ventil in den Raum: Totzeit, dann Traegheit.

    Totzeit: gibt den Wert zurueck, der vor 'dead' Stunden hineinging; liegt
    sie zwischen zwei Schritten, wird interpoliert. Traegheit (lag, Stunden):
    Verzoegerung erster Ordnung der Heizkoerper. Vor dem ersten Schritt gilt
    'initial' als Vorgeschichte (0 = Ventile waren zu).
    """

    def __init__(self, dead: float, dt: float, initial: float = 0.0, lag: float = 0.0) -> None:
        steps = max(dead, 0.0) / dt if dt > 0 else 0.0
        self._whole = int(steps)
        self._part = steps - self._whole
        self._history: deque[float] = deque([initial] * (self._whole + 2), maxlen=self._whole + 2)
        self._factor = 1.0 - math.exp(-dt / lag) if lag > 1e-6 and dt > 0 else 1.0
        self._state = initial

    def push(self, value: float) -> float:
        self._history.append(value)
        newer = self._history[-1 - self._whole]
        older = self._history[-2 - self._whole]
        delayed = (1.0 - self._part) * newer + self._part * older
        self._state += (delayed - self._state) * self._factor
        return self._state

    @property
    def state(self) -> float:
        """Waermeabgabe des Heizkoerpers im letzten Schritt."""
        return self._state


class Radiator:
    """Heizkoerper und Fuehler eines Raums: Ventil -> Waermeabgabe -> Anzeige.

    heat, seen: Zustand zu Beginn (Waerme im Heizkoerper; wie viel davon der Fuehler
    sieht); ohne Angabe eingeschwungen bei 'opening'. Ohne Durchfluss (flow None)
    gelten Kennlinie, Totzeit und Traegheit wie bis 0.9.
    """

    def __init__(
        self,
        params: RoomParams,
        dt: float,
        opening: float = 0.0,
        supply: float = 1.0,
        heat: float | None = None,
        seen: float | None = None,
    ) -> None:
        self._p = params
        self._dt = dt
        steady = params.heat(opening) * supply
        self.heat = steady if heat is None else heat
        self.seen = self.heat if seen is None else seen
        if params.flow is None:
            self._delay = Delay(params.d, dt, steady, params.tau)
        else:
            self._delay = Delay(params.d, dt, params.flow * max(opening, 0.0) ** params.gamma)
            self._cool = 1.0 / max(params.tau, 1e-3)
        self._follow = 1.0 - math.exp(-dt / max(params.probe_lag, 1e-3))

    def push(self, opening: float, supply: float) -> float:
        """Einen Schritt rechnen; liefert die mittlere Waermeabgabe (Anteil der vollen)."""
        p = self._p
        if p.flow is None:
            mean = self.heat = self._delay.push(p.heat(opening) * supply)
        else:
            inflow = self._delay.push(p.flow * opening**p.gamma if opening > 0 else 0.0)
            rate = inflow + self._cool
            target = inflow * supply / rate
            after = target + (self.heat - target) * math.exp(-rate * self._dt)
            mean = (self.heat + after) / 2
            self.heat = after
        self.seen += (mean - self.seen) * self._follow
        return mean

    @property
    def shown(self) -> float:
        """So viel K zeigt der Fuehler gerade mehr an, als der Raum hat."""
        return self._p.probe * self.seen


def room_step(
    temp: float, params: RoomParams, supply: float, outside: float, dt: float, exchange: float = 0.0
) -> float:
    """Raumtemperatur um dt Stunden fortschreiben (supply = h_r, 0..1;
    exchange = Waermeaustausch mit Nachbarn in K/h)."""
    return temp + (params.b * supply - params.a * (temp - outside) + exchange) * dt


def solo_minutes(
    params: RoomParams,
    plant: PlantParams,
    t_from: float = 14.0,
    t_to: float = 21.0,
    outside: float = 0.0,
    limit: float = 24 * 60,
    wall: float | None = None,
    heat: float = 0.0,
    seen: float | None = None,
) -> float:
    """Aufheizdauer eines Raums, der allein heizt (voller Puffer), in Minuten.

    t_from, t_to: angezeigte Temperaturen. wall: Temperatur der Waende zu Beginn (ohne
    Angabe wie die Raumluft). heat, seen: noch warmer Heizkoerper (class Radiator)."""
    state = PlantState(plant.e_buf)
    minutes, dt = 0.0, 5 / 60
    radiator = Radiator(params, dt, heat=heat, seen=seen)
    air = t_from - radiator.shown
    wall = air if wall is None else wall
    position = 0.0
    while air + radiator.shown < t_to - REACH_TOLERANCE and minutes < limit:
        flux = params.c * (wall - air)
        opening = valve(t_to, air + radiator.shown, params.curve, hold_opening(params, air, outside, flux))
        position = opening = plant.follow(position, opening, dt)
        _, share = plant_step(plant.demand(params, opening, air), plant, state, dt)
        wall = wall_step(wall, air, params, dt)
        # allein: der Raum bekommt genau den Versorgungsanteil
        supply = share if params.flow is None else max(share + (ROOM_REF - air) / WATER_SPAN, 0.0)
        air = room_step(air, params, radiator.push(opening, supply), outside, dt, flux)
        minutes += 5
    return minutes


@lru_cache(maxsize=256)
def _b_for(
    minutes: float,
    a: float,
    w: float,
    e_buf: float,
    t_start: float,
    d: float,
    curve: tuple[float, ...] | None,
    tau: float = 0.0,
    gamma: float = 1.0,
    sat: float | None = None,
    power: float = 1.0,
) -> float:
    plant = PlantParams(e_buf=e_buf, t_start=t_start, power=power)
    low, high = 0.05, 200.0
    for _ in range(40):
        mid = (low + high) / 2
        trial = RoomParams(a=a, b=mid, w=w, d=d, curve=curve, tau=tau, gamma=gamma, sat=sat)
        if solo_minutes(trial, plant, limit=minutes + 60) > minutes:
            low = mid
        else:
            high = mid
    return high


def b_for_minutes(
    minutes: float,
    a: float,
    w: float = 0.0,
    plant: PlantParams | None = None,
    d: float = 0.0,
    curve: tuple[float, ...] | None = None,
    tau: float = 0.0,
    gamma: float = 1.0,
    sat: float | None = None,
) -> float:
    """Aufheizrate b, mit der ein Raum allein in 'minutes' von 14 auf 21 Grad
    kommt (bei 0 Grad aussen, voller Puffer, mit Kessel- und Pufferbegrenzung).

    Damit wird aus einer angenommenen Vorheizzeit ein Startwert fuer b, der
    zur Planung passt: Ein Saal, der mehr zieht als der Kessel liefert,
    braucht die Zeit einschliesslich des leer werdenden Puffers.
    """
    plant = plant or PlantParams()
    return _b_for(
        round(max(minutes, 5.0) / 5) * 5,
        round(a, 3),
        round(w, 2),
        round(plant.e_buf, 2),
        round(plant.t_start, 2),
        round(min(d, minutes / 60 / 2), 2),
        tuple(round(v * 20) / 20 for v in curve) if curve else None,  # grob, damit der Cache greift
        round(tau, 2),
        round(gamma, 2),
        None if sat is None else round(sat, 3),
        round(plant.power, 2),
    )
