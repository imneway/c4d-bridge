"""End-to-end test of the looking tools (scene, describe, shot, render, open, save).

    python dev\\test_tools.py 2025

Restarts the workbench first, so that the viewport pictures are taken in a fresh Cinema 4D.
"""
import os
import re
import subprocess
import sys
import time

os.environ["C4D_BRIDGE_NAME"] = "test"   # a workbench of its own: never stop the one other sessions use

VERSION = sys.argv[1] if len(sys.argv) > 1 else "2025"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLI = [sys.executable, os.path.join(ROOT, "cli", "c4d_cli.py"), "-V", VERSION]
OUT = os.path.join(ROOT, "dev", "out")
os.makedirs(OUT, exist_ok=True)
failed = []
sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def c4d(*args, stdin=None, timeout=600):
    t = time.time()
    p = subprocess.run(CLI + list(args), input=stdin, capture_output=True, timeout=timeout, encoding="utf-8")
    p.seconds = time.time() - t
    return p


def check(name, ok, detail=""):
    print("%s  %s%s" % ("PASS" if ok else "FAIL", name, ("   " + detail) if detail else ""))
    if not ok:
        failed.append(name)


def out(name):
    file = os.path.join(OUT, name)
    if os.path.exists(file):
        os.remove(file)
    return file


def colours(file):
    """How many different colours a picture has, counted inside the workbench."""
    p = c4d("run", "-c", "import sys\nb = c4d.bitmaps.BaseBitmap(); b.InitWith(sys.argv[1])\n"
            "print(len({tuple(b.GetPixel(x, y)) for x in range(0, b.GetBw(), 8) for y in range(0, b.GetBh(), 8)}), b.GetBw(), b.GetBh())", file)
    return [int(x) for x in p.stdout.split()] if p.returncode == 0 else [0, 0, 0]


BUILD = '''
floor = c4d.BaseObject(c4d.Oplane); floor.SetName("Floor"); floor[c4d.PRIM_PLANE_WIDTH] = 2000; floor[c4d.PRIM_PLANE_HEIGHT] = 2000; floor.SetAbsPos(c4d.Vector(0, -0.5, 0)); doc.InsertObject(floor)
group = c4d.BaseObject(c4d.Onull); group.SetName("Group"); doc.InsertObject(group)
ball = c4d.BaseObject(c4d.Osphere); ball.SetName("Ball"); ball.SetAbsPos(c4d.Vector(-130, 100, 0)); ball.InsertUnder(group)
box = c4d.BaseObject(c4d.Ocube); box.SetName("Box"); box.SetAbsPos(c4d.Vector(130, 100, 0)); box.SetAbsRot(c4d.Vector(0.5, 0, 0)); box.InsertUnder(group)
mat = c4d.BaseMaterial(1029501); mat.SetName("Paint"); doc.InsertMaterial(mat)
tag = ball.MakeTag(c4d.Ttexture); tag[c4d.TEXTURETAG_MATERIAL] = mat
spare = c4d.BaseMaterial(1029501); doc.InsertMaterial(spare, mat); spare.SetName("Paint")   # same name, used by nothing
gold = c4d.BaseMaterial(c4d.Mmaterial); gold.SetName("Metal:Gold"); doc.InsertMaterial(gold, spare)
bc = c4d.GetCustomDataTypeDefault(c4d.DTYPE_REAL); bc[c4d.DESC_NAME] = "Wobble"; box[box.AddUserData(bc)] = 0.25
sky = c4d.BaseObject(c4d.Osky); sky.SetName("Sky"); doc.InsertObject(sky)
cam = c4d.BaseObject(c4d.Ocamera); cam.SetName("Cam"); cam.SetAbsPos(c4d.Vector(0, 260, -900)); cam.SetAbsRot(c4d.Vector(0, -0.18, 0)); doc.InsertObject(cam)
doc.GetRenderBaseDraw().SetSceneCamera(cam)
doc.SetActiveObject(box)
lamp = c4d.BaseObject(c4d.Olight); lamp.SetName("Lamp"); lamp.SetAbsPos(c4d.Vector(300, 500, -300)); doc.InsertObject(lamp)
rd = doc.GetActiveRenderData(); rd.SetName("Mine"); rd[c4d.RDATA_XRES] = 800.0; rd[c4d.RDATA_YRES] = 450.0; rd[c4d.RDATA_LOCKRATIO] = True
r = 150.0
'''

try:
    c4d("stop")
    c4d("start", "--idle", "10")   # the test workbench goes away by itself afterwards
    c4d("run", "-", stdin=BUILD)

    p = c4d("scene")
    text = p.stdout
    check("scene lists the tree, the material and its user, the camera and the selection",
          all(s in text for s in ("objects: 7", "\n  Group [Null]\n    Box [Cube]", "pos (130, 100, 0)", "rot (28.65, 0, 0) deg",
                                  "tags: Material:Paint", "Paint [Octane Material]  on: Ball\n  Paint [Octane Material]  (not used)", "camera: Cam at (0, 260, -900)", "SELECTED",
                                  "Floor [Plane]  pos (0, -0.5, 0)", "materials: 3",
                                  "800x450", 'setting "Mine"')), "%d lines" % len(text.splitlines()))

    p = c4d("describe", "Box", "--find", "size")
    check("describe finds a parameter by name, with id and value", "1100" in p.stdout and "(200, 200, 200)" in p.stdout and "PRIM_CUBE_LEN" in p.stdout, p.stdout.strip().splitlines()[-1].strip())
    p = c4d("describe", "Paint", "--find", "material type")
    check("describe shows the choices of a drop-down", "2510=Diffuse" in p.stdout and "(Diffuse)" in p.stdout)
    p = c4d("describe", "Ball:material", "--find", "projection")
    check("describe reaches a tag as Object:Tag", "Projection" in p.stdout, p.stdout.strip().splitlines()[0])
    p = c4d("describe", "render", "--find", "width")
    check("describe reaches the render setting", "800" in p.stdout)
    p = c4d("describe", "Box", "--find", "wobble")
    check("describe gives user data its two-part id", "700,1" in p.stdout and "0.25" in p.stdout, p.stdout.strip().splitlines()[-1].strip())
    p = c4d("describe", "Metal:Gold", "--find", "name")
    check("describe finds a material that has a colon in its name", p.stdout.startswith("Metal:Gold ["))
    p = c4d("describe", "Nobody")
    check("describe says so when nothing has that name", "nothing by that name" in p.stdout)

    file = out("tools_shot_%s.png" % VERSION)
    p = c4d("shot", file, "--size", "640x360")
    n = colours(file)
    check("shot: a real picture on the first try, in a fresh Cinema 4D, with an Octane material in the scene",
          p.returncode == 0 and n[0] > 40 and n[1:] == [640, 360], "%d colours, %.1fs" % (n[0], p.seconds))

    sizes = []
    for n in range(12):   # many, at changing sizes: the viewport renderer of Cinema 4D 2026 crashed within five
        again = out("tools_shot_again_%s.png" % VERSION)
        c4d("shot", again, "--size", "%dx%d" % (960 - n % 3 * 160, 540 - n % 3 * 90))
        sizes.append(colours(again))
    check("twelve more shots work, and the document keeps its materials", "tags: Material:Paint" in c4d("scene").stdout
          and all(c[0] > 40 for c in sizes) and [c[1:] for c in sizes] == [[960, 540], [800, 450], [640, 360]] * 4,
          "colours %d to %d" % (min(c[0] for c in sizes), max(c[0] for c in sizes)))

    file = out("tools_render_%s.png" % VERSION)
    p = c4d("render", file, "--size", "640x360", "--samples", "300")
    n = colours(file)
    check("render: an Octane picture at the size asked for", p.returncode == 0 and n[0] > 40 and n[1:] == [640, 360], "%d colours, %.1fs  %s" % (n[0], p.seconds, p.stderr.strip()[-150:]))
    q = c4d("scene")
    check("render leaves the document's own render settings alone", 'setting "Mine"' in q.stdout and "800x450" in q.stdout
          and c4d("run", "-c", "print(doc.GetFirstRenderData().GetNext())").stdout.strip() == "None")

    file = out("tools_default_%s.jpg" % VERSION)
    p = c4d("render", file, "--samples", "100")
    n = colours(file)
    check("render: without a size it uses the document's, and writes .jpg", n[1:] == [800, 450] and n[0] > 40, "%s" % n)

    file = out("tools_long_%s.png" % VERSION)
    slow = subprocess.Popen(CLI + ["render", file, "--size", "3840x2160", "--samples", "20000"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8")
    time.sleep(6)
    s = c4d("status").stdout
    c4d("cancel")
    t = time.time()
    err = slow.communicate(timeout=60)[1]
    check("a render shows its progress in status and stops within seconds when cancelled",
          "render " in s and "%" in s and slow.returncode == 1 and "cancelled" in err and "Traceback" not in err
          and time.time() - t < 5 and not os.path.exists(file), [l for l in s.splitlines() if VERSION in l][0].split(",", 1)[-1].strip())

    p = c4d("render", out("tools_limit_%s.png" % VERSION), "--size", "3840x2160", "--samples", "20000", "-t", "4")
    check("a render that exceeds its time limit is stopped, the workbench stays usable",
          p.returncode == 124 and p.seconds < 9 and c4d("run", "-c", "print(len(doc.GetObjects()))").stdout.strip() == "5", "%.1fs" % p.seconds)

    p = c4d("run", "-c", "print(r, 'json' in dir())")   # shot and render use both names themselves
    check("the built-in commands leave the script's variables alone", p.stdout.split() == ["150.0", "False"], p.stdout.strip())

    file = out("tools_scene_%s.c4d" % VERSION)
    p = c4d("save", file)
    c4d("reset")
    empty = c4d("scene").stdout
    q = c4d("open", file)
    back = c4d("scene").stdout
    check("save, reset and open bring the scene back", p.returncode == 0 and "objects: 0" in empty and q.returncode == 0
          and "objects: 7" in back and "Paint [Octane Material]  on: Ball" in back and os.path.basename(file) in back)

    p = c4d("shot", out("tools_bad.png"), "--size", "640")
    q = c4d("run", "-c", "bridge.shot(r'%s', size=(640, 0))" % out("tools_bad.png"))
    check("a size that makes no sense is refused with a clear message", p.returncode == 2 and "WIDTHxHEIGHT" in p.stderr
          and q.returncode == 1 and "size must be" in q.stderr)

    p = c4d("types", "--find", "octane")
    q = c4d("describe", "type:1029508", "--find", "color space")
    check("types lists what Octane adds, and describe can look into a type that is not in the scene",
          "1029508    shader     Image Texture" in p.stdout and "1029501    material   Octane Material" in p.stdout
          and "1029526    tag        Octane Light" in p.stdout and "1=sRGB" in q.stdout, "%d Octane types" % len(p.stdout.splitlines()))

    c4d("reset")
    studio = '''
import sys
o = bridge.octane
floor = c4d.BaseObject(c4d.Oplane); floor.SetName("Floor"); floor[c4d.PRIM_PLANE_WIDTH] = 4000; floor[c4d.PRIM_PLANE_HEIGHT] = 4000; doc.InsertObject(floor)
balls = []
for i, name in enumerate(("Red", "Gold", "Glass", "Glow")):
    b = c4d.BaseObject(c4d.Osphere); b.SetName(name); b.SetAbsPos(c4d.Vector(-360 + i * 240, 100, 0)); doc.InsertObject(b); balls.append(b)
o.assign(floor, o.material("Floor", color=(0.5, 0.5, 0.5), roughness=0.6))
o.assign(balls[0], o.material("Red", color=(0.8, 0.08, 0.08), roughness=0.25))
o.assign(balls[1], o.material("Gold", color=(1.0, 0.76, 0.33), roughness=0.2, metallic=1.0))
o.assign(balls[2], o.material("Glass", kind="specular", roughness=0.0, index=1.5))
o.assign(balls[3], o.material("Glow", color=(0, 0, 0), emission=8.0))
o.light("Key", pos=(400, 600, -500), target=(0, 100, 0), power=12, size=(400, 400))
o.environment(color=(0.25, 0.3, 0.4))
o.camera(pos=(0, 350, -1100), target=(0, 90, 0), focal=30)
o.settings(kernel="pathtracing", samples=300, size=(640, 360))
b = c4d.bitmaps.BaseBitmap(); b.InitWith(bridge.render(sys.argv[1], samples=300)["path"])
def at(x, y): return tuple(b.GetPixel(x, y))
print(at(151, 175), at(264, 175), at(489, 175), at(320, 300), b.GetBw(), b.GetBh())
'''
    file = out("tools_studio_%s.png" % VERSION)
    p = c4d("run", "-", file, stdin=studio)
    s = c4d("scene").stdout
    try:
        red, gold, glow, floor = [tuple(int(n) for n in part.strip("() ").split(",")) for part in p.stdout.split(")")[:4]]
    except ValueError:
        red = gold = glow = floor = (0, 0, 0)
    check("the ready-made Octane set-ups give the picture they should: red ball, gold ball, glowing ball, lit floor",
          p.returncode == 0 and red[0] > 2 * red[1] and red[0] > 2 * red[2] and gold[0] > gold[2] + 40 and min(glow) > 100 and min(floor) > 60   # the glowing ball's own colour is black
          and "Octane kernel: Path Tracing" in s and "640x360" in s and "tags: Octane Light" in s and "tags: Octane Environment" in s and "tags: Octane Camera" in s,
          "red %s gold %s glow %s floor %s  %s" % (red, gold, glow, floor, p.stderr.strip()[-200:]))

    c4d("reset")
    undo = '''
o = bridge.octane
view = doc.GetRenderBaseDraw()
main = bridge.insert(c4d.BaseObject(c4d.Ocamera)); main.SetName("MainCam"); view.SetSceneCamera(main)
doc.StartUndo(); o.camera(name="New"); doc.EndUndo()
print(view.GetSceneCamera(doc).GetName())
doc.DoUndo()
print(view.GetSceneCamera(doc).GetName(), doc.SearchObject("New"))
rig = bridge.insert(c4d.BaseObject(c4d.Onull)); rig.SetAbsRot(c4d.Vector(1.2, 0.3, 0)); rig.SetAbsPos(c4d.Vector(50, 0, 80))
cam = bridge.insert(c4d.BaseObject(c4d.Ocamera), parent=rig); cam.SetAbsPos(c4d.Vector(0, 200, -500))
o.look_at(cam, (0, 100, 0))
aim = (c4d.Vector(0, 100, 0) - cam.GetMg().off).GetNormalized()
print(round((cam.GetMg().v3 - aim).GetLength(), 4))
'''
    p = c4d("run", "-", stdin=undo)
    check("undoing a new camera goes back to the camera used before, and look_at aims right under a turned parent",
          p.returncode == 0 and p.stdout.split() == ["New", "MainCam", "None", "0.0"], (p.stdout + p.stderr).strip()[-200:])

    log = os.path.join(os.environ["LOCALAPPDATA"], "c4d-bridge", "workbench-%s-test.log" % VERSION)
    before = os.path.getsize(log)
    p = c4d("render", out("tools_samples.png"), "--size", "160x90", "--samples", "24")
    with open(log, "rb") as f:
        f.seek(before)
        seen = re.findall(rb"maxspp:\d+/(\d+)", f.read())
    check("the samples asked for are the samples Octane renders with", p.returncode == 0 and seen and seen[-1] == b"24",
          "maxspp %s" % (seen[-1].decode() if seen else "?"))

    p = c4d("render", out("tools_bad.gif"))
    check("an unsupported picture type is refused with a clear message", p.returncode == 1 and "unsupported picture type" in p.stderr)
finally:
    c4d("stop")

print("\n%s: %s" % (VERSION, "ALL PASSED" if not failed else "FAILED: " + "; ".join(failed)))
sys.exit(1 if failed else 0)
