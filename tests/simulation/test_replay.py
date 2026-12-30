"""Aufheizphasen nachspielen (ab 0.10.3): Gebaeude aus test_radiators.py, Ventile oeffnen
verzoegert. Geprueft: Phasen werden gefunden, die
Dauern passen nach dem Nachspielen besser, auch fuer eine Phase, die nicht in der Anpassung war,
Sicherheitsfaktor, Speichern, Testlauf-Empfehlung ab den jetzigen Temperaturen."""
import json
import math

src = open("test_radiators.py", encoding="utf-8").read()
exec(src[: src.index("t0 = time.time()")])
RP = importlib.import_module("nr.replay")


def heatup(rooms, target, hours, rest=8):
    for _ in range(int(hours * 60)):
        minute({r: target if r in rooms else 10.0 for r in ROOMS})
    for _ in range(int(rest * 60)):
        minute({r: 10.0 for r in ROOMS})


heatup(["Saal", "Küche"], 21.0, 11)
heatup([r for r in ROOMS if r != "Saal"], 21.0, 8)
heatup(["Saal", "Nebenraum (klein)"], 21.0, 11)
lr = learn()
fit = lr.fit_state
played = fit["replay"]
print({k: v for k, v in played.items() if k not in ("items", "ratios")}, "Puffer wahr", TPLANT.e_buf)
check("Phasen gefunden", played["phases"] >= 5, played["phases"])
check("Nachspielen verbessert", played["cost"] <= played["cost_before"], (played["cost_before"], played["cost"]))
for x in played["items"][-9:]:
    print("  ", x["room"][:18], "gemessen", x["real"], "Modell", x["model"], "Abweichung", x["error"])
saal = [x for x in played["items"] if x["room"] == "Saal" and x["real"] and x["model"]]
check("Dauer Saal im Mittel auf 25 % genau", sum(abs(math.log(x["model"] / x["real"])) for x in saal) / len(saal) < 0.25, [(x["real"], x["model"]) for x in saal])
check("Sicherheitsfaktor deckt die Dauern", lr.safety("Saal") >= min(sorted(played["ratios"]["Saal"])[len(played["ratios"]["Saal"]) // 2], 2.0), (lr.safety("Saal"), played["ratios"]["Saal"]))
plant = lr.plan_plant(P.PlantParams())
check("Planung nutzt die gelernten Werte", plant.uptake and plant.load == played["load"] and plant.e_buf == played["e_buf"])
again = L.Learner(json.loads(json.dumps(lr.to_dict())))
check("bleibt nach Neustart erhalten", again.plan_plant(P.PlantParams()) == plant)
labels = [x["label"] for x in fit["experiments"]]
check("alle außer jedem Raum in der Empfehlung", all(f"alle außer {r}" in labels for r in ROOMS), labels[:4])

# Eine Phase, die das Modell noch nicht kennt
heatup(["Saal", "Vorraum Küche 2"], 21.0, 11)
now = rows[-1][0]
for t, values, out, boiler, level in rows:
    if t.timestamp() > lr.archive.last:
        lr.add_sample(t, {r: L.RoomSample(t, v[0], v[1], v[2], offset=0.0) for r, v in values.items()}, out, 1.0, PRIOR, P.PlantParams(), boiler=boiler, tank=level)
unseen = lr.run_unseen(lr.prepare_unseen(now, P.PlantParams(), PRIOR, GROUPS) if lr.unseen else None)
if unseen is None:  # noch keine Pruefung gespeichert: erst eine anlegen
    lr.unseen = [{"t": fit["end"], "check": {}}]
    unseen = lr.run_unseen(lr.prepare_unseen(now, P.PlantParams(), PRIOR, GROUPS))
new = {x["room"]: x for x in unseen["heatups"]}
print("  unbekannte Phase", new)
check("unbekannte Phase vorhergesagt", new["Saal"]["real"] and abs(math.log(new["Saal"]["model"] / new["Saal"]["real"])) < 0.35, (new["Saal"]["real"], new["Saal"]["model"]))
print("Fehler:", failures or "keine")
sys.exit(1 if failures else 0)
