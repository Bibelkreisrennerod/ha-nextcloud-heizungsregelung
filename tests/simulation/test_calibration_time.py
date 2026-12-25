"""Kalibrierlauf ohne Zeitgrenze: laeuft ueber 6 h, weicht dem naechsten Termin."""
import asyncio, sys
sys.argv=[sys.argv[0],"none"]
import importlib.util, os
HERE=os.path.dirname(os.path.abspath(__file__))
src=open(os.path.join(HERE,"test_controller.py"),encoding="utf-8").read()
src=src[:src.rindex("asyncio.run(")]  # nur Aufbau, kein Lauf
g={"__file__":os.path.join(HERE,"test_controller.py"),"__name__":"setup"}
exec(compile(src,"test_controller.py","exec"),g)
stubs,ctl,cal,rt,hass,ROOMS=(g[k] for k in ("stubs","ctl","cal","rt","hass","ROOMS"))
timedelta=g["timedelta"]; failed=[]
def check(name,ok,info=""):
    print("ok  " if ok else "FEHLER",name,info)
    if not ok: failed.append(name)
async def start(hours,events=(),target=90.0):
    """Neuer Regler; Ziel 90 °C ist unerreichbar, der Lauf endet also nie von selbst."""
    stubs.NOW[0]=g["datetime"](2026,11,18,12,0,tzinfo=g["timezone"].utc)
    stubs.Store.DATA.clear(); stubs.NOTES.clear()
    for r in ROOMS: g["temps"][r]=14.0
    now=stubs.NOW[0]
    rt.coordinator.data=g["Data"]([cal.RoomEvent("Termin",now+timedelta(hours=h),now+timedelta(hours=h+1),False,["Saal"],"","Gemeinde") for h in events],list(ROOMS))
    c=g["c"]=ctl.HeatingController(hass,g["Entry"](),rt); stubs.CALL_LATER.clear(); await c.async_start()
    for cb in list(stubs.CALL_LATER): await cb(stubs.NOW[0])
    rt.settings[(None,"automatic")]=0.0
    await c.async_start_calibration(["Saal"],target,None,hours)
    return c
async def run(c,hours):
    for _ in range(int(hours*60)):
        await g["minutes"](1)
        if c.calibration is None: break
    await asyncio.sleep(0)
    return "".join(str(v) for k,v in stubs.NOTES.items() if k.endswith("_calibration"))
async def main():
    c=await start(None); note=await run(c,20)
    check("ohne Grenze nach 20 h noch aktiv",c.calibration is not None and c.calibration.running)
    back=ctl.Calibration.from_dict(c.calibration.to_dict())
    check("Speichern und Lesen ohne Grenze",back.hours is None)
    old={**c.calibration.to_dict(),"hours":12.0}
    check("gespeicherter Lauf mit Grenze bleibt lesbar",ctl.Calibration.from_dict(old).hours==12.0)
    c=await start(3.0); note=await run(c,10)
    check("eigene Grenze bricht weiter ab",c.calibration is None and "Zeit" in note,note[:60])
    c=await start(None,[30]); note=await run(c,30)
    left=(rt.coordinator.data.events[0].start-stubs.NOW[0]).total_seconds()/3600
    check("weicht dem naechsten Termin",c.calibration is None and "Termin" in note and 0<left<=13,f"{left:.1f} h vorher")
    c=await start(None,target=17.0); note=await run(c,20)
    check("endet bei erreichtem Ziel",c.calibration is None and "beendet" in note)
asyncio.run(main())
sys.exit(1 if failed else 0)
