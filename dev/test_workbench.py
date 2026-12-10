"""End-to-end test of the workbench: drives the real `c4d` command against a real Cinema 4D.

    python dev\\test_workbench.py 2025

Starts its own workbench and stops it at the end, also when a check fails.
"""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time

os.environ["C4D_BRIDGE_NAME"] = "test"   # a workbench of its own: never stop the one other sessions use

VERSION = sys.argv[1] if len(sys.argv) > 1 else "2025"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLI = [sys.executable, os.path.join(ROOT, "cli", "c4d_cli.py"), "-V", VERSION]
HOME = os.path.join(os.environ["LOCALAPPDATA"], "c4d-bridge")
OUT = os.path.join(ROOT, "dev", "out")
os.makedirs(OUT, exist_ok=True)
failed = []
sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def c4d(*args, stdin=None, timeout=400):
    t = time.time()
    p = subprocess.run(CLI + list(args), input=stdin, capture_output=True, timeout=timeout, encoding="utf-8")
    p.seconds = time.time() - t
    return p


def check(name, ok, detail=""):
    print("%s  %s%s" % ("PASS" if ok else "FAIL", name, ("   " + detail) if detail else ""))
    if not ok:
        failed.append(name)


def running():
    return ("%s  not running" % VERSION) not in c4d("status").stdout


try:
    c4d("stop")
    both = [subprocess.Popen(CLI + ["run", "-c", "import os; print(os.getpid())"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8") for _ in range(2)]
    pids = [b.communicate(timeout=300)[0].strip() for b in both]
    check("two commands at the same moment start one workbench between them", pids[0].isdigit() and pids[0] == pids[1], " / ".join(pids))
    c4d("stop")
    p = c4d("start")
    check("start", p.returncode == 0 and "ready" in p.stderr, "%.0fs" % p.seconds)
    p = c4d("start")
    check("second start does not launch another one", "already running" in p.stderr)

    times = []
    for i in range(10):
        p = c4d("run", "-c", "print(c4d.GetC4DVersion())")
        times.append(p.seconds)
    check("run a line of code", p.returncode == 0 and p.stdout.strip().startswith(VERSION),
          "whole command %.0f ms (median of 10)" % (sorted(times)[5] * 1000))

    c4d("run", "-", stdin="kept = {'n': 41}\ncube = c4d.BaseObject(c4d.Ocube)\ndoc.InsertObject(cube)\n")
    p = c4d("run", "-c", "print(kept['n'] + 1, cube.GetName(), len(doc.GetObjects()))")
    check("variables and scene survive between commands", p.stdout.split() == ["42", "Cube", "1"], p.stdout.strip())

    text = "\u4e2d\u6587 \u2713 \u00e9"
    p = c4d("run", "-c", "print(%r)" % text)
    check("non-English text comes back intact", p.stdout.strip() == text, p.stdout.strip())

    with tempfile.TemporaryDirectory() as tmp:
        script = os.path.join(tmp, "脚本 one.py")
        with open(script, "w", encoding="utf-8") as f:
            f.write("import sys\nprint(sys.argv[1:], __file__ == sys.argv[0])\n\ndef broken():\n    return 1 / 0\n\nif 'boom' in sys.argv:\n    broken()\n")
        p = c4d("run", script, "a", "--b")
        check("run a file with arguments", p.stdout.strip() == "['a', '--b'] True", p.stdout.strip())
        with open(script, "r+b") as f:   # the same file saved the way Windows PowerShell 5 does, with a byte order mark
            body = f.read()
            f.seek(0)
            f.write(b"\xef\xbb\xbf" + body)
        p = c4d("run", script, "x")
        check("a script that starts with a byte order mark runs", p.stdout.strip() == "['x'] True", p.stdout.strip() + p.stderr.strip()[-120:])
        p = c4d("run", script, "boom")
        check("an error gives exit code 1, the output so far and a traceback pointing into the file",
              p.returncode == 1 and "['boom']" in p.stdout and "ZeroDivisionError" in p.stderr
              and "line 5, in broken" in p.stderr and "return 1 / 0" in p.stderr and "c4dbridge" not in p.stderr,
              p.stderr.strip().splitlines()[-1] if p.stderr.strip() else "")

    p = c4d("run", "-c", "import sys; print(sys.argv[1:])", "--foo", "", "-c")
    check("everything after the code goes to the script untouched", p.stdout.strip() == "['--foo', '', '-c']", p.stdout.strip() + p.stderr.strip()[-120:])

    p = c4d("run", "-t", "2", "-c", "print('began', flush=True)\nwhile True:\n    pass\n")
    check("a script that never ends is cancelled after the time limit, what it printed is kept",
          p.returncode == 124 and "began" in p.stdout and "cancelled" in p.stderr, "%.1fs" % p.seconds)
    p = c4d("run", "-c", "print(kept['n'])")
    check("the workbench is unharmed after a cancel", p.stdout.strip() == "41")

    slow = subprocess.Popen(CLI + ["run", "-c", "import time; time.sleep(4); print('slow done')"], stdout=subprocess.PIPE, encoding="utf-8")
    time.sleep(1.5)
    p = c4d("status")
    check("status answers while a job is running", "busy" in p.stdout, p.stdout.splitlines()[VERSION == "2026"].strip())
    q = c4d("run", "-c", "print('queued job ran')")
    check("a second job waits its turn", q.stdout.strip() == "queued job ran" and slow.communicate()[0].strip() == "slow done")

    # a job that gives up while it is still waiting must not touch the job in front of it
    front = subprocess.Popen(CLI + ["run", "-c", "import time\nfor i in range(50): time.sleep(0.1)\nprint('front finished')"], stdout=subprocess.PIPE, encoding="utf-8")
    time.sleep(1)
    p = c4d("run", "-t", "1", "-c", "open(%r, 'w').close()" % os.path.join(OUT, "must_not_exist.txt"))
    check("a waiting job that times out is dropped without disturbing the running one",
          p.returncode == 124 and "before it started" in p.stderr and front.communicate()[0].strip() == "front finished"
          and not os.path.exists(os.path.join(OUT, "must_not_exist.txt")), p.stderr.strip().splitlines()[-2] if p.stderr.strip() else "")

    state = json.load(open(os.path.join(HOME, "workbench-%s-test.json" % VERSION), encoding="utf-8"))
    with socket.create_connection(("127.0.0.1", state["port"]), timeout=5) as s:
        s.sendall(b'{"op": "run", "code": "print(1)", "token": "not the token"}\n')
        answer = s.recv(4096).decode()
    check("a request without the right token is refused", "wrong token" in answer)

    picture = os.path.join(OUT, "test_render_%s.png" % VERSION)
    if os.path.exists(picture):
        os.remove(picture)
    render = r'''
import time
d = c4d.documents.BaseDocument()
for x, kind in ((-130, c4d.Osphere), (130, c4d.Ocube)):
    o = c4d.BaseObject(kind); o.SetAbsPos(c4d.Vector(x, 0, 0)); d.InsertObject(o)
d.InsertObject(c4d.BaseObject(c4d.Osky))
cam = c4d.BaseObject(c4d.Ocamera); cam.SetAbsPos(c4d.Vector(0, 120, -800)); cam.SetAbsRot(c4d.Vector(0, -0.15, 0)); d.InsertObject(cam)
if d.GetRenderBaseDraw(): d.GetRenderBaseDraw().SetSceneCamera(cam)
rd = d.GetActiveRenderData()
rd[c4d.RDATA_RENDERENGINE] = 1029525
vp = c4d.documents.BaseVideoPost(1029525); rd.InsertVideoPost(vp); vp[3001] = 1
rd[c4d.RDATA_XRES] = 480.0; rd[c4d.RDATA_YRES] = 270.0; rd[c4d.RDATA_FILMASPECT] = 480.0 / 270
d.ExecutePasses(None, True, True, True, c4d.BUILDFLAGS_NONE)
bmp = c4d.bitmaps.BaseBitmap(); bmp.Init(480, 270, 24)
t = time.time()
res = c4d.documents.RenderDocument(d, rd.GetDataInstance(), bmp, c4d.RENDERFLAGS_EXTERNAL)
shades = len({tuple(bmp.GetPixel(x, y)) for x in range(0, 480, 8) for y in range(0, 270, 8)})
bmp.Save(sys.argv[1], c4d.FILTER_PNG)
c4d.documents.KillDocument(d)
print(res, shades, round(time.time() - t, 1))
'''
    took = []
    for i in range(2):
        p = c4d("run", "-", picture, stdin="import sys\n" + render)
        took.append(p.stdout.split()[-1] if p.stdout.split() else "?")
    parts = p.stdout.split()
    check("Octane renders inside the workbench", p.returncode == 0 and len(parts) == 3 and parts[0] == "0"
          and int(parts[1]) > 20 and os.path.exists(picture), "first %ss, second %ss  %s" % (took[0], took[1], p.stderr.strip()[-200:]))

    p = c4d("reset")
    q = c4d("run", "-c", "print('kept' in globals(), len(doc.GetObjects()), c4d.documents.GetFirstDocument().GetNext() is None, doc == c4d.documents.GetActiveDocument())")
    check("reset forgets variables and gives one empty document", p.returncode == 0 and q.stdout.split() == ["False", "0", "True", "True"], q.stdout.strip() + q.stderr.strip()[-200:])

    p = c4d("run", "-t", "2", "-c", "import time; time.sleep(60)")
    check("a job stuck inside one long call is reported as such", p.returncode == 125 and "restart --force" in p.stderr)
    p = c4d("stop")
    q = c4d("status")
    check("stop leaves a workbench alone while it runs a job (it may be another session's)",
          p.returncode == 1 and "--force" in p.stderr and running(), p.stderr.strip()[-160:])
    p = c4d("restart", "--force")
    q = c4d("run", "-c", "print('back')")
    check("restart recovers from a stuck job", p.returncode == 0 and "killed" in p.stderr and q.stdout.strip() == "back", "%.0fs" % p.seconds)

    p = c4d("stop")
    check("stop quits Cinema 4D cleanly", "stopped" in p.stderr and not running()
          and not os.path.exists(os.path.join(HOME, "workbench-%s-test.json" % VERSION)), "%.0fs" % p.seconds)

    c4d("start", "--idle", "0.1")
    time.sleep(20)
    check("quits by itself when left idle", not running())
finally:
    c4d("stop")

print("\n%s: %s" % (VERSION, "ALL PASSED" if not failed else "FAILED: " + "; ".join(failed)))
sys.exit(1 if failed else 0)
