"""Messpunkt-Archiv und Fenstervergleich (ohne Home Assistant).

Prueft: Speichern und Lesen, Dubletten im 5-Minuten-Raster, Kuerzen auf das
Hoechstalter, Raeume, die spaeter dazukommen, Uebernahme der alten Liste
"rows" aus 0.7.0, Anpassungsfenster und den Fenstervergleich an 20 Tagen
nachgebildeter Messungen. Rueckgabewert 1 bei Fehlern.
"""
import os, sys
os.chdir(os.path.dirname(os.path.abspath(__file__)))
exec(open("harness.py").read())
import time as _time
A = importlib.import_module("nr.archive")
E = importlib.import_module("nr.estimation")

errors = []


def check(label, ok, detail=""):
    print(("ok  " if ok else "FEHLER") + f" {label} {detail}")
    if not ok:
        errors.append(label)


def row(t, temps, valve=0.1, o=3.0, p=None):
    return {"t": t, "o": o, "f": None, "p": p, "r": {name: [temp, valve, 14.0, 0.0] for name, temp in temps.items()}}


# --- Grundfunktionen
t0 = 1.79e9
ar = A.RowArchive()
check("anhaengen", ar.append(row(t0, {"Saal": 14.2})) and ar.append(row(t0 + 300, {"Saal": 14.3})))
check("Dublette im Raster abgelehnt", not ar.append(row(t0 + 320, {"Saal": 14.4})))
check("aelter abgelehnt", not ar.append(row(t0 - 300, {"Saal": 14.0})))
ar.append(row(t0 + 600, {"Saal": 14.4, "Küche": 15.0}))  # Raum kommt dazu
rows = ar.rows()
check("Raum kommt spaeter dazu", "Küche" not in rows[0]["r"] and rows[2]["r"]["Küche"][0] == 15.0, str(rows[2]["r"]))
check("Werte gerundet wie im Lerner", rows[1]["r"]["Saal"] == [14.3, 0.1, 14.0, 0.0], str(rows[1]["r"]["Saal"]))
blob = ar.to_bytes()
back = A.RowArchive.from_bytes(blob)
check("speichern und lesen", back.rows() == rows and not ar.changed, f"{len(blob)} Bytes")
added = back.merge([row(t0 - 600, {"Saal": 13.9}), row(t0 + 300, {"Saal": 99.0}), row(t0 + 900, {"Saal": 14.5})])
merged = back.rows()
check("merge fuellt nur Luecken", added == 2 and [r["t"] for r in merged] == [t0 - 600, t0, t0 + 300, t0 + 600, t0 + 900]
      and merged[2]["r"]["Saal"][0] == 14.3, str(added))
check("Zeitfenster lesen", [r["t"] for r in back.rows(t0, t0 + 600)] == [t0, t0 + 300])
# ein Jahr wie in der Gemeinde: alle 5 min, sechs Raeume, verrauschte Werte
big = A.RowArchive()
names = ["Saal", "Küche", "Ehemaliger Sonntagsschulraum", "Nebenraum (groß)", "Nebenraum (klein)", "Vorraum Küche 2"]
level = {n: 14.0 for n in names}
for i in range(372 * 288):
    for n in names:
        level[n] = min(max(level[n] + random.gauss(0, 0.05), 10.0), 23.0)
    big.append({"t": t0 + i * 300, "o": round(3 + random.gauss(0, 2), 1), "f": None, "p": random.choice([0.0, 0.75]),
                "r": {n: [round(level[n], 2), round(random.random() * 0.3, 3), 14.0, -3.5] for n in names}})
began = _time.time()
blob = big.to_bytes()
check("ein Jahr speichern", len(blob) < 8_000_000 and _time.time() - began < 10,
      f"{len(blob) / 1e6:.1f} MB in {_time.time() - began:.1f} s, im Speicher {len(big) * (8 + 2 * (3 + 4 * len(names))) / 1e6:.1f} MB")
big.trim(365)
check("auf 365 Tage gekuerzt", 364.9 <= big.days() <= 365.0, f"{big.days():.2f} Tage")
began = _time.time()
again = A.RowArchive.from_bytes(big.to_bytes())
check("ein Jahr lesen", len(again) == len(big) and again.rows(again.last - 1)[0]["r"]["Saal"] == big.rows(big.last - 1)[0]["r"]["Saal"],
      f"{_time.time() - began:.1f} s")
try:
    A.RowArchive.from_bytes(b"kaputt")
    check("beschaedigte Datei erkannt", False)
except Exception as err:  # noqa: BLE001
    check("beschaedigte Datei erkannt", True, type(err).__name__)

# --- alte Liste "rows" (0.7.0) wird uebernommen, nicht mehr gespeichert
legacy = L.Learner({"rooms": {}, "plant": {}, "rows": [row(t0, {"Saal": 14.0}), row(t0 + 300, {"Saal": 14.1})],
                    "flow_version": L.FLOW_VERSION, "model_version": L.MODEL_VERSION})
check("alte Messpunkte im Archiv", len(legacy.archive) == 2)
check("keine Messpunkte mehr in den gelernten Werten", "rows" not in legacy.to_dict())
stored = A.RowArchive()
stored.append(row(t0 - 300, {"Saal": 13.9}))
legacy.attach_archive(stored)
check("gespeichertes Archiv uebernommen und ergaenzt", [r["t"] for r in legacy.archive.rows()] == [t0 - 300, t0, t0 + 300])

# --- nachgebildete Messungen: 20 Tage, drei Raeume, taeglich Heizen
random.seed(3)
rooms = {"Saal": (0.035, 5.5, 0.8), "Küche": (0.09, 5.0, 0.9), "Nebenraum (groß)": (0.07, 4.6, 0.75)}
lr = L.Learner()
lr.room_stats("Saal").valves = 5
temps = {r: 14.0 for r in rooms}
history = {r: [0.0] * 3 for r in rooms}  # 15 min Totzeit
start = datetime(2026, 11, 1, tzinfo=timezone.utc)
for i in range(20 * 288):
    t = start + timedelta(minutes=5 * i)
    o = 3 + 4 * math.sin(i / 288 * 2 * math.pi) - (i / 288) * 0.3
    hour = t.hour
    samples = {}
    for k, (room, (a, b, g)) in enumerate(rooms.items()):
        heating = (hour + 2 * k) % 24 in (6, 7, 8) or (i // 288) % 3 == k and 15 <= hour < 18
        v = 0.9 if heating and temps[room] < 21 else (0.2 if temps[room] < 14 else 0.0)
        history[room].append(v)
        u = history[room].pop(0)
        temps[room] += (b * u ** g - a * (temps[room] - o)) * 5 / 60 + random.gauss(0, 0.02)
        samples[room] = L.RoomSample(t, round(temps[room], 1), v, 21.0 if heating else 14.0)
    lr._store_row(t, samples, round(o, 1), None, 0.8 if 5 <= hour < 10 else 0.0)
check("20 Tage im Archiv", 19.9 < lr.archive.days() < 20.1, f"{lr.archive.days():.2f}")
plant = P.PlantParams()
prior = {r: 120.0 for r in rooms}
groups = {"Saal": "A", "Küche": "A"}
now = start + timedelta(days=20)
window = lr.prepare_fit(now, plant, prior, groups, days=7)
check("Anpassungsfenster 7 Tage", 7 * 288 - 2 <= len(window.rows) <= 7 * 288 + 1, str(len(window.rows)))
model = E._Model(lr.prepare_fit(now, plant, prior, groups, days=20), [(r, "a") for r in rooms])
starts = {r: len(model.starts(r)) for r in rooms}
check("lange Fenster ausgeduennt", all(n <= E.MAX_HEAT_STARTS + E.MAX_IDLE_STARTS for n in starts.values()), str(starts))
data = lr.prepare_compare(now, plant, prior, groups)
check("Vergleichsfenster", data is not None and [w for w, _ in data["fits"]][:2] == [7, 14], str([w for w, _ in data["fits"]]) if data else "")
began = _time.time()
state = lr.run_compare(data, now)
print(f"  Fenstervergleich {(_time.time() - began):.0f} s")
for item in state["ergebnisse"]:
    print(f"  {item['tage']:>5} Tage {item['messpunkte']:>5} Messpunkte  heizen {item['heizen_k']}  ohne {item['ohne_heizen_k']}")
check("Ergebnis je Fenster", len(state["ergebnisse"]) == len(data["fits"]) and all(r["heizen_k"] is not None for r in state["ergebnisse"]))
check("bestes Fenster benannt", state["bestes_fenster_tage"] in [w for w, _ in data["fits"]], str(state["bestes_fenster_tage"]))
check("Pruefzeitraum nicht in der Anpassung", all(fi.rows[-1]["t"] < data["since"] for _, fi in data["fits"]))
lr.compare_state = state
check("Vergleich gespeichert", L.Learner(lr.to_dict()).compare_state == state)

print("FEHLER:", ", ".join(errors) if errors else "keine")
sys.exit(1 if errors else 0)
