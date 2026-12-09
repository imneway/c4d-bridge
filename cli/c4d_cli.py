"""`c4d` command: drives a Cinema 4D workbench, a Cinema 4D without a window that stays
open in the background and runs the Python sent to it.

    c4d start | stop | restart | status | log
    c4d run script.py [args...]      run a file
    c4d run -c "print(doc)"          run a line of code
    c4d run -                        run code read from standard input
    c4d reset                        forget all variables, start with one empty document
    c4d cancel                       interrupt the job that is running

Add -V 2026 (before the command) to pick the Cinema 4D version; the default is 2025.
Python standard library only.
"""
import argparse
import ctypes
import json
import os
import socket
import subprocess
import sys
import time
from ctypes import wintypes

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGINS = os.path.join(os.path.dirname(HERE), "plugin")
HOME = os.path.join(os.environ["LOCALAPPDATA"], "c4d-bridge")
VERSIONS = ("2025", "2026")
DEFAULT_VERSION = os.environ.get("C4D_BRIDGE_VERSION", "2025")
OWN_PREFS = bool(os.environ.get("C4D_BRIDGE_OWN_PREFS"))   # experiment for step 3, see 开发方案.md
EXIT_TIMEOUT, EXIT_STUCK = 124, 125


def exe(version):
    return r"C:\Program Files\Maxon Cinema 4D %s\Cinema 4D.exe" % version


def path(version, kind):
    return os.path.join(HOME, "workbench-%s.%s" % (version, kind))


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
psapi = ctypes.WinDLL("psapi", use_last_error=True)
k32.OpenProcess.restype = wintypes.HANDLE
k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
k32.CloseHandle.argtypes = [wintypes.HANDLE]
k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
k32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
QUERY, TERMINATE, SYNCHRONIZE, WAIT_TIMEOUT = 0x1000, 0x0001, 0x00100000, 258


def created(pid):
    """Creation time of a running process, or None when there is no such running process.
    A process counts as running until Windows says it has ended completely: Cinema 4D
    needs a few seconds to shut down after it has already set its exit code."""
    h = k32.OpenProcess(QUERY | SYNCHRONIZE, False, pid)
    if not h:
        return None
    try:
        t = [wintypes.FILETIME() for _ in range(4)]
        if k32.WaitForSingleObject(h, 0) != WAIT_TIMEOUT or not k32.GetProcessTimes(h, *[ctypes.byref(x) for x in t]):
            return None
        return (t[0].dwHighDateTime << 32) | t[0].dwLowDateTime
    finally:
        k32.CloseHandle(h)


def image(pid):
    h = k32.OpenProcess(QUERY, False, pid)
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(1024)
        return buf.value if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)) else ""
    finally:
        k32.CloseHandle(h)


def others_running(version):
    """Process ids of Cinema 4Ds of this version that this tool did not start, e.g. the one
    the user is working in. Only used to avoid getting in their way; they are never touched."""
    pids = (wintypes.DWORD * 8192)()
    got = wintypes.DWORD()
    psapi.EnumProcesses(pids, ctypes.sizeof(pids), ctypes.byref(got))
    target = os.path.normcase(exe(version))
    return [p for p in pids[:got.value // 4] if p and os.path.normcase(image(p)) == target]


def own_pid(version):
    """Process id of the workbench this tool started, if it is still running."""
    proc = read_json(path(version, "proc.json"))
    if proc and created(proc["pid"]) == proc["created"]:
        return proc["pid"]
    return None


def kill(version):
    """End the workbench this tool started (and nothing else) and wait until it is gone."""
    pid = own_pid(version)
    if pid:
        h = k32.OpenProcess(TERMINATE | SYNCHRONIZE, False, pid)
        if h:
            k32.TerminateProcess(h, 1)
            k32.WaitForSingleObject(h, 15000)
            k32.CloseHandle(h)
    remove(path(version, "proc.json"), path(version, "json"))
    return pid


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
def start(version, idle_min=60, force=False, quiet=False):
    pid = own_pid(version)
    if pid:
        s = status(version)
        if s and s["ready"]:
            if not quiet:
                say("workbench %s is already running (pid %d)" % (version, pid))
            return 0
    else:
        if not os.path.exists(exe(version)):
            say("Cinema 4D %s is not installed at %s" % (version, exe(version)))
            return 1
        other = others_running(version)
        if other and not force and not OWN_PREFS:
            say("Cinema 4D %s is already open (pid %s) and a workbench of the same version would share its "
                "settings folder. Use the other version, or --force." % (version, ", ".join(map(str, other))))
            return 1
        os.makedirs(HOME, exist_ok=True)
        remove(path(version, "json"), path(version, "proc.json"))
        env = dict(os.environ, C4D_BRIDGE_STATE=path(version, "json"), C4D_BRIDGE_IDLE_MIN=str(idle_min))
        args = [exe(version), "-nogui", "g_additionalModulePath=%s" % PLUGINS]
        if OWN_PREFS:
            args.append("g_prefsPath=%s" % os.path.join(HOME, "prefs-%s" % version))
        flags = 0x08000000 | 0x00000200   # no console window, own process group
        stdin = subprocess.PIPE if OWN_PREFS else subprocess.DEVNULL
        with open(path(version, "log"), "wb") as log:
            try:      # 0x01000000: do not die together with the shell that ran this command
                p = subprocess.Popen(args, env=env, stdin=stdin, stdout=log, stderr=log, creationflags=flags | 0x01000000)
            except OSError:
                p = subprocess.Popen(args, env=env, stdin=stdin, stdout=log, stderr=log, creationflags=flags)
        if OWN_PREFS:   # answer the "Enter the license method" question with "1) Maxon App"
            p.stdin.write(b"1\n")
            p.stdin.flush()
        pid = p.pid
        with open(path(version, "proc.json"), "w", encoding="utf-8") as f:
            json.dump({"pid": pid, "created": created(pid), "version": version}, f)
    t = time.time()
    while time.time() - t < 240:
        if not own_pid(version):
            say("Cinema 4D %s quit while starting; see %s" % (version, path(version, "log")))
            remove(path(version, "proc.json"), path(version, "json"))
            return 1
        s = status(version)
        if s and s["ready"]:
            if not quiet:
                say("workbench %s ready (pid %d, %.0fs)" % (version, pid, time.time() - t))
            return 0
        if time.time() - t > 45:
            with open(path(version, "log"), "rb") as f:
                waiting_for_licence = b"Please select:" in f.read()[-300:]
            if waiting_for_licence:
                kill(version)
                say("Cinema 4D %s asked for a licence instead of starting; see %s" % (version, path(version, "log")))
                return 1
        time.sleep(0.3)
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
            print("%s  pid %d, busy for %.0fs with %s, %d waiting" % (version, pid, s["busy_s"], s["what"], s["queued"]))
        else:
            print("%s  pid %d, idle, up %d min, quits after %g idle min" % (version, pid, s["up_s"] // 60, s["idle_min"]))
    return 0


def emit(reply):
    sys.stdout.write(reply.get("out") or "")
    sys.stdout.flush()
    if reply.get("err"):
        sys.stderr.write(reply["err"])
    return 0 if reply.get("ok") else 1


def run(version, a):
    if a.code is not None:
        request = {"code": a.code, "args": ([a.target] if a.target else []) + a.args}
    elif a.target in (None, "-"):
        request = {"code": sys.stdin.buffer.read().decode("utf-8"), "args": a.args}
    else:
        file = os.path.abspath(a.target)
        with open(file, encoding="utf-8") as f:
            request = {"code": f.read(), "file": file, "args": a.args}
    request["op"] = "run"
    if start(version, quiet=True):
        return 1
    gone = "workbench %s went away while running the job; see %s" % (version, path(version, "log"))
    try:
        sock, token = connect(version)
    except NotRunning:
        say(gone)
        return 1
    with sock:
        send(sock, token, request)
        buf = bytearray()
        try:
            reply = receive(sock, buf, a.timeout)
        except socket.timeout:
            # too slow: interrupt it, and keep listening so that what it printed so far is not lost
            say("no answer after %gs, cancelling" % a.timeout)
            reply = None
            for _ in range(10):
                try:
                    ask(version, {"op": "cancel"})
                    reply = receive(sock, buf, 1)
                    break
                except socket.timeout:
                    continue
                except (NotRunning, OSError):
                    break
            if reply is None:
                say("the job is inside a single long Cinema 4D call and cannot be interrupted. "
                    "Wait for it (c4d status) or give it up with: c4d -V %s restart" % version)
                return EXIT_STUCK
            emit(reply)
            say("the workbench is fine and keeps its state")
            return EXIT_TIMEOUT
    if reply is None:
        say(gone)
        return 1
    return emit(reply)


def simple(version, op):
    try:
        reply = ask(version, {"op": op}, timeout=30)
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
    p.add_argument("--force", action="store_true", help="start even if the same Cinema 4D version is already open")
    sub.add_parser("stop")
    sub.add_parser("restart")
    sub.add_parser("status")
    sub.add_parser("reset")
    sub.add_parser("cancel")
    p = sub.add_parser("log")
    p.add_argument("-n", type=int, default=40)
    p = sub.add_parser("run")
    p.add_argument("-c", dest="code", help="code to run")
    p.add_argument("-t", "--timeout", type=float, default=300, help="seconds to wait for the job (default 300)")
    p.add_argument("target", nargs="?", help="script file, or - for standard input")
    p.add_argument("args", nargs=argparse.REMAINDER, help="arguments for the script (sys.argv)")
    a = ap.parse_args()

    version = a.version
    if not version:   # without -V: the one workbench that is running, else the default
        alive = [v for v in VERSIONS if own_pid(v)]
        version = alive[0] if len(alive) == 1 else DEFAULT_VERSION
    if a.cmd == "start":
        return start(version, a.idle, a.force)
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
        return run(version, a)
    return simple(version, a.cmd)


if __name__ == "__main__":
    sys.exit(main())
