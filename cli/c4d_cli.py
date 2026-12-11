"""`c4d` command: drives a Cinema 4D workbench, a Cinema 4D without a window that stays
open in the background and runs the Python sent to it.

    c4d start | stop | restart | status | log
                                     stop / restart leave a workbench alone while it runs a job
                                     (maybe for another session); --force ends it anyway
    c4d run script.py [args...]      run a file
    c4d run -c "print(doc)"          run a line of code
    c4d run -                        run code read from standard input
    c4d reset                        forget all variables, start with one empty document
    c4d cancel                       interrupt the job that is running

    c4d scene                        what is in the document
    c4d describe NAME [--find TEXT]  every parameter of an object, material, "Object:Tag",
                                     "render", "octane" or "camera", with ids and values;
                                     "type:1029508" describes a type that is not in the scene
    c4d types [--find TEXT]          the type ids of all objects, tags, materials and shaders
                                     (--find octane: everything Octane adds)
    c4d shot out.png [--size WxH]    quick picture to check layout and framing
    c4d render out.png [--size WxH] [--samples N] [--engine octane|viewport|standard] [-t SECONDS]
    c4d open file.c4d                load a file and make it the active document
    c4d save file.c4d                save the active document

Inside scripts the same helpers are available as `bridge` (see plugin/c4dbridge/bridge.py).

Add -V 2026 (before the command) to pick the Cinema 4D version; the default is the newest one
installed (or C4D_BRIDGE_VERSION). Cinema 4D is looked for in Program Files; one installed
elsewhere: `c4d locate` (pick its Cinema 4D.exe in a file dialog) or `c4d locate PATH`.

Live mode: the same commands, sent to the Cinema 4D the user is working in (once the plugin
is installed there). Add --live before the command:

    c4d --live scene | describe ... | shot out.png
    c4d --live run script.py          the script gets a COPY of the open document
    c4d --live run --edit --note "调亮主灯" script.py
                                      the script changes the open document; only works while
                                      the user has turned on "allow agent to edit scene" in the C4D Bridge
                                      panel; one undo step, and a backup copy is saved first.
                                      The note is what the user reads in the panel.
    c4d pull                          copy the user's open scene into the workbench, to
                                      render or experiment there
    c4d install | uninstall           put the plugin into the user's Cinema 4D (-V picks
                                      the version; takes effect when it is next started)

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


CONFIG = os.path.join(HOME, "config.json")   # {"c4d": {"2026": path of Cinema 4D.exe}}, from `c4d locate`


def read_config():
    try:
        with open(CONFIG, encoding="utf-8") as f:
            c = json.load(f)
        return c if isinstance(c, dict) else {}
    except (OSError, ValueError):
        return {}


def find_installed():
    """{version: path of Cinema 4D.exe} for every Cinema 4D found: the "Maxon Cinema 4D 2026"
    style folders in Program Files; then the ones picked with `c4d locate`, and
    C4D_BRIDGE_C4D_<version>=<path of Cinema 4D.exe>, which override what was found."""
    found = {}
    roots = {os.environ.get(k) for k in ("ProgramW6432", "ProgramFiles")} - {None}
    for root in roots:
        for d in (os.listdir(root) if os.path.isdir(root) else []):
            m = re.match(r"Maxon Cinema 4D (\d{4})$", d)
            if m and os.path.exists(os.path.join(root, d, "Cinema 4D.exe")):
                found[m.group(1)] = os.path.join(root, d, "Cinema 4D.exe")
    for v, p in (read_config().get("c4d") or {}).items():
        if os.path.exists(p):
            found[v] = p
    for k, v in os.environ.items():
        m = re.match(r"C4D_BRIDGE_C4D_(\d{4})$", k.upper())
        if m and v:
            found[m.group(1)] = v
    return found


INSTALLED = find_installed()
VERSIONS = tuple(sorted(INSTALLED)) or ("2026",)
# without -V: C4D_BRIDGE_VERSION if set, else the newest Cinema 4D installed
DEFAULT_VERSION = os.environ.get("C4D_BRIDGE_VERSION") or VERSIONS[-1]
# A workbench of its own, e.g. for tests, so that stopping or emptying it does not get in
# the way of others using the shared one: C4D_BRIDGE_NAME=test gives "workbench-2025-test".
NAME = re.sub(r"[^A-Za-z0-9_-]", "", os.environ.get("C4D_BRIDGE_NAME", ""))
SUFFIX = "-" + NAME if NAME else ""
EXIT_TIMEOUT, EXIT_STUCK, EXIT_REFUSED = 124, 125, 3
CMD = "stop"  # the command being run, for messages
LIVE = None   # with --live: the state (port, token, pid, version) of the user's Cinema 4D to talk to


def exe_version(path):
    """The year in the version of a Cinema 4D.exe ("2026" for 2026.3.2), or None."""
    v = ctypes.windll.version
    size = v.GetFileVersionInfoSizeW(path, None)
    buf = ctypes.create_string_buffer(size)
    p, n = ctypes.c_void_p(), ctypes.c_uint()
    if not size or not v.GetFileVersionInfoW(path, 0, size, buf) or not v.VerQueryValueW(buf, "\\", ctypes.byref(p), ctypes.byref(n)):
        return None
    major = ctypes.cast(p, ctypes.POINTER(ctypes.c_uint32 * 13)).contents[2] >> 16   # dwFileVersionMS
    return str(major) if 2000 < major < 2100 else None


def locate(path=None, version=None):
    """Remember where a Cinema 4D is installed: the path given, else one picked in a file dialog."""
    if not path:
        import tkinter
        from tkinter import filedialog
        root = tkinter.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        path = filedialog.askopenfilename(parent=root, title="选择 Cinema 4D.exe" if zh() else "Pick Cinema 4D.exe",
                                          filetypes=[("Cinema 4D", "Cinema 4D.exe"), ("Programs", "*.exe")])
        root.destroy()
        if not path:
            say("nothing picked")
            return 1
    path = os.path.normpath(path)
    if os.path.isdir(path):
        path = os.path.join(path, "Cinema 4D.exe")
    if not os.path.isfile(path) or os.path.basename(path).lower() != "cinema 4d.exe":
        say("%s is not a Cinema 4D.exe" % path)
        return 1
    found = exe_version(path) or version
    if not found:
        say("could not tell the version of %s; add it: c4d -V 2026 locate \"%s\"" % (path, path))
        return 1
    config = read_config()
    config.setdefault("c4d", {})[found] = path
    os.makedirs(HOME, exist_ok=True)
    with open(CONFIG, "w", encoding="utf-8") as f:
        json.dump(config, f, ensure_ascii=False, indent=1)
    INSTALLED[found] = path
    say("Cinema 4D %s: %s" % (found, path))
    return 0


def typed_by_person():
    """True when the command was typed in a console window (not run by a program, and not with
    its input from NUL, which also counts as a terminal to isatty)."""
    try:
        import msvcrt
        mode = wintypes.DWORD()
        return bool(ctypes.windll.kernel32.GetConsoleMode(msvcrt.get_osfhandle(sys.stdin.fileno()), ctypes.byref(mode)))
    except (OSError, ValueError, AttributeError):
        return False


def zh():
    """Whether Windows shows its menus in Chinese; the windows of this tool then do too."""
    try:
        return ctypes.windll.kernel32.GetUserDefaultUILanguage() & 0x3FF == 0x04
    except (OSError, AttributeError):
        return False


def offer_locate(version):
    """A small window that says Cinema 4D was not found, with "pick" and "cancel". True when
    the user picked one."""
    import tkinter
    root = tkinter.Tk()
    root.title("c4d-bridge")
    root.resizable(False, False)
    root.attributes("-topmost", True)
    choice = []
    text = ("没有找到 Cinema 4D %s。\n\n它通常装在 %s。\n如果装在别的地方，请选择它的 Cinema 4D.exe，之后会记住。" if zh() else
            "Cinema 4D %s was not found.\n\nIt is usually installed in %s.\nIf it is somewhere else, pick its Cinema 4D.exe; it will be remembered.")
    tkinter.Label(root, justify="left", padx=20, pady=16, text=text % (version, os.path.dirname(exe(version)))).pack()
    row = tkinter.Frame(root, padx=16, pady=12)
    row.pack(fill="x")
    tkinter.Button(row, text="取消" if zh() else "Cancel", width=10, command=root.destroy).pack(side="right")
    tkinter.Button(row, text="选择 Cinema 4D.exe…" if zh() else "Pick Cinema 4D.exe…", default="active",
                   command=lambda: (choice.append(1), root.destroy())).pack(side="right", padx=8)
    root.bind("<Escape>", lambda e: root.destroy())
    root.eval("tk::PlaceWindow . center")
    root.mainloop()
    return bool(choice) and locate() == 0


def not_found(version):
    """The message for a Cinema 4D that is not where it was looked for. When a person typed the
    command, a window offers to pick it."""
    if typed_by_person():
        if offer_locate(version) and version in INSTALLED:
            return None
        return "Cinema 4D %s not picked. To pick it later: c4d locate" % version
    return ("Cinema 4D %s not found (looked for %s). If it is installed elsewhere, run `c4d locate` and "
            "pick its Cinema 4D.exe in the file dialog that opens, or `c4d locate \"PATH\"`" % (version, exe(version)))


def exe(version):
    return INSTALLED.get(version) or r"C:\Program Files\Maxon Cinema 4D %s\Cinema 4D.exe" % version


def path(version, kind):
    return os.path.join(HOME, "workbench-%s%s.%s" % (version, SUFFIX, kind))


def user_prefs(version):
    """The settings folder of the user's own Cinema 4D of this version, or None."""
    maxon = os.path.join(os.environ["APPDATA"], "Maxon")
    name = re.compile(r"Maxon Cinema 4D %s_[0-9A-Fa-f]{8}$" % version)
    users = [os.path.join(maxon, d) for d in (os.listdir(maxon) if os.path.isdir(maxon) else []) if name.match(d)]
    users = [d for d in users if os.path.exists(os.path.join(d, "licensetype.prf"))]
    return max(users, key=os.path.getmtime) if users else None


def prepare_prefs(version, name="prefs-%s"):
    """The workbench's own settings folder. Two small files are copied in from the user's
    normal settings folder (which is only read): the chosen licence method, without which
    Cinema 4D stops at start-up and asks for it, and the Octane settings, so that renders
    match the user's. Returns None if the user's folder cannot be found."""
    own = os.path.join(HOME, name % version)
    user = user_prefs(version)
    if not user:
        return None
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
    state = LIVE or read_json(path(version, "json"))
    if not (LIVE or own_pid(version)) or not state or "port" not in state:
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
        err = not_found(version)
        if err:
            return err
    prefs = prepare_prefs(version, "prefs-%s" + SUFFIX)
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


IDLE_MIN = 15   # a workbench nobody uses quits after this many minutes: it holds memory and
                # graphics memory the user may want for their own renders; starting again takes ~12 s


def start(version, idle_min=IDLE_MIN, quiet=False):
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


def stop(version, force=False):
    pid = own_pid(version)
    if not pid:
        remove(path(version, "proc.json"), path(version, "json"))
        say("workbench %s is not running" % version)
        return 0
    how = "stopped"
    s = status(version)
    if s and s.get("busy") and not force:
        say("workbench %s is running a job (%s, for %.0f s), perhaps for another session; left alone. "
            "To end it anyway: c4d -V %s %s --force" % (version, s.get("what") or "?", s.get("busy_s") or 0, version, CMD))
        return 1
    with open(path(version, "stopped"), "w") as f:   # so that a job that was running learns why
        f.write(str(time.time()))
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


def live_states():
    """Every Cinema 4D with a window that has the plugin and answers. Files left behind by
    one that is gone are removed."""
    global LIVE
    found = []
    for name in sorted(os.listdir(HOME) if os.path.isdir(HOME) else []):
        if not re.match(r"live-\d+-\d+\.json$", name):
            continue
        state = read_json(os.path.join(HOME, name))
        if not isinstance(state, dict) or not created(state.get("pid") or 0):
            remove(os.path.join(HOME, name))           # that Cinema 4D is gone
            continue
        keep, LIVE = LIVE, state
        try:
            s = ask(None, {"op": "status"}, timeout=2)
        except socket.timeout:
            s = None            # there but not answering; or its port now belongs to something else
        except (NotRunning, OSError, ValueError):
            s = None
        finally:
            LIVE = keep
        # the token went with the question, so an "ok" can only come from that very plugin
        if isinstance(s, dict) and s.get("ok") and s.get("live") and s.get("pid") == state["pid"]:
            found.append(dict(state, allow=s.get("allow"), busy=s.get("busy")))
    return found


def pick_live(version):
    """The one live Cinema 4D to talk to (of the version given with -V, if any), or None after
    saying why not."""
    found = [s for s in live_states() if not version or s["version"] == version]
    if len(found) == 1:
        return found[0]
    say("no open Cinema 4D%s has the bridge plugin (c4d install, then restart Cinema 4D)" % (" " + version if version else "")
        if not found else "more than one open Cinema 4D has the bridge plugin; pick one with -V: " + ", ".join(s["version"] for s in found))
    return None


def show_status():
    for s in live_states():
        print("live %s  pid %d, %s%s" % (s["version"], s["pid"], "edits allowed" if s["allow"] else "read-only", ", busy" if s["busy"] else ""))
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
    """c4d run [-t SECONDS] [--edit] [--note TEXT] (-c CODE | FILE | -) [arguments for the script, taken as they are]
    --edit and --note only mean something with --live: the script changes the user's open
    document, and TEXT is what the user reads in the panel about it (say it in their language)."""
    code, timeout, edit, note, i = None, 30.0 if LIVE else 300.0, False, None, 0
    while i < len(args):
        if args[i] == "--edit":
            edit = True
            i += 1
        elif i + 1 >= len(args):
            break
        elif args[i] in ("-t", "--timeout"):
            timeout = float(args[i + 1])
            i += 2
        elif args[i] == "--note":
            note = args[i + 1]
            i += 2
        elif args[i] == "-c":
            code = args[i + 1]
            i += 2
            break
        else:
            break
    rest = args[i:]
    file = None
    if code is not None:
        pass
    elif not rest or rest[0] == "-":
        code, rest = sys.stdin.buffer.read().decode("utf-8-sig"), rest[1:]
    else:
        file, rest = os.path.abspath(rest[0]), rest[1:]
        with open(file, encoding="utf-8-sig") as f:
            code = f.read()
    # what the panel shows without --note: a first line that is a comment, else nothing (the
    # panel then says "a script" in the language of Cinema 4D)
    first = (code.strip().splitlines() or [""])[0]
    first = first.lstrip("# ")[:60] if first.startswith("#") else ""
    request = {"code": code, "args": rest, "edit": edit, "label": note or (os.path.basename(file) if file else first)}
    if file:
        request["file"] = file
    return request, timeout


def run(version, args):
    if args[:1] in (["-h"], ["--help"]):
        print(parse_run.__doc__)
        return 0
    request, timeout = parse_run(args)
    return run_request(version, request, timeout)


def stopped_meanwhile(version, since):
    """If a `c4d stop` or `restart` ended the workbench after `since`, a message saying so."""
    try:
        with open(path(version, "stopped")) as f:
            when = float(f.read())
    except (OSError, ValueError):
        return None
    if LIVE or when < since:
        return None
    return ("workbench %s was stopped by a `c4d stop` or `restart --force` (from another session?) "
            "while it ran this job; run it again" % version)


def run_request(version, request, timeout):
    request.update(op="run", id=uuid.uuid4().hex)
    began = time.time()
    gone = "workbench %s went away while running the job; see %s" % (version, path(version, "log"))
    if LIVE:
        gone = "the Cinema 4D %s that was being talked to is gone" % LIVE["version"]
    for attempt in (1, 2):
        if not LIVE and start(version, quiet=True):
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
            say(stopped_meanwhile(version, began) or gone)
            return 1
        if not reply.get("retry") or attempt == 2:
            code = emit(reply)
            return EXIT_REFUSED if code and reply.get("refused") else code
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
        say("the user's Cinema 4D is fine" if LIVE else "the workbench is fine and keeps its state")
        return EXIT_TIMEOUT
    say("the job is inside a single long Cinema 4D call and cannot be interrupted. " +
        ("It is the user's Cinema 4D: wait for it (c4d status)." if LIVE else
         "Wait for it (c4d status) or give it up with: c4d -V %s restart --force" % version))
    return EXIT_STUCK


def year(text):
    if not re.match(r"20\d\d$", text):
        raise argparse.ArgumentTypeError("%r is not a Cinema 4D version such as 2026" % text)
    return text


def size(text):
    try:
        w, h = [int(n) for n in text.lower().split("x")]
    except ValueError:
        w = h = 0
    if w < 1 or h < 1:
        raise argparse.ArgumentTypeError("%r is not WIDTHxHEIGHT, e.g. 1280x720" % text)
    return w, h


def gpu_free_mb():
    """Free memory on the graphics card in MB, or None if nvidia-smi cannot tell."""
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
                             capture_output=True, encoding="utf-8", timeout=5, creationflags=0x08000000).stdout
        return min(int(n) for n in out.split())
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def tool(version, a):
    """The commands that are one call to a helper in plugin/c4dbridge/bridge.py."""
    if a.cmd == "render" and a.engine == "octane":
        free = gpu_free_mb()
        if free is not None and free < 3000:
            say("warning: only %d MB free on the graphics card; another Octane (the user's Live Viewer, "
                "another workbench) is using it, so this render may be very slow or fail" % free)
    code, args, timeout, label = tool_request(a)
    return run_request(version, {"code": code, "args": args, "private": True, "label": label}, timeout)


def tool_request(a):
    timeout = 120
    if a.cmd == "scene":
        code, args = "print(bridge.scene())", []
    elif a.cmd == "types":
        code, args = "import sys, json\nprint(bridge.types(json.loads(sys.argv[1])))", [json.dumps(a.find)]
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
    label = " ".join([a.cmd] + ([a.name] if a.cmd == "describe" else []))
    return code, args, timeout, label


def pull(version, then=None):
    """Copy the scene that is open in the user's Cinema 4D into the workbench of the same version
    and print a summary of it; or, with `then` (code, args, timeout, label from tool_request),
    run that on it instead, in the same request so that nothing can come in between."""
    global LIVE
    LIVE = pick_live(version)
    if not LIVE:
        return 1
    try:
        reply = ask(None, {"op": "export"}, timeout=120)
    except (socket.timeout, NotRunning, OSError):
        say("no answer from Cinema 4D %s" % LIVE["version"])
        return 1
    if not reply.get("ok"):
        return emit(reply)
    version, LIVE = LIVE["version"], None
    code = ("import sys\ndoc = bridge.open(sys.argv[1])\n"
            "if sys.argv[2]: doc.SetDocumentPath(sys.argv[2])   # so that textures next to the original are found\n"
            "doc.SetDocumentName(sys.argv[3])\n")
    args, timeout = [reply["path"], reply.get("folder") or "", reply["name"]], 300
    if then:
        code += "sys.argv[1:] = sys.argv[4:]\n" + then[0]
        args, timeout = args + then[1], max(timeout, then[2])
    else:
        code += "print(bridge.scene(limit=40))"
    return run_request(version, {"code": code, "args": args, "private": True}, timeout)


def link_path(version):
    prefs = user_prefs(version)
    return os.path.join(prefs, "plugins", "c4dbridge") if prefs else None


def is_link(file):
    try:
        return bool(os.lstat(file).st_file_attributes & 0x400)   # a junction, not a real folder
    except OSError:
        return False


def install(version, on):
    """Make the user's Cinema 4D find the plugin: a link in its plugins folder that points
    to the plugin folder of this project. Nothing is copied, and uninstall removes the link only."""
    link = link_path(version)
    if not link:
        say("no settings folder of Cinema 4D %s found; open Cinema 4D %s normally once" % (version, version))
        return 1
    if is_link(link):
        os.rmdir(link)       # removes the link, never what it points to
    elif os.path.exists(link):
        say("%s exists and is not a link made by this tool; left alone" % link)
        return 1
    if on:
        os.makedirs(os.path.dirname(link), exist_ok=True)
        subprocess.run(["cmd", "/c", "mklink", "/J", link, os.path.join(PLUGINS, "c4dbridge")], check=True, stdout=subprocess.DEVNULL)
        say("installed for Cinema 4D %s: %s\nIt takes effect the next time Cinema 4D %s is started; the panel is Extensions > C4D Bridge." % (version, link, version))
    else:
        say("removed from Cinema 4D %s" % version)
    return 0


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
    if op == "allow":
        return 0 if reply.get("ok") else 1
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
    ap.add_argument("-V", "--version", type=year, help="Cinema 4D version, e.g. 2026 (default %s; found: %s)"
                    % (DEFAULT_VERSION, ", ".join(VERSIONS)))
    ap.add_argument("--live", action="store_true", help="talk to the Cinema 4D the user is working in, not to the workbench")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("start")
    p.add_argument("--idle", type=float, default=IDLE_MIN, help="quit by itself after this many idle minutes (default %g, 0 = never)" % IDLE_MIN)
    for name in ("stop", "restart"):
        sub.add_parser(name).add_argument("--force", action="store_true", help="also while it runs a job")
    sub.add_parser("status")
    sub.add_parser("reset")
    sub.add_parser("cancel")
    p = sub.add_parser("log")
    p.add_argument("-n", type=int, default=40)
    sub.add_parser("run", add_help=False, help="[-t SECONDS] (-c CODE | FILE | -) [script arguments]")
    sub.add_parser("scene")
    sub.add_parser("types").add_argument("--find", help="only the lines containing this text")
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
    for name in ("pull", "install", "uninstall"):
        sub.add_parser(name)
    sub.add_parser("locate", help="where Cinema 4D is installed, if not in Program Files").add_argument("path", nargs="?")
    argv, run_args = sys.argv[1:], []
    i = 0
    while i < len(argv) and argv[i].startswith("-"):
        i += 2 if argv[i] in ("-V", "--version") else 1
    if argv[i:i + 1] == ["run"]:   # what follows is for the script, not for this tool
        argv, run_args = argv[:i + 1], argv[i + 1:]
    a = ap.parse_args(argv)

    global LIVE
    if a.cmd == "locate":
        return locate(a.path, a.version)
    if a.cmd == "pull":
        return pull(a.version)
    if a.live and a.cmd == "render":
        # the user's Cinema 4D does not render (it would freeze for them): copy its scene into the
        # workbench of the same version and render it there
        state = pick_live(a.version)
        if not state:
            return 1
        return pull(state["version"], then=tool_request(a))
    if a.cmd in ("install", "uninstall"):
        return install(a.version or DEFAULT_VERSION, a.cmd == "install")
    if a.live:
        if a.cmd not in ("run", "scene", "types", "describe", "shot", "cancel", "status"):
            say("c4d %s is not for the user's Cinema 4D; without --live it goes to the workbench" % a.cmd)
            return 1
        LIVE = pick_live(a.version) if a.cmd != "status" else None
        if a.cmd != "status" and not LIVE:
            return 1
    version = a.version
    if not version:   # without -V: the one workbench that is running, else the default
        alive = [v for v in VERSIONS if own_pid(v)]
        version = alive[0] if len(alive) == 1 else DEFAULT_VERSION
    if a.cmd == "start":
        return start(version, a.idle)
    global CMD
    CMD = a.cmd
    if a.cmd == "stop":
        return stop(version, a.force)
    if a.cmd == "restart":
        return stop(version, a.force) or start(version)
    if a.cmd == "status":
        return show_status()
    if a.cmd == "log":
        return log(version, a.n)
    if a.cmd == "run":
        return run(version, run_args)
    if a.cmd in ("scene", "types", "describe", "shot", "render", "open", "save"):
        return tool(version, a)
    return simple(version, a.cmd)


if __name__ == "__main__":
    sys.exit(main())
