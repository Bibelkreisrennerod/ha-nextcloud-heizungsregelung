"""Ruhezeit vor einem Kalibrierlauf ueber einen Neustart hinweg (Messpunkt-Archiv auf der Platte)."""
import asyncio, os, sys, types, importlib
from datetime import datetime, timedelta, timezone
HERE=os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0,HERE)
import ha_stubs as stubs
pk=types.ModuleType("nextcloud_raumbelegung"); pk.__path__=[os.path.join(HERE,"..","..","custom_components","nextcloud_raumbelegung")]; sys.modules["nextcloud_raumbelegung"]=pk
C=importlib.import_module("nextcloud_raumbelegung.controller")
ROOMS={"Saal":"saal","Küche":"kuche"}; failed=[]
def check(name,got,want):
    print("ok  " if got==want else "FEHLER",name,got)
    if got!=want: failed.append(name)
def controller(hass):
    co=types.SimpleNamespace(data=types.SimpleNamespace(events=[],rooms=list(ROOMS),fetched=stubs.NOW[0]),last_update_success=False,last_exception="weg",calendar_usable=False,failing_calendars=[])
    return C.HeatingController(hass,types.SimpleNamespace(entry_id="e1",options={}),types.SimpleNamespace(coordinator=co,settings={(None,"automatic"):0.0},controller=None))
async def ticks(hass,c,minutes,valve=0):
    for _ in range(minutes):
        stubs.NOW[0]+=timedelta(minutes=1)
        for a in ROOMS.values():
            e=f"climate.{a}"
            hass.states[e]=stubs.State(hass.modes.get(e,"auto"),{"current_temperature":15.0,"temperature":hass.setpoints.get(e,14.0)})
            hass.states[f"sensor.{a}_heizkorper_0_heizen"]=stubs.State(str(valve),{"unit_of_measurement":"%"})
        await c._async_tick(stubs.NOW[0]); await asyncio.sleep(0)
def fresh():
    stubs.Store.DATA.clear(); stubs.CALL_LATER.clear()
    stubs.REG["ar"]=stubs.AR([stubs.Area(a,r) for r,a in ROOMS.items()])
    stubs.REG["er"]=stubs.ER([stubs.Ent(f"climate.{a}",a) for a in ROOMS.values()]+[stubs.Ent(f"sensor.{a}_heizkorper_0_heizen",a) for a in ROOMS.values()])
    stubs.NOW[0]=datetime(2026,12,25,8,0,tzinfo=timezone.utc)
    return stubs.Hass()
async def start(hass):
    c=controller(hass); await c.async_start(); c._learning_history=False; c._bootstrapped=True
    return c
def running(c): return c.calibration is not None and c.calibration.running
async def main():
    for pause,want in ((1,True),(5,True),(30,False)):
        hass=fresh(); c=await start(hass)
        await ticks(hass,c,60)
        await c.async_start_calibration(["Saal"],21.0,10.0,None)
        await c._async_on_shutdown(None)       # Home Assistant faehrt herunter
        stubs.NOW[0]+=timedelta(minutes=pause)
        c=await start(hass)
        await ticks(hass,c,36)                 # 60 + Pause + 36 min
        check(f"{pause} min Ausfall, danach gestartet:",running(c),want)
        if not want:
            await ticks(hass,c,62)
            check("  nach voller neuer Ruhezeit gestartet:",running(c),True)
    # Zwei kurze Neustarts hintereinander
    hass=fresh(); c=await start(hass); await ticks(hass,c,40); await c.async_start_calibration(["Saal"],21.0,10.0,None)
    for _ in range(2):
        await c._async_on_shutdown(None); stubs.NOW[0]+=timedelta(minutes=3); c=await start(hass); await ticks(hass,c,20)
    check("zwei kurze Neustarts, 86 min: wartet noch:",running(c),False)
    await ticks(hass,c,12); check("  danach gestartet:",running(c),True)
    # Vor dem Neustart wurde aufgeheizt: nur die Zeit danach zaehlt
    hass=fresh(); c=await start(hass); await ticks(hass,c,60); await ticks(hass,c,10,100); await ticks(hass,c,20)
    await c.async_start_calibration(["Saal"],21.0,10.0,None)
    await c._async_on_shutdown(None); stubs.NOW[0]+=timedelta(minutes=2); c=await start(hass)
    await ticks(hass,c,30); check("Aufheizen vor dem Neustart, zu frueh:",running(c),False)
    await ticks(hass,c,45); check("  90 min nach dem Aufheizen gestartet:",running(c),True)
def relearn():
    """Neulernen aus der Historie: ein Ventil, das seit 20 h auf 0 % steht, unterbricht die Ruhe nicht."""
    H=importlib.import_module("nextcloud_raumbelegung.history"); L=importlib.import_module("nextcloud_raumbelegung.learning"); P=importlib.import_module("nextcloud_raumbelegung.physics")
    end=datetime(2026,12,28,22,0,tzinfo=timezone.utc); start=end-timedelta(hours=24)
    every=[start+timedelta(minutes=5*i) for i in range(289)]
    room=H.RoomSeries(temps=[[(t,11.0-0.1*(i%2)) for i,t in enumerate(every)]],targets=[[(t,12.0) for t in every]],valves=[[(start,19.0),(start+timedelta(hours=4),0.0)]])
    lr=L.Learner(); H.replay(lr,{"Saal":room},[(t,5.0) for t in every],[],start,end,{"Saal":120.0},P.PlantParams())
    check("Neulernen, Ventil seit 20 h zu: Ruhe seit mindestens 19 h",lr.quiet_for(end)>=timedelta(hours=19),True)
relearn()
asyncio.run(main()); sys.exit(1 if failed else 0)
