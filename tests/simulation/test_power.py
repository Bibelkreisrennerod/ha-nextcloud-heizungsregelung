"""Kesselleistung unter Volllast (ab 0.10.2): aus den Messpunkten bestimmt, gilt in Kesselmodell,
Aufheizdauer und Testlauf-Empfehlung; aendert sie sich, wird neu angepasst."""
from harness import *  # noqa: F403

E = importlib.import_module("nr.estimation")
A = importlib.import_module("nr.archive")
failures = []


def check(label, ok, info=""):
    print("ok  " if ok else "FEHL", label, info)
    if not ok:
        failures.append(label)


def archive(powers):
    result = A.RowArchive()
    for i, p in enumerate(powers):
        result.append({"t": 1.7e9 + 300 * i, "o": 5.0, "f": None, "p": p, "w": 50.0, "r": {"Saal": [14.0, 0.0, 14.0, 0.0]}})
    return result


check("ohne Kesseldaten unbekannt", archive([None] * 300).boiler_power() is None)
check("unter 6 h Laufzeit unbekannt", archive([0.0] * 300 + [0.75] * 60).boiler_power() is None)
check("Anfahren und Pausen zaehlen nicht", archive([0.0] * 300 + [0.2, 0.4, 0.6] * 10 + [0.75] * 200).boiler_power() == 0.75)
again = A.RowArchive.from_bytes(archive([0.75] * 100).to_bytes())
check("aus der Datei gelesen", again.boiler_power() == 0.75)

lr = L.Learner()
check("Vorgabe 100 %", lr.plant_params(P.PlantParams()).power == 1.0)
lr.archive = archive([0.0] * 300 + [0.75] * 200)
check("gemessen 75 %", lr.plant_params(P.PlantParams()).power == 0.75)
now = datetime.fromtimestamp(lr.archive.last, timezone.utc)
check("Anpassung rechnet damit", lr.prepare_fit(now, P.PlantParams(), PRIOR, GROUPS).power == 0.75)
lr._quiet_since, lr._quiet_at = now - timedelta(hours=5), now
lr.fit_state = {"time": now.timestamp() - 3600, "values": {}, "replay": {}}
check("Stand mit 100 %: neu anpassen", lr.fit_due(now))
lr.fit_state["power"] = 0.75
check("danach wieder alle 12 h", not lr.fit_due(now))

state = P.PlantState(0.0, True, 5.0)
_, share = P.plant_step(1.5, P.PlantParams(power=0.75), state, 1 / 12)
check("leerer Puffer: Anteil 0,75 / 1,5", abs(share - 0.5) < 1e-6, share)
full, less = (P.solo_minutes(TRUE["Saal"], P.PlantParams(e_buf=0.6, power=p)) for p in (1.0, 0.75))
check("Saal braucht mit 75 % laenger", less > full, (full, less))
rooms = {r: TRUE[r] for r in ROOMS}
hot = ["Saal", "Nebenraum (klein)", "Vorraum Küche 2"]
hours = [E._simulate_run(rooms, P.PlantParams(e_buf=0.6, power=p), hot, 21.0, 10.0, 14.0, 5.0, GROUPS)[1] for p in (1.0, 0.75)]
check("Testlauf dauert laenger", hours[1] is None or hours[1] > hours[0], hours)
print("Fehler:", failures or "keine")
sys.exit(1 if failures else 0)
