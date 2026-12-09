"""c4d-bridge receiver: runs inside Cinema 4D and executes the Python that the `c4d`
command sends to it.

Workbench mode only for now: a Cinema 4D started by `c4d start` without a window. Such a
Cinema 4D would quit as soon as start-up is over, so this plugin keeps it alive by running
its own loop on the main thread; every job runs right there, one after another.

The plugin does nothing at all unless `c4d start` launched this Cinema 4D (it checks for
the C4D_BRIDGE_STATE environment variable), so it is harmless if it is ever found by a
normal Cinema 4D.
"""
import ctypes
import io
import json
import linecache
import os
import queue
import secrets
import socket
import sys
import threading
import time
import traceback
import c4d

STATE = os.environ.get("C4D_BRIDGE_STATE")            # file to write port and token to
IDLE = float(os.environ.get("C4D_BRIDGE_IDLE_MIN") or 0) * 60   # quit after this long without a job
HEADLESS = "-nogui" in sys.argv
ACTIVE = bool(STATE) and HEADLESS
T0 = time.time()

_token = secrets.token_hex(16)
_jobs = queue.Queue()
_scope = {}                                            # survives from one job to the next
_lock = threading.Lock()                               # guards _now, _waiting and _closing
_now = {"id": None, "since": None, "what": "", "thread": None, "cancel": False, "progress": None}   # the running job
# "progress" is a number from 0 to 1 while a bridge.render() is under way, else None
_waiting = {}                                          # id -> job, for jobs that have not started yet
_closing = False
_info = {"pid": os.getpid(), "c4d": c4d.GetC4DVersion(), "ready": False}
_real = sys.stdout, sys.stderr, list(sys.argv)
_count = 0
bridge = None
if ACTIVE:   # the helpers scripts can use; they report render progress and see a cancel through these two
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import bridge
    bridge._host["cancel"] = lambda: _now["cancel"]
    bridge._host["progress"] = lambda fraction: _progress(fraction)


def _progress(fraction):
    with _lock:   # _cancel() decides by this value how to stop the job
        _now["progress"] = fraction


def _write_state():
    """Written once, before anyone reads it: replacing a file that the `c4d` command happens
    to have open fails on Windows."""
    tmp = STATE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"pid": _info["pid"], "port": _info["port"], "token": _token}, f)
    os.replace(tmp, STATE)


def _run(job):
    """Execute one piece of Python on the main thread. What it printed is collected in
    job["out"]; _finish() puts everything back and sends the answer."""
    global _count
    _count += 1
    name = job.get("file") or "<c4d run %d>" % _count
    code = job["code"]
    # lets a traceback show the source lines, also of code that is not in a file, and the
    # lines as they were sent rather than an older copy Python may remember
    linecache.cache[name] = (len(code), None, code.splitlines(True), name)
    job["out"] = io.StringIO()
    reply = job["reply"] = {"ok": True}
    sys.stdout = sys.stderr = job["out"]
    sys.argv = [name] + list(job.get("args") or [])
    # "private": the built-in commands (c4d scene, c4d shot ...) must not leave variables behind
    scope = {} if job.get("private") else _scope
    scope.update(c4d=c4d, bridge=bridge, doc=c4d.documents.GetActiveDocument(), __name__="__main__", __file__=name)
    t = time.perf_counter()
    try:
        with _lock:
            _now.update(id=job.get("id"), since=time.time(), what=name, thread=threading.get_ident(), cancel=False, progress=None)
        exec(compile(code, name, "exec"), scope)
    except SystemExit as e:
        reply["ok"] = e.code in (None, 0)
        reply["err"] = "" if reply["ok"] else "script exited with code %r\n" % (e.code,)
    except KeyboardInterrupt:
        reply.update(ok=False, cancelled=True, err="cancelled\n")
    except Exception as e:
        reply["ok"] = False
        reply["err"] = "".join(traceback.format_exception(type(e), e, e.__traceback__.tb_next))
    reply["ms"] = round((time.perf_counter() - t) * 1000, 2)


def _finish(job):
    """Put everything back after a job and send its answer. Safe to run twice: a cancel can
    land anywhere, also in here, and then the loop simply calls it again."""
    with _lock:
        _now.update(id=None, since=None, cancel=False, progress=None)
    sys.stdout, sys.stderr = _real[0], _real[1]
    sys.argv = list(_real[2])
    reply = job.get("reply") or {"ok": False, "cancelled": True, "err": "cancelled\n"}
    if "out" not in reply:
        reply["out"] = job["out"].getvalue() if job.get("out") else ""
    job["reply"] = reply
    job["done"].set()


def _reset():
    """Forget all variables and start again with one empty document."""
    _scope.clear()
    doc = c4d.documents.BaseDocument()
    c4d.documents.InsertBaseDocument(doc)
    c4d.documents.SetActiveDocument(doc)
    # Close every other document. Not "until none is left": Cinema 4D always keeps one
    # open and makes a new one when the last is closed, so that would never end.
    for _ in range(1000):
        other = c4d.documents.GetFirstDocument()
        if other == doc:
            other = other.GetNext()
        if other is None:
            break
        c4d.documents.KillDocument(other)
    return {"ok": True, "out": ""}


def _loop():
    """Main thread. Keeps Cinema 4D alive and runs the jobs, one after another."""
    global _closing
    _info["ready"] = True
    _info["startup_s"] = round(time.time() - T0, 1)
    last = time.time()
    job = None
    while True:
        try:
            if job is not None:
                _finish(job)
                job = None
                last = time.time()
            try:
                nxt = _jobs.get(timeout=2)
            except queue.Empty:
                if IDLE and time.time() - last > IDLE:
                    break
                continue
            with _lock:
                _waiting.pop(nxt.get("id"), None)
            if nxt.get("skip"):          # cancelled while it was waiting; already answered
                continue
            if nxt["op"] == "quit":
                nxt["reply"] = {"ok": True, "out": ""}
                nxt["done"].set()
                break
            job = nxt
            if job["op"] == "reset":
                job["reply"] = _reset()
            else:
                _run(job)
        except KeyboardInterrupt:        # a cancel that landed just outside its job
            continue
    # shutting down: no new jobs, and tell the ones that slipped in to try again
    with _lock:
        _closing = True
        _info["ready"] = False
    while True:
        try:
            late = _jobs.get_nowait()
        except queue.Empty:
            break
        late["reply"] = dict(_SHUTTING_DOWN)
        late["done"].set()
    try:
        os.remove(STATE)
    except OSError:
        pass


_SHUTTING_DOWN = {"ok": False, "retry": True, "out": "", "err": "the workbench is shutting down\n"}


def _status():
    with _lock:
        busy = _now["since"]
        return {"ok": True, "pid": _info["pid"], "c4d": _info["c4d"], "ready": _info["ready"],
                "busy": busy is not None, "busy_s": round(time.time() - busy, 1) if busy else 0,
                "what": _now["what"] if busy else "", "progress": _now["progress"], "queued": _jobs.qsize(),
                "up_s": round(time.time() - T0), "idle_min": IDLE / 60}


def _cancel(req):
    """Cancel one job: the one with the given id, or without an id whatever is running.
    A running job gets a KeyboardInterrupt, which works between two Python steps; it cannot
    interrupt a single long call into Cinema 4D, except a bridge.render(), which checks the
    cancel flag as it goes. A job that is still waiting is dropped."""
    jid = req.get("id")
    with _lock:
        if _now["since"] is not None and (jid is None or _now["id"] == jid):
            _now["cancel"] = True
            if _now["progress"] is None:   # a render watches the flag itself and stops cleanly
                ctypes.pythonapi.PyThreadState_SetAsyncExc(ctypes.c_ulong(_now["thread"]), ctypes.py_object(KeyboardInterrupt))
            return {"ok": True, "cancelled": True}
        job = _waiting.pop(jid, None) if jid is not None else None
        if job is not None:
            job["skip"] = True
            job["reply"] = {"ok": False, "cancelled": True, "out": "", "err": "cancelled before it started\n"}
            job["done"].set()
            return {"ok": True, "cancelled": True}
    return {"ok": True, "cancelled": False}


def _queue(req):
    req["done"] = threading.Event()
    with _lock:
        if _closing:
            return dict(_SHUTTING_DOWN)
        if req.get("id") is not None:
            _waiting[req["id"]] = req
        _jobs.put(req)
    req["done"].wait()
    return req["reply"]


def _client(conn):
    f = conn.makefile("rwb")
    try:
        for line in f:
            req = json.loads(line.decode("utf-8"))
            if not secrets.compare_digest(str(req.get("token", "")), _token):
                reply = {"ok": False, "err": "wrong token\n"}
            elif req.get("op") == "status":
                reply = _status()
            elif req.get("op") == "cancel":
                reply = _cancel(req)
            elif req.get("op") in ("run", "reset", "quit"):
                reply = _queue(req)
            else:
                reply = {"ok": False, "err": "unknown request\n"}
            f.write((json.dumps(reply) + "\n").encode("utf-8"))
            f.flush()
    except (OSError, ValueError):
        pass
    finally:
        conn.close()


def _serve(srv):
    while True:
        conn, _ = srv.accept()
        threading.Thread(target=_client, args=(conn,), daemon=True).start()


def PluginMessage(id, data):
    if ACTIVE and id == c4d.C4DPL_COMMANDLINEARGS:
        _loop()
    return False


if __name__ == "__main__" and ACTIVE:
    _srv = socket.socket()
    _srv.bind(("127.0.0.1", 0))   # this computer only, on a port picked by Windows
    _srv.listen(8)
    _info["port"] = _srv.getsockname()[1]
    _write_state()
    threading.Thread(target=_serve, args=(_srv,), daemon=True).start()
