"""`c4d` command: drives a Cinema 4D workbench, a Cinema 4D without a window that stays
open in the background and runs the Python sent to it.

    c4d start | stop | restart | status | log
    c4d run script.py [args...]      run a file
    c4d run -c "print(doc)"          run a line of code
    c4d run -                        run code read from standard input
    c4d reset                        forget all variables, start with one empty document
    c4d cancel                       interrupt the job that is running

    c4d scene                        what is in the document
    c4d describe NAME [--find TEXT]  every parameter of an object, material, "Object:Tag",
                                     "render", "octane" or "camera", with ids and values
    c4d shot out.png [--size WxH]    quick picture to check layout and framing
    c4d render out.png [--size WxH] [--samples N] [--engine octane|viewport|standard] [-t SECONDS]
    c4d open file.c4d                load a file and make it the active document
    c4d save file.c4d                save the active document

Inside scripts the same helpers are available as `bridge` (see plugin/c4dbridge/bridge.py).

Add -V 2026 (before the command) to pick the Cinema 4D version; the default is 2025.

The workbench keeps its own settings folder, so it does not get in the way of a Cinema 4D
of the same version that is open for normal work. Python standard library only.
"""
import argparse
import ctypes
import json
import msvcrt
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import uuid
from ctypes import wintypes

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGINS = os.path.join(os.path.dirname(HERE), "plugin")
HOME = os.path.join(os.environ["LOCALAPPDATA"], "c4d-bridge")
VERSIONS = ("2025", "2026")
DEFAULT_VERSION = os.environ.get("C4D_BRIDGE_VERSION", "2025")
EXIT_TIMEOUT, EXIT_STUCK = 124, 125


def exe(version):
    return r"C:\Program Files\Maxon Cinema 4D %s\Cinema 4D.exe" % version


def path(version, kind):
    return os.path.join(HOME, "workbench-%s.%s" % (version, kind))


def prepare_prefs(version):
    """The workbench's own settings folder. Two small files are copied in from the user's
    normal settings folder (which is only read): the chosen licence method, without which
    Cinema 4D stops at start-up and asks for it, and the Octane settings, so that renders
    match the user's. Returns None if the user's folder cannot be found."""
    own = os.path.join(HOME, "prefs-%s" % version)
    maxon = os.path.join(os.environ["APPDATA"], "Maxon")
    name = re.compile(r"Maxon Cinema 4D %s_[0-9A-Fa-f]{8}$" % version)
    users = [os.path.join(maxon, d) for d in (os.listdir(maxon) if os.path.isdir(maxon) else []) if name.match(d)]
    users = [d for d in users if os.path.exists(os.path.join(d, "licensetype.prf"))]
    if not users:
        return None
    user = max(users, key=os.path.getmtime)
    for rel in ("licensetype.prf", os.path.join("prefs", "oct.dat")):
        src, dst = os.path.join(user, rel), os.path.join(own, rel)
        if os.path.exists(src) and (not os.path.exists(dst) or os.path.getmtime(src) > os.path.getmtime(dst)):
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(src, dst)
    return own


def read_json(file):
    try:
        with open(file, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def remove(*files):
    for file in files:
        try:
            os.remove(file)
        except OSError:
            pass


def say(text):
    sys.stderr.write(text + "\n")
    sys.stderr.flush()


# ---- Windows processes. A workbench is only ever recognised by the process id AND the
# ---- creation time recorded when this tool started it, never by its name.
k32 = ctypes.WinDLL("kernel32", use_last_error=True)
k32.OpenProcess.restype = wintypes.HANDLE
k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
k32.CloseHandle.argtypes = [wintypes.HANDLE]
k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
QUERY, TERMINATE, SYNCHRONIZE, WAIT_TIMEOUT = 0x1000, 0x0001, 0x00100000, 258


def creation_time(handle):
    """Creation time of the process behind a handle, or None if it has ended completely.
    Cinema 4D needs a few seconds to shut down after it has already set its exit code, so
    the exit code is no use here."""
    t = [wintypes.FILETIME() for _ in range(4)]
    if k32.WaitForSingleObject(handle, 0) != WAIT_TIMEOUT or not k32.GetProcessTimes(handle, *[ctypes.byref(x) for x in t]):
        return None
    return (t[0].dwHighDateTime << 32) | t[0].dwLowDateTime


def created(pid):
    """Creation time of a running process, or None when there is no such running process."""
    h = k32.OpenProcess(QUERY | SYNCHRONIZE, False, pid)
    if not h:
        return None
    try:
        return creation_time(h)
    finally:
        k32.CloseHandle(h)


def own_pid(version):
    """Process id of the workbench this tool started, if it is still running."""
    proc = read_json(path(version, "proc.json"))
    if proc and proc.get("created") is not None and created(proc["pid"]) == proc["created"]:
        return proc["pid"]
    return None


def kill(version):
    """End the workbench this tool started (and nothing else) and wait until it is gone.
    The check that it is ours and the ending use the same handle, so the process id cannot
    have passed to another program in between."""
    proc = read_json(path(version, "proc.json"))
    pid = None
    if proc and proc.get("created") is not None:
        h = k32.OpenProcess(QUERY | TERMINATE | SYNCHRONIZE, False, proc["pid"])
        if h:
            if creation_time(h) == proc["created"]:
                pid = proc["pid"]
                k32.TerminateProcess(h, 1)
                k32.WaitForSingleObject(h, 15000)
            k32.CloseHandle(h)
    remove(path(version, "proc.json"), path(version, "json"))
    return pid


class Locked(object):
    """Only one `c4d` command at a time may decide to launch a workbench of a version."""

    def __init__(self, version):
        os.makedirs(HOME, exist_ok=True)
        self.f = open(path(version, "lock"), "a+b")

    def __enter__(self):
        while True:
            try:
                self.f.seek(0)
                msvcrt.locking(self.f.fileno(), msvcrt.LK_NBLCK, 1)
                return self
            except OSError:
                time.sleep(0.1)

    def __exit__(self, *exc):
        self.f.seek(0)
        msvcrt.locking(self.f.fileno(), msvcrt.LK_UNLCK, 1)
        self.f.close()


# ---- talking to the workbench
class NotRunning(Exception):
    pass


def connect(version, timeout=5):
    state = read_json(path(version, "json"))
    if not own_pid(version) or not state or "port" not in state:
        raise NotRunning()
    try:
        sock = socket.create_connection(("127.0.0.1", state["port"]), timeout=timeout)
    except OSError:
        raise NotRunning()
    return sock, state["token"]


def send(sock, token, request):
    sock.sendall((json.dumps(dict(request, token=token)) + "\n").encode("utf-8"))


def receive(sock, buf, timeout):
    """The answer (one line). socket.timeout if it is not there in time; None if the workbench
    went away. Reads the socket directly: a file object made from a socket is unusable after
    its first timeout."""
    end = time.time() + timeout
    while b"\n" not in buf:
        left = end - time.time()
        if left <= 0:
            raise socket.timeout()
        sock.settimeout(left)
        try:
            chunk = sock.recv(1 << 16)
        except socket.timeout:
            raise
        except OSError:
            return None
        if not chunk:
            return None
        buf += chunk
    return json.loads(bytes(buf).decode("utf-8"))


def ask(version, request, timeout=5):
    """Send one request and wait for the answer. socket.timeout if it takes longer than `timeout`."""
    sock, token = connect(version)
    with sock:
        send(sock, token, request)
        reply = receive(sock, bytearray(), timeout)
    if reply is None:
        raise NotRunning()
    return reply


def status(version):
    try:
        return ask(version, {"op": "status"})
    except (NotRunning, OSError):
        return None


# ---- commands
def launch(version, idle_min):
    """Start Cinema 4D for the workbench. Returns an error text, or None when it is on its way."""
    if not os.path.exists(exe(version)):
        return "Cinema 4D %s is not installed at %s" % (version, exe(version))
    prefs = prepare_prefs(version)
    if not prefs:
        return "no settings folder of Cinema 4D %s with a licence choice found; open Cinema 4D %s normally once" % (version, version)
    remove(path(version, "json"), path(version, "proc.json"))
    env = dict(os.environ, C4D_BRIDGE_STATE=path(version, "json"), C4D_BRIDGE_IDLE_MIN=str(idle_min))
    args = [exe(version), "-nogui", "g_additionalModulePath=%s" % PLUGINS, "g_prefsPath=%s" % prefs]
    flags = 0x08000000 | 0x00000200   # no console window, own process group
    if os.path.exists(path(version, "log")):   # keep the log of the previous run, it may explain why it ended
        os.replace(path(version, "log"), path(version, "log") + ".previous")
    with open(path(version, "log"), "wb") as log:
        try:      # 0x01000000: do not die together with the shell that ran this command
            p = subprocess.Popen(args, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log, creationflags=flags | 0x01000000)
        except OSError:
            p = subprocess.Popen(args, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log, creationflags=flags)
    born = created(p.pid)
    if born is None:
        return "Cinema 4D %s quit at once; see %s" % (version, path(version, "log"))
    tmp = path(version, "proc.json") + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"pid": p.pid, "created": born, "version": version}, f)
    os.replace(tmp, path(version, "proc.json"))
    return None


def start(version, idle_min=60, quiet=False):
    t = time.time()
    launched = False
    while time.time() - t < 240:
        pid = own_pid(version)
        if not pid:
            if launched:
                say("Cinema 4D %s quit while starting; see %s" % (version, path(version, "log")))
                remove(path(version, "proc.json"), path(version, "json"))
                return 1
            with Locked(version):
                if not own_pid(version):   # nobody else launched one while this command waited
                    problem = launch(version, idle_min)
                    if problem:
                        say(problem)
                        return 1
                    launched = True
            continue
        s = status(version)
        if s and s["ready"]:
            if not quiet:
                say("workbench %s ready (pid %d, %.0fs)" % (version, pid, time.time() - t) if launched
                    else "workbench %s is already running (pid %d)" % (version, pid))
            return 0
        if launched and time.time() - t > 45:
            with open(path(version, "log"), "rb") as f:
                waiting_for_licence = b"Please select:" in f.read()[-300:]
            if waiting_for_licence:
                kill(version)
                say("Cinema 4D %s asked for a licence instead of starting; see %s" % (version, path(version, "log")))
                return 1
        time.sleep(0.3)   # starting up, or an old one that is on its way out
    say("workbench %s did not get ready in 240s; see %s" % (version, path(version, "log")))
    return 1


def stop(version):
    pid = own_pid(version)
    if not pid:
        remove(path(version, "proc.json"), path(version, "json"))
        say("workbench %s is not running" % version)
        return 0
    how = "stopped"
    s = status(version)
    if s and not s["busy"]:
        try:
            ask(version, {"op": "quit"}, timeout=10)
        except (NotRunning, OSError):
            pass
        t = time.time()
        while own_pid(version) and time.time() - t < 30:
            time.sleep(0.2)
    if own_pid(version):   # busy, stuck or slow to quit: end the process this tool started
        how = "killed"
    kill(version)
    say("workbench %s %s (pid %d)" % (version, how, pid))
    return 0


def show_status():
    for version in VERSIONS:
        pid = own_pid(version)
        s = status(version) if pid else None
        if not pid:
            print("%s  not running" % version)
        elif not s:
            print("%s  pid %d, not answering (still starting, or stuck)" % (version, pid))
        elif s["busy"]:
            doing = s["what"] + (", render %d%%" % (s["progress"] * 100) if s.get("progress") is not None else "")
            print("%s  pid %d, busy for %.0fs with %s, %d waiting" % (version, pid, s["busy_s"], doing, s["queued"]))
        else:
            print("%s  pid %d, idle, up %d min, quits after %g idle min" % (version, pid, s["up_s"] // 60, s["idle_min"]))
    return 0


def emit(reply):
    sys.stdout.write(reply.get("out") or "")
    sys.stdout.flush()
    if reply.get("err"):
        sys.stderr.write(reply["err"])
    return 0 if reply.get("ok") else 1


def parse_run(args):
    """c4d run [-t SECONDS] (-c CODE | FILE | -) [arguments for the script, taken as they are]"""
    code, timeout, i = None, 300.0, 0
    while i + 1 < len(args):
        if args[i] in ("-t", "--timeout"):
            timeout = float(args[i + 1])
            i += 2
        elif args[i] == "-c":
            code = args[i + 1]
            i += 2
            break
        else:
            break
    rest = args[i:]
    if code is not None:
        return {"code": code, "args": rest}, timeout
    if not rest or rest[0] == "-":
        return {"code": sys.stdin.buffer.read().decode("utf-8-sig"), "args": rest[1:]}, timeout
    file = os.path.abspath(rest[0])
    with open(file, encoding="utf-8-sig") as f:
        return {"code": f.read(), "file": file, "args": rest[1:]}, timeout


def run(version, args):
    if args[:1] in (["-h"], ["--help"]):
        print(parse_run.__doc__)
        return 0
    request, timeout = parse_run(args)
    return run_request(version, request, timeout)


def run_request(version, request, timeout):
    request.update(op="run", id=uuid.uuid4().hex)
    gone = "workbench %s went away while running the job; see %s" % (version, path(version, "log"))
    for attempt in (1, 2):
        if start(version, quiet=True):
            return 1
        try:
            sock, token = connect(version)
        except NotRunning:
            say(gone)
            return 1
        with sock:
            buf = bytearray()
            try:
                send(sock, token, request)
                reply = receive(sock, buf, timeout)
            except socket.timeout:
                return give_up(version, request["id"], sock, buf, timeout, gone)
            except OSError:
                reply = None
        if reply is None:
            say(gone)
            return 1
        if not reply.get("retry") or attempt == 2:
            return emit(reply)
        time.sleep(0.5)   # it was just shutting down (idle for too long): start a new one


def give_up(version, job_id, sock, buf, timeout, gone):
    """The job took too long. Cancel it (this job only), keep listening so that what it
    printed is not lost, and say how it ended."""
    say("no answer after %gs, cancelling" % timeout)
    for _ in range(10):
        try:
            ask(version, {"op": "cancel", "id": job_id})
        except socket.timeout:
            pass
        except (NotRunning, OSError):
            say(gone)
            return 1
        try:
            reply = receive(sock, buf, 1)
        except socket.timeout:
            continue
        if reply is None:
            say(gone)
            return 1
        emit(reply)
        say("the workbench is fine and keeps its state")
        return EXIT_TIMEOUT
    say("the job is inside a single long Cinema 4D call and cannot be interrupted. "
        "Wait for it (c4d status) or give it up with: c4d -V %s restart" % version)
    return EXIT_STUCK


def size(text):
    try:
        w, h = [int(n) for n in text.lower().split("x")]
    except ValueError:
        w = h = 0
    if w < 1 or h < 1:
        raise argparse.ArgumentTypeError("%r is not WIDTHxHEIGHT, e.g. 1280x720" % text)
    return w, h


def tool(version, a):
    """The commands that are one call to a helper in plugin/c4dbridge/bridge.py."""
    timeout = 120
    if a.cmd == "scene":
        code, args = "print(bridge.scene())", []
    elif a.cmd == "describe":
        code = "import sys, json\nprint(bridge.describe(bridge.find(sys.argv[1]), find=json.loads(sys.argv[2])))"
        args = [a.name, json.dumps(a.find)]
    elif a.cmd in ("shot", "render"):
        options = {"size": a.size}
        if a.cmd == "render":
            options.update(samples=a.samples, engine=a.engine)
            timeout = a.timeout
        code = ("import sys, json\nr = bridge.%s(sys.argv[1], **json.loads(sys.argv[2]))\n"
                "print('%%s  %%dx%%d  %%.1fs' %% (r['path'], r['size'][0], r['size'][1], r['seconds']))" % a.cmd)
        args = [os.path.abspath(a.file), json.dumps({k: v for k, v in options.items() if v is not None})]
    else:   # open, save
        code = "import sys\nprint(bridge.%s(sys.argv[1]))" % a.cmd
        args = [os.path.abspath(a.file)]
    return run_request(version, {"code": code, "args": args, "private": True}, timeout)


def simple(version, op):
    try:
        reply = ask(version, {"op": op}, timeout=30)
    except socket.timeout:
        say("no answer from workbench %s in 30s; see: c4d status" % version)
        return EXIT_STUCK
    except (NotRunning, OSError):
        say("workbench %s is not running" % version)
        return 1
    if op == "cancel":
        say("cancel sent" if reply.get("cancelled") else "nothing is running")
    return emit(reply)


def log(version, lines):
    try:
        with open(path(version, "log"), "rb") as f:
            text = f.read().decode("utf-8", "replace")
    except OSError:
        say("no log for %s" % version)
        return 1
    sys.stdout.write("\n".join(text.splitlines()[-lines:]) + "\n")
    return 0


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(prog="c4d", description="Drive a Cinema 4D workbench.")
    ap.add_argument("-V", "--version", choices=VERSIONS, help="Cinema 4D version (default %s)" % DEFAULT_VERSION)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("start")
    p.add_argument("--idle", type=float, default=60, help="quit by itself after this many idle minutes (0 = never)")
    sub.add_parser("stop")
    sub.add_parser("restart")
    sub.add_parser("status")
    sub.add_parser("reset")
    sub.add_parser("cancel")
    p = sub.add_parser("log")
    p.add_argument("-n", type=int, default=40)
    sub.add_parser("run", add_help=False, help="[-t SECONDS] (-c CODE | FILE | -) [script arguments]")
    sub.add_parser("scene")
    p = sub.add_parser("describe")
    p.add_argument("name")
    p.add_argument("--find", help="only the lines containing this text")
    for name in ("shot", "render"):
        p = sub.add_parser(name)
        p.add_argument("file", help="picture to write: .png, .jpg or .tif")
        p.add_argument("--size", type=size, help="WIDTHxHEIGHT, e.g. 1280x720")
        if name == "render":
            p.add_argument("--samples", type=int, help="Octane max. samples")
            p.add_argument("--engine", choices=("octane", "viewport", "standard"), default="octane")
            p.add_argument("-t", "--timeout", type=float, default=1800, help="seconds before the render is cancelled (default 1800)")
    for name in ("open", "save"):
        sub.add_parser(name).add_argument("file")
    argv, run_args = sys.argv[1:], []
    i = 0
    while i < len(argv) and argv[i].startswith("-"):
        i += 2 if argv[i] in ("-V", "--version") else 1
    if argv[i:i + 1] == ["run"]:   # what follows is for the script, not for this tool
        argv, run_args = argv[:i + 1], argv[i + 1:]
    a = ap.parse_args(argv)

    version = a.version
    if not version:   # without -V: the one workbench that is running, else the default
        alive = [v for v in VERSIONS if own_pid(v)]
        version = alive[0] if len(alive) == 1 else DEFAULT_VERSION
    if a.cmd == "start":
        return start(version, a.idle)
    if a.cmd == "stop":
        return stop(version)
    if a.cmd == "restart":
        stop(version)
        return start(version)
    if a.cmd == "status":
        return show_status()
    if a.cmd == "log":
        return log(version, a.n)
    if a.cmd == "run":
        return run(version, run_args)
    if a.cmd in ("scene", "describe", "shot", "render", "open", "save"):
        return tool(version, a)
    return simple(version, a.cmd)


if __name__ == "__main__":
    sys.exit(main())
