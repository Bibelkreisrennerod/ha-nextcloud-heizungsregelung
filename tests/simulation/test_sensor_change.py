"""Fuehlerwechsel: 6 Tage misst das Heizkoerperthermostat (zeigt beim Heizen bis 8 K mehr),
dann ein Wandthermostat; ein Testlauf danach. Geprueft: Erkennen des Wechsels, Offset nur je
Fuehler, Neubeginn der Einzelschaetzungen, Aufheizdauer mit und ohne Trennung."""
import random
import types

import ha_stubs as stubs
from dataclasses import replace
from harness import *  # noqa: F403

E = importlib.import_module("nr.estimation")
H = importlib.import_module("nr.homematic")
C = importlib.import_module("nr.controller")
Hi = importlib.import_module("nr.history")
NG = "Nebenraum (groß)"
OLD_DAYS = 6
failures = []


def check(label, ok, info=""):
    print("ok  " if ok else "FEHL", label, info)
    if not ok:
        failures.append(label)


def measure(seed=1, excess=8.0):
    rnd = random.Random(seed)
    w = World(datetime(2026, 12, 1, tzinfo=timezone.utc))
    change = w.start + timedelta(days=OLD_DAYS)
    heat = P.Delay(TRUE[NG].d, 1 / 60, lag=TRUE[NG].tau)
    plan = {r: [] for r in ROOMS}
    for d in range(OLD_DAYS):
        for r in ROOMS:
            if rnd.random() < 0.4:
                h = rnd.choice([8, 14, 17])
                plan[r].append((d * 24 + h, d * 24 + h + 4))
    plan[NG].append((OLD_DAYS * 24 + 6, OLD_DAYS * 24 + 11))
    rows = []
    for m in range((OLD_DAYS + 1) * 1440):
        for r in ROOMS:
            w.set[r] = 21.0 if any(a <= m / 60 < b for a, b in plan[r]) else 14.0
        old = w.t < change
        w.offset[NG] = -2.5 if old else 0.0
        w.bias[NG] = 2.5 + excess * heat.state if old else 0.0
        w.step()
        heat.push(TRUE[NG].heat(w.valves[NG]) * (w.flow - 20) / 50)
        if m % 5 == 0:
            rows.append((w.t, {r: (w.reading(r), w.valves[r], w.set[r], w.offset[r]) for r in ROOMS}, w.outside(w.t), w.boiler))
    return rows, change


rows, change = measure()


def learn(changes):
    lr = L.Learner()
    lr.sensor_changes = dict(changes)
    for t, values, out, boiler in rows:
        samples = {r: L.RoomSample(t, v[0], v[1], v[2], offset=v[3]) for r, v in values.items()}
        lr.add_sample(t, samples, out, 1.0, PRIOR, P.PlantParams(), boiler=boiler)
    now = rows[-1][0]
    lr.apply_fit(lr.run_fit(lr.prepare_fit(now, P.PlantParams(), PRIOR, GROUPS), now, P.PlantParams(), 0.0))
    return lr


truth = P.solo_minutes(TRUE[NG], TPLANT)
mixed, split = learn({}), learn({NG: change.timestamp()})
result = {}
for name, lr in (("gemischt", mixed), ("getrennt", split)):
    p = lr.room_params(NG, 120.0)
    result[name] = P.solo_minutes(p, lr.plant_params(P.PlantParams()))
    print(f"{name}: a {p.a:.3f} b {p.b:.2f} allein 14->21 °C {result[name]:.0f} min (wahr {truth:.0f})", lr.fit_state["check"][NG])
method = split.fit_state["sensors"][NG]
print("Verfahren:", method)
check("Aufheizdauer getrennt auf 15 % genau", abs(result["getrennt"] / truth - 1) <= 0.15)
check("getrennt genauer als gemischt", abs(result["getrennt"] - truth) < abs(result["gemischt"] - truth))
check("Verfahren mit Heizen am neuen Fuehler geprueft", "fehler_umgerechnet_k" in method and "fehler_nur_ruhephasen_k" in method)
again = split._sensor_methods(split.prepare_fit(rows[-1][0], P.PlantParams(), PRIOR, GROUPS))
check("Entscheidung wird wiederverwendet", again[NG] is method)

# Ohne Heizen am neuen Fuehler: nur Ruhephasen der alten Messwerte
data = split.prepare_fit(rows[-1][0], P.PlantParams(), PRIOR, GROUPS)
early = replace(data, rows=[r for r in data.rows if r["t"] < change.timestamp() + 5 * 3600], translate=set())
check("ohne Heizen nur Ruhephasen", E.choose_translation(early, NG)["verfahren"] == "nur Ruhephasen")
model = E._Model(early, [(NG, "a")])
top = 0.3 * early.tops[NG]
used = [s for s in model.starts(NG) if s < model.split[NG]]
check("alte Ruhephasen zaehlen", len(used) > 20 and all(max(model.series[NG][1][max(0, s - 72): s + 24]) < top for s in used), len(used))
first = [v for v in model.series[NG][0][model.split[NG]:] if v is not None][0]
last = [v for v in model.series[NG][0][: model.split[NG]] if v is not None][-1]
check("Offset je Fuehler, kein Sprung", abs(first - last) < 0.7, (last, first))

# Historie: nach dem Wechsel gilt der alte Offset nicht weiter
lr = L.Learner()
t0 = rows[0][0]
at = t0 + timedelta(hours=3)
lr.sensor_changes = {NG: at.timestamp()}
series = Hi.RoomSeries(temps=[[(t0, 14.0)]], targets=[[(t0, 14.0)]], valves=[[(t0, 0.0)]], boosts=[[]], offsets=[[(t0, -2.5)]])
Hi.replay(lr, {NG: series}, [(t0, 3.0)], [], t0, t0 + timedelta(hours=8), PRIOR, P.PlantParams())
got = [r["r"][NG][3] for r in lr.archive.rows() if NG in r["r"]]
check("Offset vor/nach Wechsel", (got[0], got[-1]) == (-2.5, None), (got[0], got[-1]))

# Erkennen: Wandthermostat kam dazu, waehrend die Integration nicht lief
key = {"climate.ng": "wand:STH1"}
C.climate_sources = lambda hass, ids: {i: key[i] for i in ids}
stubs.DR.devices = [types.SimpleNamespace(identifiers={("homematicip_cloud", "STH1")}, created_at=change)]
notes = []
fake = types.SimpleNamespace(
    hass=None, learner=split, sensor_sources={}, _source_pending={}, _force_plan=False,
    _climates=lambda room: (["climate.ng"], "ng"), _save=lambda: None, _notify=lambda *a: notes.append(a[1]),
)
fake._wall_created = lambda s: C.HeatingController._wall_created(fake, s)
split.sensor_changes = {}
C.HeatingController._update_sources(fake, [NG], rows[-1][0])
check("Wechsel aus Anlagedatum", split.sensor_changes == {NG: change.timestamp()} and len(notes) == 1, notes)
key["climate.ng"] = "heizkoerper"
later = rows[-1][0]
for i in range(3):
    check(f"Takt {i + 1}: noch kein Wechsel", split.sensor_changes[NG] == change.timestamp())
    C.HeatingController._update_sources(fake, [NG], later + timedelta(minutes=i))
check("Wechsel im Betrieb nach 3 Takten", split.sensor_changes[NG] == later.timestamp() and split._fitted(NG) is None)
sys.exit(1 if failures else 0)
