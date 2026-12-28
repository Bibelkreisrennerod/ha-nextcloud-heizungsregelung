"""Heizkoerper als Speicher und Fuehler am Heizkoerper (ab 0.10): nachgebildetes Gebaeude mit den
Werten, die aus den Messungen vom 18. bis 28.12.2026 kamen (Nebenraum gross mit staerkerem
Heizkoerper, damit Laeufe enden; Hoechstoeffnungen gerundet). Geprueft: Vorhersagefehler,
Aufheizdauer, Mehranzeige der Fuehler, und dass derselbe Testlauf noch einmal weniger lohnt."""
import random
import time

from harness import *  # noqa: F403

failures = []


def check(label, ok, info=""):
    print("ok  " if ok else "FEHL", label, info)
    if not ok:
        failures.append(label)


# a b d flow tau gamma c r m k probe probe_lag w Hoechstoeffnung
VALUES = {
    "Saal": (0.046, 3.36, 0.16, 22.0, 0.76, 1.23, 0.080, 0.26, 0.49, 0.02, 0.2, 0.24, 1.6, 0.93),
    "Küche": (0.098, 3.61, 0.03, 40.0, 0.66, 1.00, 0.208, 0.15, 0.45, 0.44, 2.4, 0.45, 0.35, 0.48),
    "Ehemaliger Sonntagsschulraum": (0.043, 3.23, 0.04, 60.0, 1.54, 2.00, 0.141, 0.12, 0.52, 0.10, 6.0, 0.47, 0.35, 0.29),
    "Nebenraum (groß)": (0.029, 2.60, 0.13, 6.0, 1.24, 1.50, 0.150, 0.40, 0.42, 0.09, 1.1, 0.32, 0.35, 0.99),
    "Nebenraum (klein)": (0.068, 3.28, 0.06, 8.7, 1.16, 1.06, 0.089, 0.05, 0.10, 0.03, 6.0, 0.50, 0.35, 0.96),
    "Vorraum Küche 2": (0.051, 3.21, 0.04, 38.0, 1.19, 1.94, 0.127, 0.14, 0.05, 0.17, 6.0, 0.60, 0.35, 0.89),
}
for room, (a, b, d, flow, tau, gamma, c, r, m, k, probe, lag, need, top) in VALUES.items():
    TOP[room] = top
    TRUE[room] = P.RoomParams(a=a, b=b, w=need, d=d, tau=tau, gamma=gamma, curve=true_curve(top), k=k, c=c, r=r, m=m,
                              flow=flow, probe=probe, probe_lag=lag)
DAYS = 10
RUN = ["Saal", "Nebenraum (groß)"]
LABEL = "Saal und Nebenraum (groß)"
rnd = random.Random(7)
w = World(datetime(2026, 12, 1, tzinfo=timezone.utc))
rows = []


def minute(targets):
    for r in ROOMS:
        w.set[r] = targets.get(r, 14.0)
    w.step()
    if len(rows) * 5 <= (w.t - w.start).total_seconds() / 60 - 1:
        rows.append((w.t, {r: (w.reading(r), w.valves[r], w.set[r]) for r in ROOMS}, w.outside(w.t), w.boiler, round(w.tank, 1)))


def learn():
    lr = L.Learner()
    for t, values, out, boiler, level in rows:
        samples = {r: L.RoomSample(t, v[0], v[1], v[2], offset=0.0) for r, v in values.items()}
        lr.add_sample(t, samples, out, 1.0, PRIOR, P.PlantParams(), boiler=boiler, tank=level)
    now = rows[-1][0]
    data = lr.prepare_fit(now, P.PlantParams(), PRIOR, GROUPS)
    result = lr.run_fit(data, now, P.PlantParams(), 0.0)
    lr.apply_fit(result)
    return lr


def run():
    """Testlauf: beide auf 21 Grad, bis sie warm sind, danach 6 h auskuehlen."""
    minutes = 0
    while any(w.shown(r) < 20.5 for r in RUN) and minutes < 24 * 60:
        minute({r: 21.0 if r in RUN else 10.0 for r in ROOMS})
        minutes += 1
    for _ in range(6 * 60):
        minute({r: 10.0 for r in ROOMS})
    return minutes


plan = {r: [] for r in ROOMS}
for day in range(DAYS):
    for r in ROOMS:
        if rnd.random() < 0.4:
            h = rnd.choice([7, 8, 15])
            plan[r].append((day * 24 + h, day * 24 + h + 4))
over = {r: 0.0 for r in ROOMS}
for m in range(DAYS * 1440):
    minute({r: 21.0 for r in ROOMS if any(a <= m / 60 < b for a, b in plan[r])})
    for r in ROOMS:
        over[r] = max(over[r], w.radiators[r].shown)
print("Anzeige hoechstens ueber der Raumluft:", {r[:12]: round(x, 1) for r, x in over.items()})

t0 = time.time()
lr = learn()
plant = lr.plant_params(P.PlantParams())
print(f"Anpassung {time.time() - t0:.0f} s, Fehler", lr.fit_state["rms"], "Grenzen", lr.fit_state["limits"])
states = lr.room_states()
for r in ROOMS:
    p, q, c = lr.room_params(r, 120.0), TRUE[r], lr.fit_state["check"][r]
    print(f"{r[:18]:18} a {p.a:.3f}/{q.a:.3f} b {p.b:.1f}/{q.b:.1f} tau {p.tau:.2f}/{q.tau:.2f} flow {p.flow:.0f}/{q.flow:.0f} probe {p.probe:.1f}/{q.probe:.1f} "
          f"Fehler {c['idle']}/{c['heat']}  allein {P.solo_minutes(p, plant):.0f}/{P.solo_minutes(q, TPLANT):.0f} min")
check("alle Raeume kalibriert", all(lr.calibrated(r) for r in ROOMS), [r for r in ROOMS if not lr.calibrated(r)])
for r in ROOMS:
    want, got = P.solo_minutes(TRUE[r], TPLANT), P.solo_minutes(lr.room_params(r, 120.0), plant)
    check(f"Aufheizdauer {r} auf 25 % oder 20 min genau", abs(got - want) <= max(0.25 * want, 20), (got, want))
for r in ("Nebenraum (klein)", "Vorraum Küche 2"):
    check(f"Mehranzeige {r} auf 2 K genau", abs(lr.room_params(r, 120.0).probe - TRUE[r].probe) <= 2.0, round(lr.room_params(r, 120.0).probe, 1))
check("Wandthermostat Saal: kaum Mehranzeige", lr.room_params("Saal", 120.0).probe <= 1.0, round(lr.room_params("Saal", 120.0).probe, 1))


# Derselbe Lauf mehrmals
gains = []
for number in range(3):
    ranking = {x["label"]: x for x in lr.fit_state["experiments"]}
    gains.append(ranking[LABEL]["gain"])
    best = lr.fit_state["experiments"][0]
    print(f"nach {number} Laeufen: Empfehlung {best['label']} ({best['gain']}), Wiederholung {gains[-1]}, Dauer {ranking[LABEL]['hours']} h")
    if number == 2:
        break
    took = run()
    lr = learn()
    print(f"  Lauf {number + 1}: {took} min")
check("Wiederholen lohnt immer weniger", gains[2] < gains[1] < gains[0] and gains[2] <= 0.8 * gains[0], gains)
print("Fehler:", failures or "keine")
sys.exit(1 if failures else 0)
