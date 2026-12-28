"""Vorhersagefehler an Stunden, die das Modell noch nicht kannte (ab 0.10): Startwert aus einer
Anpassung ohne die letzten 3 Tage, danach die bisherigen Werte an den Stunden seit der letzten
Anpassung; zu wenige unbekannte Vorhersagen: Fehler an den Lerndaten; Speichern, Fuehlerwechsel."""
import json
import random
import time

from harness import *  # noqa: F403

failures = []


def check(label, ok, info=""):
    print("ok  " if ok else "FEHL", label, info)
    if not ok:
        failures.append(label)


COLD = "Vorraum Küche 2"  # heizt in den letzten 3 Tagen nicht
rnd = random.Random(3)
w = World(datetime(2026, 12, 1, tzinfo=timezone.utc))
lr = L.Learner()


def go(hours, plan):
    for m in range(int(hours * 60)):
        at = (w.t - w.start).total_seconds() / 3600
        for r in ROOMS:
            w.set[r] = 21.0 if any(a <= at < b for a, b in plan[r]) else (5.0 if r == COLD and at >= 6 * 24 else 14.0)
        w.step()
        if m % 5 == 0:
            samples = {r: L.RoomSample(w.t, w.reading(r), w.valves[r], w.set[r], offset=0.0) for r in ROOMS}
            lr.add_sample(w.t, samples, w.outside(w.t), 1.0, PRIOR, P.PlantParams(), boiler=w.boiler, tank=round(w.tank, 1))


def fit():
    now, plant = w.t, P.PlantParams()
    data = lr.prepare_fit(now, plant, PRIOR, GROUPS)
    known = lr.prepare_unseen(now, plant, PRIOR, GROUPS)
    t0 = time.time()
    unseen = lr.run_unseen(known)
    print(f"  Pruefung {time.time() - t0:.1f} s")
    if unseen is not None:
        lr.apply_fit(lr.run_fit(data, now, plant, 0.0), unseen)
    return known, unseen


plan = {r: [] for r in ROOMS}
for day in range(12):
    for r in ROOMS:
        if rnd.random() < 0.6 and not (r == COLD and day >= 6):
            h = rnd.choice([7, 8, 15])
            plan[r].append((day * 24 + h, day * 24 + h + 4))
go(5 * 24, plan)
check("mit 5 Tagen noch keine Pruefung", lr.prepare_unseen(w.t, P.PlantParams(), PRIOR, GROUPS) is None)
go(5 * 24, plan)
known, unseen = fit()
start = lr.archive.last - 3 * 86400
check("Startwert: Anpassung ohne die letzten 3 Tage", known["fit"].rows[-1]["t"] < known["since"] == start, known["fit"].rows[-1]["t"] - start)
check("eine Pruefung gespeichert", len(lr.unseen) == 1 and lr.unseen[0]["t"] == lr.archive.last)
s = lr.room_stats("Saal")
check("Saal: Fehler an unbekannten Stunden", s.err_heat_unseen and s.err_idle_unseen and s.err_heat == lr.unseen_error("Saal", "heat")[0], (s.err_heat, s.err_heat_n))
s = lr.room_stats(COLD)
check("ohne Heizen seither: Lerndaten", not s.err_heat_unseen and s.err_heat == lr.fit_state["check"][COLD]["heat"] and s.err_idle_unseen, (s.err_heat, s.err_heat_n))
for r in ROOMS:
    c, u = lr.fit_state["check"][r], lr.unseen[0]["check"][r]
    print(f"  {r[:18]:18} Lerndaten {c['idle']}/{c['heat']}  unbekannt {u['idle']}/{u['heat']} ({u['idle_n']}/{u['heat_n']})")
check("Zahl der Vorhersagen (3 Tage, alle 30 min)", 130 <= sum(lr.unseen[0]["check"]["Saal"][k] for k in ("idle_n", "heat_n")) <= 144)

# 12 h spaeter: die bisherigen Werte an den neuen Stunden, ohne eigene Anpassung
before = dict(lr.fit_state["values"])
go(12, plan)
known = lr.prepare_unseen(w.t, P.PlantParams(), PRIOR, GROUPS)
check("danach: bisherige Werte", "fit" not in known and known["values"][("Saal", "b")] == before["Saal|b"])
t0 = time.time()
unseen = lr.run_unseen(known)
took = time.time() - t0
check("nur die neuen Stunden", 15 <= sum(unseen["check"]["Saal"][k] for k in ("idle_n", "heat_n")) <= 24, unseen["check"]["Saal"])
check("Pruefung dauert unter 3 s", took < 3, round(took, 2))
one, n = lr.unseen_error("Saal", "idle")
lr.apply_fit(lr.fit_state, unseen)
two, more = lr.unseen_error("Saal", "idle")
new = unseen["check"]["Saal"]
check("nach Anzahl gewichtetes Mittel", more == n + new["idle_n"] and abs(two * more - one * n - (new["idle"] or 0) * new["idle_n"]) < 0.1, (one, new["idle"], two))

again = L.Learner(json.loads(json.dumps(lr.to_dict())))
check("bleibt nach Neustart erhalten", again.unseen == lr.unseen and again.room_stats("Saal").err_heat_unseen)
again.register_sensor_change("Saal", lr.archive.last)
check("Fuehlerwechsel verwirft nur diesen Raum", again.unseen_error("Saal", "idle") == (None, 0) and again.unseen_error("Küche", "idle")[1] > 0)
late = {"t": lr.archive.last + 15 * 86400, "check": {}}
lr.apply_fit(lr.fit_state, late)
check("nach 14 Tagen vergessen", lr.unseen == [late])
s = lr.room_stats("Saal")
check("dann wieder Lerndaten", not s.err_heat_unseen and s.err_heat == lr.fit_state["check"]["Saal"]["heat"])
print("Fehler:", failures or "keine")
sys.exit(1 if failures else 0)
