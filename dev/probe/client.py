"""Client side of the step 0 probe: talks to the probe plugin and prints what works and how fast."""
import json
import socket
import sys
import time

port, mode = int(sys.argv[1]), sys.argv[3]
sock = socket.create_connection(("127.0.0.1", port))
f = sock.makefile("rwb")


def call(code, via="event", timeout=15):
    t = time.perf_counter()
    f.write((json.dumps({"code": code, "via": via, "timeout": timeout}) + "\n").encode("utf-8"))
    f.flush()
    reply = json.loads(f.readline().decode("utf-8"))
    reply["roundtrip_ms"] = round((time.perf_counter() - t) * 1000, 2)
    return reply


def show(title, r):
    print("%-34s ok=%s main=%s roundtrip=%sms run=%sms result=%s" % (
        title, r.get("ok"), r.get("main"), r.get("roundtrip_ms"), r.get("ms"), r.get("result")))
    if r.get("out"):
        print("    out:", r["out"].strip()[:400])
    if r.get("err"):
        print("    err:", r["err"].strip()[-600:])


works = []
for via in (("loop",) if mode == "headless" else ("event", "timer")):
    r = call("result = c4d.GetC4DVersion()", via, 8)
    show("hand-over via %s" % via, r)
    if r.get("ok"):
        works.append(via)
if not works:
    print("NEITHER hand-over works in this mode")
    sys.exit(1)

for via in works:
    times = [call("result = 1", via)["roundtrip_ms"] for _ in range(40)]
    times.sort()
    print("%-34s median %.2fms  worst %.2fms" % ("40 round trips via %s" % via, times[20], times[-1]))
via = works[0]

show("state survives between calls 1/2", call("""
doc = c4d.documents.BaseDocument()
cube = c4d.BaseObject(c4d.Ocube)
doc.InsertObject(cube)
result = 'made a cube'
""", via))
show("state survives between calls 2/2", call("""
print('still here:', cube.GetName(), 'objects:', len(doc.GetObjects()))
result = cube[c4d.PRIM_CUBE_LEN]
""", via))
show("error comes back readable", call("result = no_such_name + 1", via))

RENDER = r"""
import os, time
OUT = %r
d = c4d.documents.BaseDocument()
s = c4d.BaseObject(c4d.Osphere); d.InsertObject(s)
sky = c4d.BaseObject(c4d.Osky); d.InsertObject(sky)
cam = c4d.BaseObject(c4d.Ocamera); cam.SetAbsPos(c4d.Vector(0, 0, -600)); d.InsertObject(cam)
bd = d.GetRenderBaseDraw()
if bd: bd.SetSceneCamera(cam)
rd = d.GetActiveRenderData()
rd[c4d.RDATA_RENDERENGINE] = 1029525
vp = c4d.documents.BaseVideoPost(1029525); rd.InsertVideoPost(vp); vp[3001] = 1
rd[c4d.RDATA_XRES] = 480.0; rd[c4d.RDATA_YRES] = 270.0; rd[c4d.RDATA_FILMASPECT] = 480.0 / 270
d.ExecutePasses(None, True, True, True, c4d.BUILDFLAGS_NONE)
bmp = c4d.bitmaps.BaseBitmap(); bmp.Init(480, 270, 24)
t = time.time()
res = c4d.documents.RenderDocument(d, rd.GetDataInstance(), bmp, c4d.RENDERFLAGS_EXTERNAL)
bmp.Save(OUT, c4d.FILTER_PNG)
c4d.documents.KillDocument(d)
result = 'render code %%s, %%.1fs' %% (res, time.time() - t)
"""
for n in (1, 2, 3):
    show("Octane render #%d (warm session)" % n, call(RENDER % (sys.argv[2] + "_%d.png" % n), via, 180))
show("ask Cinema 4D to quit", call("__quit__", via))
