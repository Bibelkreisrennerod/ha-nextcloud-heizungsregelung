"""Ohne Nextcloud: Start mit letztem Stand oder bekannten Raeumen, Messen laeuft, Steuerung uebergibt ans Profil."""
import asyncio
import importlib
import json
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
K = importlib.import_module("nextcloud_raumbelegung.coordinator")
C = importlib.import_module("nextcloud_raumbelegung.controller")
cal = importlib.import_module("nextcloud_raumbelegung.caldav")
failures = []


def check(label, got, want):
    ok = got == want
    print("ok  " if ok else "FEHL", label, "->", got, "" if ok else f"(erwartet {want})")
    if not ok:
        failures.append(label)


class Client:
    online = True
    events: list = []

    def __init__(self, *a):
        pass

    async def async_get_events(self, *a):
        if not Client.online:
            raise cal.NextcloudError("Network unreachable")
        return list(Client.events)

    async def async_get_room_names(self):
        return ["Saal", "Küche"]


K.NextcloudClient = Client


class Entry:
    entry_id = "e1"
    options: dict = {}
    data = {"url": "x", "username": "x", "password": "x", "calendars": [{"url": "c", "name": "Gemeinde"}]}


hass = stubs.Hass()
rooms = {"Saal": "saal", "Küche": "kuche"}
stubs.REG["ar"] = stubs.AR([stubs.Area(a, r) for r, a in rooms.items()])
stubs.REG["er"] = stubs.ER([stubs.Ent(f"climate.{a}", a) for a in rooms.values()])


def publish():
    for a in rooms.values():
        hass.states[f"climate.{a}"] = stubs.State(
            hass.modes.get(f"climate.{a}", "auto"),
            {"current_temperature": 15.0, "temperature": hass.setpoints.get(f"climate.{a}", 14.0)},
        )
    hass.states["weather.home"] = stubs.State("rainy", {"temperature": 3.0})


async def ticks(controller, n):
    for _ in range(n):
        stubs.NOW[0] += timedelta(minutes=1)
        publish()
        await controller._async_tick(stubs.NOW[0])
        await asyncio.sleep(0)


async def main():
    start = stubs.NOW[0] = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)
    # Neueinrichtung ohne Verbindung: nichts bekannt, Einrichtung wird spaeter wiederholt
    Client.online = False
    check("nichts bekannt", await K.RoomCoordinator(hass, Entry()).async_start(), False)
    # Update von 0.7: kein gespeicherter Stand, aber Geraete der Raeume
    stubs.DR.devices = [
        types.SimpleNamespace(name="Saal", model="Raum", identifiers=set()),
        types.SimpleNamespace(name="Küche", model="Raum", identifiers=set()),
        types.SimpleNamespace(name="Kessel", model="Pelletkessel (StokerCloud)", identifiers=set()),
    ]
    co = K.RoomCoordinator(hass, Entry())
    check("Start nur mit Raeumen", await co.async_start(), True)
    check("Raeume aus den Geraeten", (co.data.rooms, co.calendar_usable), (["Saal", "Küche"], False))
    rt = K.RuntimeData(coordinator=co)
    rt.settings[(None, "automatic")] = 1.0
    hass.modes.update({"climate.saal": "heat", "climate.kuche": "heat"})  # vor dem Ausfall gesteuert
    hass.setpoints.update({"climate.saal": 21.0})
    c = C.HeatingController(hass, Entry(), rt)
    await c.async_start()
    c._learning_history = False
    await ticks(c, 40)
    check("Heizgruppen am Homematic-Profil", dict(hass.modes), {"climate.saal": "auto", "climate.kuche": "auto"})
    check("Messpunkte laufen weiter", len(c.learner.archive) >= 7, True)
    check("Status", (c.status["kalender_ok"], c.status["kalender_stand"], c.rooms["Saal"].status["temp"]), (False, None, 15.0))
    check("Meldung", "Homematic-Profil" in stubs.NOTES["nextcloud_raumbelegung_nextcloud"][1], True)
    # Kalender wieder da: Steuerung uebernimmt
    Client.online = True
    Client.events = [cal.RoomEvent("Chor", start + timedelta(days=2), start + timedelta(days=2, hours=2), False, ["Saal"], "", "Gemeinde", ["x"])]
    await co.async_refresh()
    await ticks(c, 5)
    check("Steuerung wieder aktiv", (hass.modes["climate.saal"], c.rooms["Saal"].manual_until), ("heat", None))
    # Neustart ohne Nextcloud: gespeicherter Stand
    key = "nextcloud_raumbelegung.e1.termine"
    stubs.Store.DATA[key] = json.loads(json.dumps(stubs.Store.DATA[key]))
    Client.online = False
    co2 = K.RoomCoordinator(hass, Entry())
    check("Start mit gespeichertem Stand", (await co2.async_start(), co2.calendar_usable, co2.data.events), (True, True, Client.events))
    stubs.NOW[0] += timedelta(days=6, minutes=1)
    check("Stand veraltet", co2.calendar_usable, False)
    await c.async_stop()


asyncio.run(main())
sys.exit(1 if failures else 0)
