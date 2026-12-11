"""End-to-end test of live mode.

    python dev\\test_live.py 2025

THIS OPENS A CINEMA 4D WINDOW (minimised, with its own settings folder, never the user's
Cinema 4D), so it refuses to run while somebody is at the computer: keyboard and mouse must
have been idle for 3 minutes, unless --approved is given because the user said yes.
The window is closed again at the end; only the process this test started is ever ended.
"""
import ctypes
import json
import os
import socket
import subprocess
import sys
import time
from ctypes import wintypes

os.environ["C4D_BRIDGE_NAME"] = "test"   # a workbench of its own: never stop the one other sessions use

VERSION = ([a for a in sys.argv[1:] if not a.startswith("-")] or ["2025"])[0]
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "cli"))
import c4d_cli as cli   # noqa: E402

CLI = [sys.executable, os.path.join(ROOT, "cli", "c4d_cli.py"), "-V", VERSION]
OUT = os.path.join(ROOT, "dev", "out")
os.makedirs(OUT, exist_ok=True)
failed = []
sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def idle_seconds():
    class Info(ctypes.Structure):
        _fields_ = [("size", wintypes.UINT), ("tick", wintypes.DWORD)]
    info = Info(ctypes.sizeof(Info), 0)
    ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info))
    return (ctypes.windll.kernel32.GetTickCount() - info.tick) / 1000.0


def c4d(*args, stdin=None, timeout=300):
    t = time.time()
    p = subprocess.run(CLI + list(args), input=stdin, capture_output=True, timeout=timeout, encoding="utf-8")
    p.seconds = time.time() - t
    return p


def live(*args, **kw):
    return c4d("--live", *args, **kw)


def check(name, ok, detail=""):
    print("%s  %s%s" % ("PASS" if ok else "FAIL", name, ("   " + detail) if detail else ""))
    if not ok:
        failed.append(name)


def raw(state, request):
    """One request straight to the plugin, for what the `c4d` command does not offer."""
    with socket.create_connection(("127.0.0.1", state["port"]), timeout=5) as sock:
        cli.send(sock, state["token"], request)
        return cli.receive(sock, bytearray(), 20)


def end(pid, born):
    """End the Cinema 4D this test started: same process id AND same creation time."""
    h = cli.k32.OpenProcess(cli.QUERY | cli.TERMINATE | cli.SYNCHRONIZE, False, pid)
    if h:
        if cli.creation_time(h) == born:
            cli.k32.TerminateProcess(h, 1)
            cli.k32.WaitForSingleObject(h, 15000)
        cli.k32.CloseHandle(h)


if "--approved" not in sys.argv and idle_seconds() < 180:
    print("somebody is at the computer (input %.0fs ago): not opening a window. Ask first, then use --approved." % idle_seconds())
    sys.exit(2)

# A second Cinema 4D with a window does not start while one of the same version is open: it
# passes its command line to the open one (the user's!) and quits; -parallel does not help.
# So look first, and leave it alone. (The workbench has no window and does not count.)
c4d("stop")
others = subprocess.run(["powershell", "-NoProfile", "-Command",
                         "@(Get-Process 'Cinema 4D' -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq '%s' }).Count" % cli.exe(VERSION)],
                        capture_output=True, encoding="utf-8").stdout.strip()
if others != "0":
    print("a Cinema 4D %s is open (the user's): this test can only run while it is closed." % VERSION)
    sys.exit(2)

prefs = cli.prepare_prefs(VERSION, "prefs-%s-livetest")
env = dict(os.environ, C4D_BRIDGE_TEST="1")
env.pop("C4D_BRIDGE_STATE", None)
show = subprocess.STARTUPINFO()
show.dwFlags, show.wShowWindow = subprocess.STARTF_USESHOWWINDOW, 7   # minimised, without taking the focus
log = open(os.path.join(OUT, "live_console_%s.txt" % VERSION), "wb")
proc = subprocess.Popen([cli.exe(VERSION), "g_additionalModulePath=%s" % cli.PLUGINS, "g_prefsPath=%s" % prefs],
                        env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log, startupinfo=show)
born = cli.created(proc.pid)
state_file = os.path.join(cli.HOME, "live-%s-%d.json" % (VERSION, proc.pid))
print("started Cinema 4D %s with a window, pid %d" % (VERSION, proc.pid))

try:
    t = time.time()
    state = None
    while time.time() - t < 180 and proc.poll() is None:
        state = cli.read_json(state_file)
        if state:
            try:
                if raw(state, {"op": "status"}):
                    break
            except OSError:
                pass
        time.sleep(0.5)
    check("the plugin starts in a Cinema 4D with a window and says where it listens", bool(state), "%.0fs" % (time.time() - t))
    if not state:
        raise SystemExit
    time.sleep(8)   # let start-up finish

    p = c4d("status")
    check("status lists it as read-only", "live %s  pid %d, read-only" % (VERSION, proc.pid) in p.stdout, p.stdout.splitlines()[0] if p.stdout else p.stderr)

    p = live("scene")
    check("scene answers", p.returncode == 0 and "objects: 0" in p.stdout, "%.2fs" % p.seconds)

    p = live("run", "--edit", "-c", "doc.InsertObject(c4d.BaseObject(c4d.Ocube))")
    check("an edit is refused while the switch is off", p.returncode == 3 and "edits are not allowed" in p.stderr and "objects: 0" in live("scene").stdout)

    p = live("run", "-c", "doc.InsertObject(c4d.BaseObject(c4d.Ocube)); print(len(doc.GetObjects()))")
    check("a script without --edit works on a copy: the open document stays as it is",
          p.returncode == 0 and p.stdout.strip() == "1" and "WARNING" not in p.stderr and "objects: 0" in live("scene").stdout)

    p = live("run", "-c", "real = c4d.documents.GetActiveDocument(); o = c4d.BaseObject(c4d.Onull); o.SetName('Sneak'); real.InsertObject(o)")
    check("a script that reaches past its copy is reported", "WARNING: this script was not sent with --edit" in p.stderr)
    live("run", "-c", "c4d.documents.GetActiveDocument().SearchObject('Sneak').Remove()")

    p = live("run", "-c", "o = c4d.BaseObject(c4d.Ocube); o.SetName('Only in the copy'); doc.InsertObject(o); print(bridge.scene()); print(bridge.describe(bridge.find('Only in the copy'), find='size'))")
    q = live("describe", "render", "--find", "width")
    check("the helpers work on the copy too, and looking is not reported as changing",
          "Only in the copy [Cube]" in p.stdout and "(200, 200, 200)" in p.stdout and "WARNING" not in p.stderr
          and q.returncode == 0 and "Width" in q.stdout and "WARNING" not in q.stderr, (p.stderr + q.stderr).strip()[-200:])

    check("the test switch turns edits on", raw(state, {"op": "allow", "on": True}).get("ok") and "edits allowed" in c4d("status").stdout)

    edit = '''
cube = bridge.insert(c4d.BaseObject(c4d.Ocube)); cube.SetName("Made by Claude")
ball = bridge.insert(c4d.BaseObject(c4d.Osphere)); ball.SetName("Ball")
bridge.change(ball); ball.SetAbsPos(c4d.Vector(300, 0, 0))
'''
    before = set(os.listdir(os.path.join(cli.HOME, "backups"))) if os.path.isdir(os.path.join(cli.HOME, "backups")) else set()
    p = live("run", "--note", "加一个立方体和一个球", "--edit", stdin=edit)   # code from standard input, --edit last
    s = live("scene").stdout
    after = set(os.listdir(os.path.join(cli.HOME, "backups")))
    check("with the switch on, an edit changes the open document", p.returncode == 0 and "Made by Claude [Cube]" in s and "pos (300, 0, 0)" in s, p.stderr.strip()[-200:])
    check("a backup copy of the document was saved before the edit", len(after - before) == 1, ", ".join(after - before))

    live("run", "-c", "c4d.documents.GetActiveDocument().DoUndo()")
    check("one Ctrl+Z takes the whole edit back", "objects: 0" in live("scene").stdout)

    p = live("run", "--edit", "-c", "kept = doc")
    q = live("run", "-c", "print('kept' in dir())")
    check("nothing is kept from one script to the next, so none can reach the open document through a leftover",
          p.returncode == 0 and q.stdout.strip() == "False", (p.stderr + q.stdout).strip()[-200:])

    p = live("run", "--edit", "-c", "bridge.insert(c4d.BaseObject(c4d.Ocone)).SetName('Cone'); cam = bridge.insert(c4d.BaseObject(c4d.Ocamera)); "
             "cam.SetAbsPos(c4d.Vector(0, 200, -800)); doc.GetRenderBaseDraw().SetSceneCamera(cam)")
    file = os.path.join(OUT, "live_shot_%s.png" % VERSION)
    if os.path.exists(file):
        os.remove(file)
    p = live("shot", file, "--size", "640x360")
    check("shot makes a picture", p.returncode == 0 and os.path.exists(file) and os.path.getsize(file) > 3000, "%.1fs  %s" % (p.seconds, p.stderr.strip()[-200:]))

    p = live("run", "-c", "bridge.render(r'%s')" % os.path.join(OUT, "live_no.png"))
    q = live("run", "-c", "bridge.save(r'%s')" % os.path.join(OUT, "live_no.c4d"))
    check("rendering and saving are refused in the user's Cinema 4D", p.returncode == 1 and "no rendering" in p.stderr
          and q.returncode == 1 and "saving files is not done" in q.stderr and not os.path.exists(os.path.join(OUT, "live_no.c4d")))

    p = live("reset")
    r = raw(state, {"op": "quit"})
    check("it cannot be told to quit or to empty itself", p.returncode == 1 and "not for the user's Cinema 4D" in p.stderr
          and r.get("err") == "unknown request\n" and proc.poll() is None)

    p = live("run", "-t", "2", "-c", "while True: pass")
    check("a script that hangs is interrupted and Cinema 4D carries on", p.returncode == 124 and p.seconds < 8 and "Cone [Cone]" in live("scene").stdout, "%.1fs" % p.seconds)

    live("run", "-c", "c4d.CallCommand(%d)" % 1000007)
    time.sleep(1.5)
    p = live("run", "-c", "import sys; live = sys.modules['live']; live.host['log']().clear(); live._panel.Refresh(); print(live._panel.GetString(1002)); print(live.host['backups']())")
    check("an empty panel says what will appear there, and knows where the backups are",
          p.stdout.startswith("Claude 查看或修改这个场景时") and p.stdout.strip().endswith("backups"), (p.stdout + p.stderr).strip()[-200:])
    live("run", "-c", "import sys; sys.modules['live'].host['log']().extend(['修改：加一个立方体和一个球', '已拒绝修改（开关未打开）'])")
    time.sleep(1.5)
    p = live("run", "-c", "import sys; p = sys.modules['live']._panel; print(p.switch.on); print(p.GetString(1002))")
    check("the panel shows the switch and what was done, in the user's words",
          p.stdout.startswith("True") and "修改：加一个立方体和一个球" in p.stdout and "已拒绝修改（开关未打开）" in p.stdout, p.stderr.strip()[-200:])

    live("run", "-c", "print(1)")
    live("run", "-c", "import sys; sys.modules['live']._panel.Close()")
    time.sleep(1)
    s1 = c4d("status").stdout
    live("run", "-c", "c4d.CallCommand(%d)" % 1000007)
    time.sleep(1.5)
    p = live("run", "-c", "import sys; p = sys.modules['live']._panel; print(p.switch.on); print(p.GetString(1002))")
    check("closing the panel window keeps the permission, it shows again when reopened, and a script without a note is called 一段脚本 (a script)",
          "edits allowed" in s1 and p.stdout.startswith("True") and "查看：一段脚本" in p.stdout or "Looked: a script" in p.stdout, (s1 + p.stdout + p.stderr).strip()[-300:])

    code = ("import glob, os, sys\nf = max(glob.glob(os.path.join(sys.argv[1], '*.c4d')), key=os.path.getmtime)\n"
            "n = bridge.queue_add(f)\nprint(bridge.queue())\nbridge.queue_remove(n)\n"
            "print('panel:', ' / '.join(sys.modules['live'].host['log']()[-2:]))")
    p = live("run", "-", os.path.join(cli.HOME, "backups"), stdin=code)
    check("the Render Queue can be filled and emptied without --edit, and the panel says so",
          p.returncode == 0 and "Untitled" in p.stdout and ("渲染队列：加入" in p.stdout or "Render Queue: added" in p.stdout) and ("渲染队列：移除" in p.stdout or "Render Queue: removed" in p.stdout),
          (p.stdout + p.stderr).strip()[-300:])

    p = c4d("pull", timeout=400)
    check("pull copies the open scene into the workbench", p.returncode == 0 and "Cone [Cone]" in p.stdout, p.stderr.strip()[-200:])

    file = os.path.join(OUT, "live_render_%s.png" % VERSION)
    if os.path.exists(file):
        os.remove(file)
    p = live("render", file, "--size", "320x180", "--samples", "30", timeout=400)
    check("render on --live copies the open scene into the workbench and renders it there",
          p.returncode == 0 and os.path.exists(file) and os.path.getsize(file) > 3000, "%.1fs  %s" % (p.seconds, p.stderr.strip()[-200:]))
    c4d("stop")

    live("run", "-c", "d = c4d.documents.BaseDocument(); c4d.documents.InsertBaseDocument(d); c4d.documents.SetActiveDocument(d)")
    p = live("run", "--edit", "-c", "bridge.insert(c4d.BaseObject(c4d.Ocube))")
    check("the permission does not carry over to another document", p.returncode == 3 and "read-only" in c4d("status").stdout)
finally:
    end(proc.pid, born)
    log.close()
    gone = cli.created(proc.pid) != born
    c4d("status")
    check("the Cinema 4D of this test is closed again and nothing is left behind", gone and not os.path.exists(state_file))

print("\n%s live: %s" % (VERSION, "ALL PASSED" if not failed else "FAILED: " + "; ".join(failed)))
sys.exit(1 if failed else 0)
