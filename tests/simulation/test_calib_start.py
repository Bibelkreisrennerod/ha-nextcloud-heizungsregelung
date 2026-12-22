"""Beginn eines Kalibrierlaufs: 30 min Ruhe bei gemessen vollem Puffer, sonst 90 min; Neustart unterbricht nicht."""
import asyncio
import importlib
import os
import sys
import types
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import ha_stubs as stubs  # noqa: E402

pk = types.ModuleType("nextcloud_raumbelegung")
pk.__path__ = [os.path.join(HERE, "..", "..", "custom_components", "nextcloud_raumbelegung")]
sys.modules["nextcloud_raumbelegung"] = pk
C = importlib.import_module("nextcloud_raumbelegung.controller")
failures = []


def check(label, got, want):
    ok = got == want
    print("ok  " if ok else "FEHL", label, "->", got, "" if ok else f"(erwartet {want})")
    if not ok:
        failures.append(label)


rooms = {"Saal": "saal", "Küche": "kuche"}


def make(tank):
    stubs.Store.DATA.clear()
    hass = stubs.Hass()
    stubs.REG["ar"] = stubs.AR([stubs.Area(a, r) for r, a in rooms.items()])
    stubs.REG["er"] = stubs.ER([stubs.Ent(f"climate.{a}", a) for a in rooms.values()])
    co = types.SimpleNamespace(
        data=types.SimpleNamespace(events=[], rooms=list(rooms), fetched=stubs.NOW[0]),
        last_update_success=False, last_exception="weg", calendar_usable=False, failing_calendars=[],
    )
    rt = types.SimpleNamespace(coordinator=co, settings={(None, "automatic"): 0.0}, controller=None)
    c = C.HeatingController(hass, types.SimpleNamespace(entry_id="e1", options={}), rt)
    c.heating = False
    c._tank = lambda: tank[0]
    c._valve_reading = lambda *a: 1.0 if c.heating else 0.05
    return hass, c


async def ticks(hass, c, minutes):
    for _ in range(minutes):
        stubs.NOW[0] += timedelta(minutes=1)
        for a in rooms.values():
            e = f"climate.{a}"
            hass.states[e] = stubs.State(hass.modes.get(e, "auto"), {"current_temperature": 15.0, "temperature": hass.setpoints.get(e, 14.0)})
        await c._async_tick(stubs.NOW[0])
        await asyncio.sleep(0)


async def begin(tank, learner=None):
    hass, c = make(tank)
    await c.async_start()
    c._learning_history = False
    if learner is not None:
        c.learner = C.Learner(learner)
    await ticks(hass, c, 1)
    await c.async_start_calibration(["Saal"], 21.0, 10.0, 6.0)
    return hass, c


def running(c):
    return c.calibration is not None and c.calibration.running


async def main():
    stubs.NOW[0] = datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc)
    tank = [58.0]
    hass, c = await begin(tank)
    info = c._calibration_waiting()
    print(info)
    check("voraussichtlicher Beginn", info["start_voraussichtlich"], C._local(datetime(2026, 12, 22, 10, 31, tzinfo=timezone.utc)))
    await ticks(hass, c, 28)
    check("Puffer voll, 29 min: wartet", running(c), False)
    await ticks(hass, c, 3)
    check("Puffer voll, 30 min: laeuft", (running(c), hass.setpoints.get("climate.saal")), (True, 21.0))

    for label, value in (("kalt", 45.0), ("unbekannt", None)):
        tank = [value]
        hass, c = await begin(tank)
        print(c._calibration_waiting())
        await ticks(hass, c, 85)
        check(f"Puffer {label}, 86 min: wartet", running(c), False)
        await ticks(hass, c, 6)
        check(f"Puffer {label}, 90 min: laeuft", running(c), True)

    tank = [45.0]
    hass, c = await begin(tank)
    await ticks(hass, c, 40)
    tank[0] = 60.0  # Kessel laedt waehrend des Wartens
    await ticks(hass, c, 1)
    check("Puffer wird beim Warten voll: laeuft", running(c), True)

    tank = [60.0]
    hass, c = make(tank)
    await c.async_start()
    c._learning_history = False
    c.heating = True
    await ticks(hass, c, 6)
    await c.async_start_calibration(["Saal"], 21.0, 10.0, 6.0)
    info = c._calibration_waiting()
    print(info)
    check("Raum heizt: kein Beginn vorhergesagt", (running(c), info["start_voraussichtlich"]), (False, None))

    # Neustart nach 25 min Ruhe: zaehlt weiter; nach langer Pause von vorn
    for pause, want in ((3, True), (45, False)):
        tank = [58.0]
        hass, c = await begin(tank)
        await ticks(hass, c, 25)
        saved = c.learner.to_dict()
        stubs.NOW[0] += timedelta(minutes=pause)
        hass, c = await begin(tank, saved)
        await ticks(hass, c, 6)
        check(f"Neustart mit {pause} min Pause", running(c), want)


asyncio.run(main())
print("Fehler:", failures or "keine")
sys.exit(1 if failures else 0)
