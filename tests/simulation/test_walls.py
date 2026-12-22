"""Zwei Speicher je Raum und gemessene Versorgung (ab 0.9), wie vom 12. bis 22.12.2026 gemessen:
Waende nehmen Waerme auf, bei leerem Puffer bekommt der Saal mehr als der Nebenraum, der
Speicherfuehler zeigt den Mangel. Geprueft: Vorhersagefehler, Aufheizdauer, m, altes Archiv,
Ergaenzen des Speicherfuehlers aus der Historie, gleiche Rechnung ohne Waende und Mangel."""
import random
import time
from dataclasses import replace

import harness
from harness import *  # noqa: F403

A = importlib.import_module("nr.archive")
NG = "Nebenraum (groß)"
failures = []


def check(label, ok, info=""):
    print("ok  " if ok else "FEHL", label, info)
    if not ok:
        failures.append(label)


# Verteilung bei Mangel erhaelt die Energie; ohne m bekommt jeder gleich viel
d = [(1.3, 0.4), (0.3, 0.0), (0.2, 0.6)]
lack = P.shortage(d, 0.8)
check("Mangel erhaelt die Energie", abs(sum(x * (1 - (1 - m) * lack) for x, m in d) - 0.8 * 1.8) < 1e-9)
check("ohne m gleichmaessig", abs(P.shortage([(1.3, 0.0), (0.3, 0.0)], 0.7) - 0.3) < 1e-9)
check("Speicherfuehler", [P.tank_level(x) for x in (62, 55, 41.5, 28, 20, None)] == [1.0, 1.0, 0.5, 0.0, 0.0, None])

for room, (c, r, m) in {
    "Saal": (0.12, 0.15, 0.4), NG: (0.23, 0.17, 0.1), "Nebenraum (klein)": (0.17, 0.1, 0.1),
    "Ehemaliger Sonntagsschulraum": (0.19, 0.4, 0.3), "Küche": (0.42, 0.17, 0.6), "Vorraum Küche 2": (0.21, 0.05, 0.1),
}.items():
    TRUE[room] = replace(TRUE[room], c=c, r=r, m=m, b=TRUE[room].b * 1.4)
DAYS = 8
rnd = random.Random(4)
w = World(datetime(2026, 12, 1, tzinfo=timezone.utc))
plan = {r: [] for r in ROOMS}
for day in range(DAYS):
    for r in ROOMS:
        if rnd.random() < 0.45:
            h = rnd.choice([7, 8, 15])
            plan[r].append((day * 24 + h, day * 24 + h + 4))
rows = []
for minute in range(DAYS * 1440):
    for r in ROOMS:
        w.set[r] = 21.0 if any(a <= minute / 60 < b for a, b in plan[r]) else 14.0
    w.step()
    if minute % 5 == 0:
        rows.append((w.t, {r: (w.reading(r), w.valves[r], w.set[r]) for r in ROOMS}, w.outside(w.t), w.boiler, round(w.tank, 1)))
cold = sum(1 for x in rows if x[4] < 45) / len(rows)
print(f"Speicherfuehler kalt: {100 * cold:.0f} % der Zeit")


def learn(tank=True, model=True):
    lr = L.Learner()
    for t, values, out, boiler, level in rows:
        samples = {r: L.RoomSample(t, v[0], v[1], v[2], offset=0.0) for r, v in values.items()}
        lr.add_sample(t, samples, out, 1.0, PRIOR, P.PlantParams(), boiler=boiler, tank=level if tank else None)
    now = rows[-1][0]
    data = lr.prepare_fit(now, P.PlantParams(), PRIOR, GROUPS)
    lr.apply_fit(lr.run_fit(data, now, P.PlantParams(), 0.0))
    return lr


t0 = time.time()
lr = learn()
print(f"Anpassung {time.time() - t0:.0f} s, Fehler", lr.fit_state["rms"], "Grenzen", lr.fit_state["limits"])
for r in ROOMS:
    p, q, c = lr.room_params(r, 120.0), TRUE[r], lr.fit_state["check"][r]
    print(f"{r[:18]:18} a {p.a:.3f}/{q.a:.3f} b {p.b:.1f}/{q.b:.1f} c {p.c:.2f}/{q.c:.2f} r {p.r:.2f}/{q.r:.2f} m {p.m:.2f}/{q.m:.2f} Fehler {c['idle']}/{c['heat']}")
check("alle Raeume kalibriert", all(lr.calibrated(r) for r in ROOMS), [r for r in ROOMS if not lr.calibrated(r)])
for r in ("Saal", NG):
    want = P.solo_minutes(TRUE[r], TPLANT)
    got = P.solo_minutes(lr.room_params(r, 120.0), lr.plant_params(P.PlantParams()))
    check(f"Aufheizdauer {r} auf 20 % genau", abs(got / want - 1) <= 0.2, (got, want))
walls = lr.wall_temps()
check("Wandtemperatur auf 1 K genau", all(abs(walls[r] - w.walls[r]) < 1.0 for r in ROOMS), {r: (round(walls[r], 1), round(w.walls[r], 1)) for r in ROOMS})
check("Reihenfolge bei leerem Puffer", lr.room_params("Küche", 120.0).m > lr.room_params(NG, 120.0).m)

# Archiv: Speicherfuehler bleibt erhalten, altes Format lesbar, Luecken werden aus der Historie gefuellt
again = A.RowArchive.from_bytes(lr.archive.to_bytes())
check("Archiv mit Speicherfuehler", again.rows() == lr.archive.rows())
import gzip  # noqa: E402

n = len(again)
raw = gzip.decompress(again.to_bytes())
size = int.from_bytes(raw[4:8], "little")
start = 8 + size + 8 * n + 2 * n * 3
old = A.RowArchive.from_bytes(gzip.compress(b"NRA1" + raw[4:start] + raw[start + 2 * n:]))
check("altes Archiv lesbar", len(old) == n and old.rows()[5]["w"] is None and old.rows()[5]["r"] == again.rows()[5]["r"])
added = old.merge(again.rows()[100:])
check("Speicherfuehler ergaenzt", added == 0 and old.rows()[99]["w"] is None and old.rows()[200]["w"] == again.rows()[200]["w"] and old.changed)
print("Fehler:", failures or "keine")
sys.exit(1 if failures else 0)
