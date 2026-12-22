"""Stoerungen: jeder stille Ausfall der Steuerung muss den Sensor "Stoerung" einschalten."""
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
cal = importlib.import_module("nextcloud_raumbelegung.caldav")
failures = []


def check(label, got, want):
    ok = got == want
    print("ok  " if ok else "FEHL", label, "->", got, "" if ok else f"(erwartet {want})")
    if not ok:
        failures.append(label)


hass = stubs.Hass()
rooms = {"Saal": "saal", "Küche": "kuche"}
stubs.REG["ar"] = stubs.AR([stubs.Area(a, r) for r, a in rooms.items()])
stubs.REG["er"] = stubs.ER([stubs.Ent(f"climate.{a}", a) for a in rooms.values()])
start = stubs.NOW[0] = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)
event = cal.RoomEvent("Chor", start - timedelta(hours=1), start + timedelta(days=3), False, ["Saal"], "", "G")
co = types.SimpleNamespace(
    data=types.SimpleNamespace(events=[event], rooms=list(rooms), fetched=start),
    last_update_success=True, last_exception=None, calendar_usable=True, failing_calendars=[],
)
rt = types.SimpleNamespace(coordinator=co, settings={(None, "automatic"): 1.0}, controller=None)
entry = types.SimpleNamespace(entry_id="e1", options={})
lost, ignore = set(), set()
frozen: dict = {}


def publish():
    for a in rooms.values():
        e = f"climate.{a}"
        if e in lost:
            hass.states[e] = stubs.State("unavailable", {})
            continue
        target = frozen.get(e, hass.setpoints.get(e, 14.0))
        hass.states[e] = stubs.State(hass.modes.get(e, "auto"), {"current_temperature": 15.0, "temperature": target})


async def ticks(c, n):
    for _ in range(n):
        stubs.NOW[0] += timedelta(minutes=1)
        publish()
        await c._async_tick(stubs.NOW[0])
        await asyncio.sleep(0)


async def main():
    c = C.HeatingController(hass, entry, rt)
    await c.async_start()
    c._learning_history = False
    await ticks(c, 60)
    check("alles in Ordnung", (c.checked, c.problems, c.problem_since), (True, {}, None))

    co.last_update_success, co.last_exception = False, "Network unreachable"
    await ticks(c, 20)
    check("Kalender 20 min weg: noch nichts", c.problems, {})
    await ticks(c, 15)
    check("Kalender 35 min weg", list(c.problems), ["calendar"])
    co.last_update_success = True
    await ticks(c, 1)
    check("Kalender wieder da", (c.problems, c.problem_since), ({}, None))

    lost.add("climate.saal")
    await ticks(c, 35)
    check("Thermostat weg", c.problems, {"thermostat_Saal": "Saal: Thermostat nicht erreichbar."})
    lost.clear()
    await ticks(c, 2)
    check("Thermostat wieder da", c.problems, {})

    # Befehle schlagen fehl bzw. haengen
    real = hass.services.async_call

    async def broken(domain, service, data=None, **kw):
        if domain == "climate":
            raise RuntimeError("keine Verbindung")
        return await real(domain, service, data, **kw)

    hass.services.async_call = broken
    hass.setpoints["climate.saal"] = 14.0
    await ticks(c, 20)
    check("Befehle schlagen fehl", list(c.problems), ["send_Saal"])

    async def hanging(domain, service, data=None, **kw):
        if domain == "climate":
            await asyncio.sleep(3600)
        return await real(domain, service, data, **kw)

    C.CALL_TIMEOUT = 0.01
    hass.services.async_call = hanging
    await asyncio.wait_for(ticks(c, 10), 20)
    check("Haengender Aufruf haelt den Takt nicht an", list(c.problems), ["send_Saal"])
    hass.services.async_call = real
    await ticks(c, 5)
    check("Befehle gehen wieder", (c.problems, hass.setpoints["climate.saal"]), ({}, 21.0))

    frozen["climate.saal"] = 14.0  # Befehl angenommen, Thermostat bleibt stehen
    await ticks(c, 60)
    check("Sollwert nicht uebernommen", list(c.problems), ["setpoint_Saal"])
    frozen.clear()
    await ticks(c, 2)

    # Automatik aus, Rueckgabe klappt erst nicht: bleibt vorgemerkt und wird nachgeholt
    hass.services.async_call = broken
    rt.settings[(None, "automatic")] = 0.0
    await c.async_suspend(None)
    await ticks(c, 20)
    check("Rueckgabe fehlgeschlagen", (sorted(c.problems), hass.modes["climate.saal"]), (["send_Küche", "send_Saal"], "heat"))
    hass.services.async_call = real
    await ticks(c, 5)
    check("Rueckgabe nachgeholt", (c.problems, hass.modes["climate.saal"], hass.modes["climate.kuche"]), ({}, "auto", "auto"))
    check("Automatik von Hand aus ist keine Stoerung", c.problems, {})

    # Fehler in einem Raum haelt den anderen nicht auf; Fehler im ganzen Takt
    rt.settings[(None, "automatic")] = 1.0
    c.resume(None)
    steer = c._steer

    async def bad(now, room, *a):
        if room == "Saal":
            raise ValueError("kaputt")
        return await steer(now, room, *a)

    c._steer = bad
    await ticks(c, 12)
    check("Fehler in einem Raum", (list(c.problems), hass.modes["climate.kuche"]), (["room_Saal"], "heat"))
    c._steer = steer
    tick = c._tick

    async def dead(now):
        raise ValueError("kaputt")

    c._tick = dead
    await ticks(c, 12)
    check("Fehler im Takt", "tick" in c.problems, True)
    c._tick = tick
    await ticks(c, 1)
    check("wieder in Ordnung", c.problems, {})
    async with c._lock:
        await ticks(c, 12)
        check("Takt haengt", list(c.problems), ["hang"])
    await ticks(c, 1)
    check("laeuft wieder", c.problems, {})
    await c.async_stop()

    one = (
        '<d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"><c:calendar-data>BEGIN:VEVENT\n'
        "SUMMARY:x\nDTSTART:20261222T100000Z\nDURATION:PT2H30M\nEND:VEVENT</c:calendar-data></d:multistatus>"
    )
    parsed = cal.parse_events(one)[0]
    check("Termin mit Dauer statt Ende", parsed.end - parsed.start, timedelta(hours=2, minutes=30))


asyncio.run(main())
print("Fehler:", failures or "keine")
sys.exit(1 if failures else 0)
