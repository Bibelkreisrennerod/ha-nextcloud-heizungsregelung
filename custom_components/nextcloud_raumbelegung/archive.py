"""Archiv aller Messpunkte (reine Logik, ohne Home Assistant).

Der Recorder von Home Assistant haelt meist nur 10 Tage. Die Messpunkte der
Steuerung (alle 5 min: Aussentemperatur, Vorlauf, Kesselleistung, Speicherfuehler, je Raum
Temperatur, Ventilstellung, Sollwert und Thermostat-Offset) werden deshalb
selbst aufbewahrt, bis zu ARCHIVE_DAYS Tage. Die gemeinsame Anpassung nimmt
daraus ihr Fenster (Einstellung "Anpassungsfenster"), der Fenstervergleich
prueft, ob ein laengeres Fenster genauer vorhersagt.

Gespeichert wird spaltenweise als ganze Zahlen mit fester Aufloesung (wie die
Messpunkte ohnehin gerundet sind: Temperatur 0,01 K, Ventil 0,1 %, Sollwert
0,1 K, ...), fehlende Werte als MISSING, und mit gzip gepackt. Ein Jahr mit
sechs Raeumen sind gut 6 MB im Speicher und wenige MB in der Datei. Die
Messpunkte haengen nicht vom Modell ab; bei einer Modellaenderung bleibt das
Archiv erhalten.
"""

from __future__ import annotations

from array import array
import gzip
import json
import struct
import threading
from typing import Any

ARCHIVE_DAYS = 365
MAGIC = b"NRA2"
MAGIC_OLD = b"NRA1"  # bis 0.8, ohne Speicherfuehler ("w")
SLOT = 300  # s: ein Messpunkt je 5-Minuten-Raster (Dubletten aus Historie und Live-Betrieb)
MISSING = -32768
# Aufloesung je Feld (Wert = Zahl / Faktor) und Rundung beim Lesen
POWER_MIN_ROWS = 72  # 6 h laufender Kessel, vorher ist die Volllast nicht bekannt
POWER_EVERY = 144  # alle 12 h neu bestimmen
PLANT_FIELDS = (("o", 10, 1), ("f", 10, 1), ("p", 1000, 3), ("w", 10, 1))
ROOM_FIELDS = ((100, 2), (1000, 3), (10, 1), (100, 2))  # Temperatur, Ventil, Sollwert, Offset


def _encode(value: Any, factor: int) -> int:
    if value is None:
        return MISSING
    return min(max(int(round(float(value) * factor)), -32767), 32767)


def _decode(code: int, factor: int, digits: int) -> float | None:
    return None if code == MISSING else round(code / factor, digits)


class RowArchive:
    """Messpunkte im Format des Lerners: {"t", "o", "f", "p", "w", "r": {Raum: [T, Ventil, Soll, Offset]}}."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._clear()
        self.changed = False  # seit dem letzten Speichern

    def _clear(self) -> None:
        self._t = array("d")
        self._plant = {key: array("h") for key, _, _ in PLANT_FIELDS}
        self._rooms: dict[str, list[array]] = {}
        self._power: tuple[int, float | None] | None = None  # boiler_power: (Laenge, Wert)

    # ------------------------------------------------------------- Zugriff

    def __len__(self) -> int:
        return len(self._t)

    @property
    def first(self) -> float | None:
        return self._t[0] if self._t else None

    @property
    def last(self) -> float | None:
        return self._t[-1] if self._t else None

    def days(self) -> float:
        return 0.0 if len(self._t) < 2 else (self._t[-1] - self._t[0]) / 86400

    def boiler_power(self) -> float | None:
        """Kesselleistung unter Volllast (Anteil der Nennleistung): 95-%-Quantil der Messpunkte
        mit laufendem Kessel; None, solange er weniger als POWER_MIN_ROWS davon gibt."""
        with self._lock:
            if self._power is None or len(self._t) - self._power[0] >= POWER_EVERY or len(self._t) < self._power[0]:
                running = sorted(p for p in self._plant["p"] if p != MISSING and p >= 20)
                value = running[int(0.95 * (len(running) - 1))] / 1000 if len(running) >= POWER_MIN_ROWS else None
                self._power = (len(self._t), value)
            return self._power[1]

    def count_since(self, since: float) -> int:
        with self._lock:
            return len(self._t) - self._index(since)

    def _index(self, moment: float) -> int:
        """Erster Index mit t >= moment (binaere Suche)."""
        low, high = 0, len(self._t)
        while low < high:
            mid = (low + high) // 2
            if self._t[mid] < moment:
                low = mid + 1
            else:
                high = mid
        return low

    def _room(self, name: str) -> list[array]:
        columns = self._rooms.get(name)
        if columns is None:
            columns = [array("h", [MISSING]) * len(self._t) for _ in ROOM_FIELDS]
            self._rooms[name] = columns
        return columns

    # ------------------------------------------------------------ Schreiben

    def append(self, row: dict[str, Any]) -> bool:
        """Messpunkt anhaengen (nur neuere als der letzte); True, wenn uebernommen."""
        with self._lock:
            if self._t and row["t"] < self._t[-1] + SLOT / 2:
                return False
            self._append(row)
            self.changed = True
            return True

    def _append(self, row: dict[str, Any]) -> None:
        rooms = row.get("r") or {}
        for name in rooms:
            self._room(name)
        self._t.append(float(row["t"]))
        for key, factor, _ in PLANT_FIELDS:
            self._plant[key].append(_encode(row.get(key), factor))
        for name, columns in self._rooms.items():
            entry = list(rooms.get(name) or [])
            entry += [None] * (len(ROOM_FIELDS) - len(entry))
            for column, value, (factor, _) in zip(columns, entry, ROOM_FIELDS):
                column.append(_encode(value, factor))

    def merge(self, rows: list[dict[str, Any]]) -> int:
        """Messpunkte einfuegen, deren 5-Minuten-Raster noch fehlt (z. B. aus der
        Recorder-Historie vor dem ersten eigenen Messpunkt); liefert die Anzahl.

        In vorhandenen Messpunkten werden nur fehlende Anlagenwerte ergaenzt
        (Speicherfuehler: bis 0.8 nicht im Archiv, aber im Recorder)."""
        with self._lock:
            known = {int(t // SLOT): i for i, t in enumerate(self._t)}
            new = []
            for row in sorted(rows, key=lambda r: r["t"]):
                slot = int(row["t"] // SLOT)
                index = known.get(slot)
                if index is None:
                    known[slot] = -1
                    new.append(row)
                elif index >= 0:
                    for key, factor, _ in PLANT_FIELDS:
                        if self._plant[key][index] == MISSING and row.get(key) is not None:
                            self._plant[key][index] = _encode(row[key], factor)
                            self.changed = True
            if not new:
                return 0
            combined = self._rows(0, len(self._t)) + new
            combined.sort(key=lambda r: r["t"])
            self._clear()
            for row in combined:
                self._append(row)
            self.changed = True
            return len(new)

    def trim(self, keep_days: float = ARCHIVE_DAYS) -> None:
        """Messpunkte, die aelter als keep_days vor dem letzten sind, verwerfen."""
        with self._lock:
            if not self._t:
                return
            cut = self._index(self._t[-1] - keep_days * 86400)
            if cut <= 0:
                return
            del self._t[:cut]
            for column in self._plant.values():
                del column[:cut]
            for columns in self._rooms.values():
                for column in columns:
                    del column[:cut]
            self.changed = True

    # ------------------------------------------------------------- Lesen

    def rows(self, since: float | None = None, until: float | None = None) -> list[dict[str, Any]]:
        """Messpunkte im Format des Lerners (since <= t < until)."""
        with self._lock:
            start = 0 if since is None else self._index(since)
            end = len(self._t) if until is None else self._index(until)
            return self._rows(start, end)

    def _rows(self, start: int, end: int) -> list[dict[str, Any]]:
        result = []
        rooms = list(self._rooms.items())
        temp_factor, temp_digits = ROOM_FIELDS[0]
        for i in range(start, end):
            values = {}
            for name, columns in rooms:
                temp = columns[0][i]
                if temp == MISSING:
                    continue  # wie im Live-Betrieb: Raum ohne Temperatur fehlt
                values[name] = [round(temp / temp_factor, temp_digits)] + [
                    _decode(column[i], factor, digits) for column, (factor, digits) in zip(columns[1:], ROOM_FIELDS[1:])
                ]
            item: dict[str, Any] = {"t": self._t[i]}
            for key, factor, digits in PLANT_FIELDS:
                item[key] = _decode(self._plant[key][i], factor, digits)
            item["r"] = values
            result.append(item)
        return result

    # ---------------------------------------------------------- Speichern

    def to_bytes(self) -> bytes:
        """Binaerformat: MAGIC, Laenge und JSON-Kopf, dann die Spalten, alles gzip."""
        with self._lock:
            names = list(self._rooms)
            header = json.dumps({"n": len(self._t), "rooms": names}).encode("utf-8")
            parts = [MAGIC, struct.pack("<I", len(header)), header, self._t.tobytes()]
            parts += [self._plant[key].tobytes() for key, _, _ in PLANT_FIELDS]
            for name in names:
                parts += [column.tobytes() for column in self._rooms[name]]
            self.changed = False
        return gzip.compress(b"".join(parts), compresslevel=6)

    @classmethod
    def from_bytes(cls, blob: bytes) -> RowArchive:
        raw = gzip.decompress(blob)
        old = raw[:4] == MAGIC_OLD
        if raw[:4] != MAGIC and not old:
            raise ValueError("Kein Messpunkt-Archiv")
        (length,) = struct.unpack("<I", raw[4:8])
        header = json.loads(raw[8 : 8 + length].decode("utf-8"))
        n = int(header["n"])
        position = 8 + length

        def take(code: str) -> array:
            nonlocal position
            column = array(code)
            size = column.itemsize * n
            if position + size > len(raw):
                raise ValueError("Archiv beschaedigt (zu kurz)")
            column.frombytes(raw[position : position + size])
            position += size
            return column

        archive = cls()
        archive._t = take("d")
        archive._plant = {
            key: array("h", [MISSING]) * n if old and key == "w" else take("h") for key, _, _ in PLANT_FIELDS
        }
        archive._rooms = {name: [take("h") for _ in ROOM_FIELDS] for name in header["rooms"]}
        if position != len(raw):
            raise ValueError("Archiv beschaedigt (Laenge passt nicht)")
        return archive
