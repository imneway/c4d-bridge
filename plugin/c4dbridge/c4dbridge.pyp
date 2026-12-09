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
_now = {"since": None, "what": "", "thread": None}     # the job that is running
_info = {"pid": os.getpid(), "c4d": c4d.GetC4DVersion(), "ready": False}
_count = 0


def _write_state():
    tmp = STATE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(dict(_info, token=_token), f)
    os.replace(tmp, STATE)


def _run(job):
    """Execute one piece of Python on the main thread and collect what it printed."""
    global _count
    _count += 1
    name = job.get("file") or "<c4d run %d>" % _count
    code = job["code"]
    if not job.get("file"):   # lets a traceback show the source lines of code that is not in a file
        linecache.cache[name] = (len(code), None, code.splitlines(True), name)
    out = io.StringIO()
    old = sys.stdout, sys.stderr, sys.argv
    sys.stdout = sys.stderr = out
    sys.argv = [name] + list(job.get("args") or [])
    _scope.update(c4d=c4d, doc=c4d.documents.GetActiveDocument(), __name__="__main__", __file__=name)
    _now.update(since=time.time(), what=name, thread=threading.get_ident())
    t = time.perf_counter()
    reply = {"ok": True}
    try:
        try:
            exec(compile(code, name, "exec"), _scope)
        except SystemExit as e:
            reply["ok"] = e.code in (None, 0)
            reply["err"] = "" if reply["ok"] else "script exited with code %r\n" % (e.code,)
        except KeyboardInterrupt:
            reply["ok"] = False
            reply["cancelled"] = True
            reply["err"] = "cancelled\n"
        except Exception as e:
            reply["ok"] = False
            reply["err"] = "".join(traceback.format_exception(type(e), e, e.__traceback__.tb_next))
    finally:
        _now["since"] = None
        sys.stdout, sys.stderr, sys.argv = old
    reply["out"] = out.getvalue()
    reply["ms"] = round((time.perf_counter() - t) * 1000, 2)
    return reply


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
    """Main thread. Keeps Cinema 4D alive and runs the jobs."""
    _info["ready"] = True
    _info["startup_s"] = round(time.time() - T0, 1)
    _write_state()
    last = time.time()
    while True:
        job = None
        try:
            try:
                job = _jobs.get(timeout=2)
            except queue.Empty:
                if IDLE and time.time() - last > IDLE:
                    break
                continue
            if job["op"] == "quit":
                job["reply"] = {"ok": True, "out": ""}
                job["done"].set()
                break
            job["reply"] = _reset() if job["op"] == "reset" else _run(job)
            job["done"].set()
            last = time.time()
        except KeyboardInterrupt:   # a cancel that arrived just after its job had ended
            if job is not None and not job["done"].is_set():
                job["reply"] = {"ok": False, "cancelled": True, "err": "cancelled\n", "out": ""}
                job["done"].set()
    try:
        os.remove(STATE)
    except OSError:
        pass


def _status():
    busy = _now["since"]
    return {"ok": True, "pid": _info["pid"], "c4d": _info["c4d"], "ready": _info["ready"],
            "busy": busy is not None, "busy_s": round(time.time() - busy, 1) if busy else 0,
            "what": _now["what"] if busy else "", "queued": _jobs.qsize(),
            "up_s": round(time.time() - T0), "idle_min": IDLE / 60}


def _cancel():
    """Raise KeyboardInterrupt inside the running job. Works between two Python steps, so it
    cannot interrupt a single long call into Cinema 4D such as a render."""
    if _now["since"] is None:
        return {"ok": True, "cancelled": False}
    ctypes.pythonapi.PyThreadState_SetAsyncExc(ctypes.c_ulong(_now["thread"]), ctypes.py_object(KeyboardInterrupt))
    return {"ok": True, "cancelled": True}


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
                reply = _cancel()
            elif req.get("op") in ("run", "reset", "quit"):
                req["done"] = threading.Event()
                _jobs.put(req)
                req["done"].wait()
                reply = req["reply"]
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
